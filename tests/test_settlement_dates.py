import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import leg_edge_report as report
import settle_backlog as backlog
from parlaybot.pm_client import PMError
from parlaybot.stat_tracking import actual_for_game


class Logs:
    def __init__(self, *dates):
        self.rows = [{"date": d, "regular_season_verified": True, "wl": "W", "MIN": 30, "PTS": i} for i, d in enumerate(dates)]

    def gamelog(self, _):
        return self.rows


@pytest.mark.parametrize("tonight,last_night", [
    ("2026-11-22T00:00:00+00:00", "2026-11-21T00:00:00+00:00"),   # 7 PM ET
    ("2026-11-22T03:00:00+00:00", "2026-11-21T03:00:00+00:00"),   # 10 PM ET
    ("2026-11-21T18:00:00+00:00", "2026-11-21T00:30:00+00:00"),   # 1 PM ET after a night game
])
def test_tip_matches_its_own_eastern_date(tonight, last_night):
    assert actual_for_game(Logs(last_night, tonight), "1", tonight, {})["date"] == tonight
    assert actual_for_game(Logs(last_night), "1", tonight, {}) is None


def test_date_only_log_row_is_an_eastern_date():
    assert actual_for_game(Logs("2026-11-21"), "1", "2026-11-22T03:00:00+00:00", {}) is not None


class Client:
    def __init__(self, replies):
        self.replies, self.calls = replies, []

    def _request(self, method, path, retries):
        slug = path.split("/")[3]
        self.calls.append(slug)
        reply = self.replies[slug]
        if isinstance(reply, list):
            reply = reply.pop(0)
        if isinstance(reply, int):
            raise PMError("refused", reply)
        return {"settlement": reply}


def limiter():
    clock = [0.0]
    return backlog.RateLimiter(1000, clock=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + s))


def make_db(path, stored="1"):
    conn = sqlite3.connect(path)
    conn.executescript(f"""
      CREATE TABLE evaluated_legs(id INTEGER PRIMARY KEY,market_slug,side,event_slug,tip_time,observed_at,price,tier,stat,exchange_settlement,settled_at);
      CREATE TABLE legs(market_slug,settlement);
      INSERT INTO evaluated_legs VALUES(1,'old','SIDE_BUY','g1','2026-11-22T00:00:00+00:00','2026-11-21T17:00:00+00:00',.8,'GREEN','PTS',{stored},'x');
      INSERT INTO evaluated_legs VALUES(2,'new','SIDE_SELL','g2','2026-11-22T03:00:00+00:00','2026-11-21T17:00:00+00:00',.9,'PURPLE','REB',NULL,NULL);
      INSERT INTO evaluated_legs VALUES(3,'new','SIDE_SELL','g2','2026-11-22T03:00:00+00:00','2026-11-21T22:00:00+00:00',.7,'RED','REB',NULL,NULL);
      INSERT INTO evaluated_legs VALUES(4,'late','SIDE_BUY','g2','2026-11-22T03:00:00+00:00','2026-11-22T03:00:00+00:00',.7,'RED','REB',NULL,NULL);
    """)
    conn.commit()
    conn.close()


def test_side_values():
    assert backlog.side_value(1.0, "SIDE_SELL") == 0 and backlog.side_value(0.0, "SIDE_SELL") == 1
    assert backlog.side_value(1.0, "SIDE_BUY") == 1 and backlog.side_value(None, "SIDE_SELL") is None


def test_backlog_fetches_each_market_once_and_resumes(tmp_path):
    db = tmp_path / "t.db"
    make_db(db)
    client = Client({"old": "1", "new": [429, "0"], "late": None})
    assert backlog.run(db, lambda: client, limiter()) == 0
    assert sorted(client.calls) == ["late", "new", "new", "old"]
    assert backlog.run(db, lambda: client, limiter()) == 0
    assert len(client.calls) == 4
    rows = dict(sqlite3.connect(db).execute("SELECT market_slug,status FROM market_settlements"))
    assert rows == {"old": "settled", "new": "settled", "late": "none"}


def test_backlog_stops_on_refusal_and_on_disagreement(tmp_path):
    make_db(tmp_path / "a.db")
    client = Client({"old": 403})
    assert backlog.run(tmp_path / "a.db", lambda: client, limiter()) == 3
    make_db(tmp_path / "b.db", stored="0")
    client = Client({"old": "1"})
    assert backlog.run(tmp_path / "b.db", lambda: client, limiter()) == 4
    assert client.calls == ["old"]


def test_report_uses_first_pre_tip_price_and_side(tmp_path):
    db = tmp_path / "t.db"
    make_db(db)
    client = Client({"old": "0.85", "new": "0", "late": "1"})
    conn = sqlite3.connect(db)
    conn.execute("UPDATE evaluated_legs SET exchange_settlement=.85 WHERE id=1")
    conn.commit()
    assert backlog.run(db, lambda: client, limiter()) == 0
    legs, info = report.load(conn)
    assert info["late_rows"] == 1 and info["total"] == 3 and len(legs) == 2
    leg = next(l for l in legs if l["event"] == "g2")
    assert (leg["price"], leg["tier"], leg["value"], leg["date"]) == (.9, "PURPLE", 1, "2026-11-21")
    result = report.summarise(legs, resamples=100)
    assert result["n"] == 1 and result["edge"] == pytest.approx(1 - .9 - .0695 * .9 * .1)
    assert "Purple + green" in report.build(conn)
