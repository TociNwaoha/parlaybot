from datetime import datetime, timedelta, timezone

import pytest

from parlaybot.pm_client import PMError
from parlaybot.scores import collect, connect
from parlaybot.swing_score_rules import Tick, minutes_left, trade

NOW = datetime(2026, 12, 31, 0, 40, tzinfo=timezone.utc)


def event(**changes):
    sides = [{"long": True, "team": {"name": "A"}}, {"long": False, "team": {"name": "B"}}]
    market = {"slug": "m", "sportsMarketType": "basketball_team_full_game_winner", "marketType": "moneyline", "status": "MARKET_STATUS_OPEN",
              "bestAskQuote": {"value": "0.62"}, "bestBidQuote": {"value": "0.61"}, "marketSides": sides}
    return {"slug": "nba-aaa-bbb-2026-12-30", "title": "A vs B", "startTime": "2026-12-31T00:00:00Z", "period": "Q2", "elapsed": "08:10",
            "score": "20-32", "live": True, "markets": [market], **changes}


class Fake:
    def __init__(self, *replies):
        self.replies, self.queries = list(replies), []

    def _request(self, method, path, query=None, retries=0):
        self.queries.append(query)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return {"events": reply}


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "scores.db")


def test_records_score_clock_and_price(conn):
    assert collect(Fake([event()]), conn, NOW)["rows"] == 1
    row = conn.execute("SELECT * FROM score_ticks").fetchone()
    assert (row["period"], row["clock"], row["first_score"], row["second_score"], row["ask"], row["bid"]) == ("Q2", "08:10", 20, 32, .62, .61)
    assert conn.execute("SELECT first_team FROM score_games").fetchone()[0] == "A"


def test_no_request_when_nothing_is_near_and_game_ends(conn):
    pm = Fake([event(startTime="2026-12-31T06:00:00Z")], [event(startTime="2026-12-31T06:00:00Z")])
    assert collect(pm, conn, NOW)["rows"] == 0
    assert "skipped" in collect(pm, conn, NOW + timedelta(minutes=1))
    assert len(pm.queries) == 1
    pm = Fake([event(ended=True, score="100-99")])
    collect(pm, conn, NOW + timedelta(hours=1))
    assert tuple(conn.execute("SELECT finished, final_score FROM score_games").fetchone()) == (1, "100-99")


def test_leader_markets_are_skipped(conn):
    assert collect(Fake([event(slug="nba-lead-pts-2026-12-30")]), conn, NOW)["rows"] == 0


def test_records_through_the_early_evening(conn):
    now = datetime(2026, 12, 30, 22, 45, tzinfo=timezone.utc)       # 5:45 PM Eastern
    assert collect(Fake([event(startTime="2026-12-30T22:00:00Z")]), conn, now)["rows"] == 1


def test_refusal_pauses(conn):
    assert "failed" in collect(Fake(PMError("no", 429)), conn, NOW)
    assert "skipped" in collect(Fake(), conn, NOW + timedelta(minutes=5))


def ticks(*rows):
    """rows: (period, clock, lead, ask), a minute apart, after a 75-cent pre-game price."""
    return [Tick(-60, "NS", "", None, .75, .74)] + [Tick(1200 + 60 * i, p, c, lead, a, round(a - .01, 4)) for i, (p, c, lead, a) in enumerate(rows)]


def test_buys_a_real_deficit_and_sells_the_run():
    t = trade(ticks(("Q2", "09:00", -12, .60), ("Q2", "08:00", -11, .61), ("Q2", "05:00", -2, .75)), 0, 0)
    assert (t["buy"], t["how"], t["deficit"], t["quarter"]) == (.61, "target", 11, 2) and t["profit"] > 0


def test_gives_up_when_down_20_and_after_the_third():
    start = (("Q2", "09:00", -12, .60), ("Q2", "08:00", -11, .61))
    assert trade(ticks(*start, ("Q2", "04:00", -21, .40), ("Q2", "03:00", -22, .37)), 0, 0)["sell"] == .36
    assert trade(ticks(*start, ("Q4", "12:00", -5, .55), ("Q4", "11:00", -5, .54)), 0, 0)["how"] == "third quarter over"


@pytest.mark.parametrize("row", [("Q1", "09:00", -8, .60), ("Q3", "09:00", -8, .60), ("Q2", "09:00", -3, .60),
                                 ("Q2", "09:00", -16, .60), ("Q2", "09:00", -8, .72), ("Q2", "09:00", -12, .40)])
def test_no_trade_outside_the_rules(row):
    assert trade(ticks(row, row), 0, 1) is None


def test_clock():
    assert minutes_left("08:30") == 8.5 and minutes_left("") is None


def test_break_after_the_first_quarter_counts_but_halftime_does_not():
    end = lambda name: ticks((name, "", -10, .60), (name, "", -10, .60))
    assert trade(end("End Q1"), 0, 1)["quarter"] == 1
    assert trade(end("End Q2"), 0, 1) is None
