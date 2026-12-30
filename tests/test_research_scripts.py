"""The two study scripts, on small made-up inputs. No network and no saved data."""
import json
import math
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import hit_count_history as history_script
import polymarket_collect as collect_script
import polymarket_only_study as study_script
from parlaybot.hit_count_rules import ET


def point(moment, price, short=.2):
    return {"timestamp": int(moment.timestamp()), "longPrice": price, "shortPrice": short}


def test_price_is_the_last_one_at_or_before_the_check_and_at_most_ten_minutes_old():
    check = datetime(2026, 12, 5, 12, 15, tzinfo=ET)
    at = lambda minute, second=0: check.replace(minute=minute, second=second)
    after = point(at(15, 1), .99)
    assert history_script.at_checks([point(at(6), .80), point(at(14), .82), after], [check])[0][0] == .82
    assert history_script.at_checks([point(check, .83), after], [check])[0][0] == .83
    assert history_script.at_checks([point(at(5), .81), after], [check])[0][0] == .81
    assert history_script.at_checks([point(at(4, 59), .81), after], [check]) == [None]
    assert history_script.at_checks([point(check, 0)], [check])[0][0] is None


def test_checks_are_on_the_eastern_date_and_before_tipoff():
    times = lambda tip: [c.strftime("%m-%d %H:%M") for c in history_script.checks_for(tip)]
    assert times(datetime(2026, 12, 6, 0, 30, tzinfo=timezone.utc)) == ["12-05 12:15", "12-05 17:45"]
    assert times(datetime(2026, 12, 5, 17, 45, tzinfo=ET)) == ["12-05 12:15"]
    assert times(datetime(2026, 12, 5, 12, 0, tzinfo=ET)) == []


@pytest.fixture
def small_study(tmp_path, monkeypatch):
    """Two props already judged; prices and spreads as the collector would have saved them."""
    monkeypatch.setattr(history_script, "FOLDER", tmp_path)
    monkeypatch.setattr(history_script, "rules_hash", lambda: "test")
    tip = datetime(2026, 12, 5, 19, 0, tzinfo=ET)
    prop = lambda slug, stat: {"slug": slug, "game": "g1", "team": "Home", "stat": stat, "yes": 1, "tip": tip, "checks": history_script.checks_for(tip), "period": "holdout"}

    def run(props, prices, spreads):
        chosen = [prop(*p) for p in props]
        monkeypatch.setattr(history_script, "candidates", lambda: (history_script.Counter(), chosen))
        conn = history_script.connect()
        with conn:
            conn.executemany("INSERT INTO prices VALUES(?,?)", [(s, json.dumps(p)) for s, p in prices.items()])
            conn.executemany("INSERT INTO spreads VALUES(?,?)", [(s, json.dumps(p)) for s, p in spreads.items()])
        conn.close()
        history_script.results()
        return (tmp_path / "historical-results.md").read_text()
    return run


def test_one_entry_per_prop_at_the_first_check_that_qualifies(small_study):
    text = small_study([("a", "REB"), ("b", "REB")], {"a": [[.80, .2, 1], [.90, .1, 2]], "b": [[.95, .05, 1], [.90, .1, 2]]}, {})
    holdout = text.split("## Already-seen")[0]
    assert "| All | 2 | 1 | 100.0% | 85.0 |" in holdout
    assert "| 12:15 ET entry | 1 | 1 | 100.0% | 80.0 |" in holdout and "| 17:45 ET entry | 1 | 1 | 100.0% | 90.0 |" in holdout


def test_big_favorite_is_skipped_for_points_but_not_rebounds(small_study):
    price = [[.80, .2, 1], [.80, .2, 2]]
    text = small_study([("a", "PTS"), ("b", "REB")], {"a": price, "b": price}, {"g1": [["Home", 9.5], ["Home", 9.5]]})
    assert "| PTS | 0 |" in text and "| REB | 1 |" in text and "'big favorite': 1" in text


def test_results_stop_when_a_price_or_spread_was_never_collected(small_study):
    with pytest.raises(SystemExit, match="prices were never collected"):
        small_study([("a", "REB")], {}, {})
    with pytest.raises(SystemExit, match="spread for g1 was never collected"):
        small_study([("a", "PTS")], {"a": [[.80, .2, 1], None]}, {})


def test_study_brackets_and_estimates():
    boxes, _, _, bad = study_script.brackets([("PTS", 20, 1), ("PTS", 25, 0), ("REB", 5, 1), ("AST", 4, .5)])
    assert boxes["PTS"] == (20, 24) and boxes["REB"] == (5, math.inf) and not bad
    assert boxes["AST"] is None and boxes["PRA"] is None
    assert study_script.estimate((20, 24)) == 22 and study_script.estimate((5, math.inf)) == 5 and study_script.estimate(None) is None
    boxes, _, _, bad = study_script.brackets([("PTS", 20, 1), ("PTS", 15, 0), ("REB", 5, 1)])
    assert bad == {"PTS"} and boxes["PTS"] is None and boxes["REB"] == (5, math.inf)


def test_study_uses_only_visible_games_finished_before_the_prop_was_seen():
    seen = datetime(2026, 11, 25, 12, 15, tzinfo=ET)
    entry = lambda day, finished, visible=True: {"day": day, "finished": finished, "visible": visible}
    good = entry("2026-11-24", "2026-11-25T03:00:00Z")
    others = [entry("2026-11-25", "2026-11-25T15:00:00Z"), entry("2026-11-26", "2026-11-27T03:00:00Z"),
              entry("2026-11-24", "2026-11-25T18:00:00Z"), entry("2026-11-23", ""), entry("2026-11-22", "2026-11-23T03:00:00Z", False)]
    assert study_script.prior({"player": [*others, good]}, "player", seen) == [good]


def test_collector_saves_finished_games_and_flags_preseason(tmp_path, monkeypatch):
    (tmp_path / "data/polymarket-study").mkdir(parents=True)
    monkeypatch.setattr(collect_script, "BASE", tmp_path)
    monkeypatch.setattr(collect_script, "SECONDS_BETWEEN_REQUESTS", 0)
    market = lambda slug, kind, price: {"slug": slug, "sportsMarketType": kind, "line": 20, "title": "Player: at least 20 points", "metadata": {"playerName": "Player"},
                                        "marketSides": [{"long": True, "price": price, "team": {"name": "Home"}}, {"long": False, "price": "0"}]}
    event = lambda **changes: {"title": "Game", "startTime": "2026-12-06T00:30:00Z", "finishedTimestamp": "2026-12-06T03:00:00Z", "score": "100-90", "ended": True, "closed": True,
                               "teams": [{"name": "Away"}, {"name": "Home"}], "markets": [market("p", "basketball_player_points", "1"), market("t", "basketball_player_threes", "1")], **changes}
    events = {"nba-aaa-bbb-2026-12-05": event(), "nba-ccc-ddd-2026-12-05": event(ended=False),
              "nba-eee-fff-2026-10-19": event(tags=[{"slug": "nba-preseason"}], markets=[market("q", "basketball_player_points", None)])}

    class FakeClient:
        def __init__(self, *args): pass

        def _request(self, method, path, query=None, retries=0):
            assert method == "GET"
            if path == "/v1/events":
                return {"events": [{"slug": s, "startTime": "x"} for s in [*events, "nba-champion"]]}
            return {"event": events[path.rsplit("/", 1)[1]]}

    monkeypatch.setattr(collect_script, "PolymarketUS", FakeClient)
    collect_script.main()
    conn = sqlite3.connect(tmp_path / "data/polymarket-study/study.db")
    assert conn.execute("SELECT slug,home,props,preseason FROM games ORDER BY slug").fetchall() == [("nba-aaa-bbb-2026-12-05", "Home", 1, 0), ("nba-eee-fff-2026-10-19", "Home", 1, 1)]
    assert conn.execute("SELECT market_slug,player,team,stat,line,inclusive,yes FROM props ORDER BY market_slug").fetchall() == [
        ("p", "Player", "Home", "PTS", 20, 1, 1), ("q", "Player", "Home", "PTS", 20, 1, None)]
