"""Hit count v1: the locked rules at their edges. Synthetic games only, no network and no saved data."""
import hashlib
import math
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from parlaybot import hit_count_rules as rules
from parlaybot.hit_count_rules import ET, History, cleared, main_spread, plain_name, price_ok, score, spread_reason, stat_ranges

CHECK = datetime(2026, 12, 20, 12, 15, tzinfo=ET)
TEAM, OTHER = "Home Team", "Away Team"
HIT, MISS, UNSURE = [("PTS", 20, 1)], [("PTS", 20, 0)], [("PTS", 10, 1), ("PTS", 30, 0)]


def game(slug, start, hours=2.5):
    return slug, start.isoformat(), (start + timedelta(hours=hours)).isoformat(), OTHER, TEAM


def build(results, first=1, extra_games=(), extra_props=(), team=TEAM):
    """results: newest first, one list of (stat, line, yes) per game; None means no props for the player."""
    games, props = list(extra_games), list(extra_props)
    for index, rows in enumerate(results):
        start = (CHECK - timedelta(days=first + index)).replace(hour=19, minute=0)
        games.append(game(f"g{index}", start))
        props += [(f"g{index}", "Test Player", team, *row) for row in rows or []]
    return History(games, props)


def judge(history, line=20, stat="PTS", check=CHECK, team=TEAM):
    return history.judge("Test Player", team, stat, line, check)


def test_locked_files_match_the_hash_in_the_saved_report():
    root = Path(rules.__file__).resolve().parent.parent
    content = (root / "docs/research/hit-count-v1-rules.md").read_bytes() + Path(rules.__file__).read_bytes()
    assert hashlib.sha256(content).hexdigest() == "866bca12347dbb3ecd37ea10913aeeb1b8924c42786c840bac14fc2e2eebd9c8"


@pytest.mark.parametrize("ask,allowed", [(.5499, False), (.55, True), (.93, True), (.9301, False), (None, False)])
def test_price_window_includes_both_ends(ask, allowed):
    assert price_ok(ask) is allowed


@pytest.mark.parametrize("results,expected", [
    ([HIT] * 9 + [MISS] + [HIT] * 4 + [MISS], "ok"),                        # exactly 9 of 10 and 13 of 15
    ([HIT] * 8 + [MISS] * 2 + [HIT] * 5, "not enough hits"),                # 8 of 10, 13 of 15
    ([HIT] * 9 + [MISS] + [HIT] * 3 + [MISS] * 2, "not enough hits"),       # 9 of 10, 12 of 15
    ([HIT] * 8 + [UNSURE] + [MISS] + [HIT] * 5, "uncertain counts"),        # the unknown game could decide it
    ([HIT] * 9 + [UNSURE] + [HIT] * 4 + [MISS], "ok"),                      # certain hits are already enough
    ([HIT] * 7 + [UNSURE] + [MISS] * 2 + [HIT] * 5, "not enough hits"),     # even a hit would not be enough
    ([HIT] * 14, "too few games"),
])
def test_hit_counts_at_the_limits(results, expected):
    assert judge(build(results))[0] == expected


def test_uncertain_game_is_not_replaced_by_an_older_hit():
    reason, counts = judge(build([UNSURE] * 2 + [HIT] * 13 + [HIT] * 5))
    assert reason == "uncertain counts"
    assert counts["hits_l10"] == 8 and counts["uncertain_l10"] == 2 and counts["hits_l15"] == 13


def test_void_games_do_not_count_as_usable():
    assert judge(build([[("PTS", 20, 0.5)]] + [HIT] * 14)) == ("too few games", {"games": 14})


def test_needs_four_of_the_teams_last_five_games():
    assert judge(build([None] + [HIT] * 15))[0] == "ok"
    reason, counts = judge(build([None, None] + [HIT] * 15))
    assert reason == "missed recent team games" and counts["team_games"] == 3


def test_games_for_a_former_team_do_not_count_toward_recent_team_games():
    history = build([HIT] * 15, team=OTHER)
    assert judge(history, team=OTHER)[0] == "ok"
    assert judge(history, team=TEAM)[0] == "missed recent team games"


def test_later_and_same_day_games_never_change_the_verdict():
    base = [HIT] * 15       # any extra miss that slipped in would change the counts
    later = [game("same-day", CHECK.replace(hour=0, minute=30), hours=2), game("tonight", CHECK.replace(hour=19)), game("tomorrow", CHECK + timedelta(days=1))]
    props = [(g[0], "Test Player", TEAM, "PTS", 20, 0) for g in later]
    for index in range(len(later)):
        assert judge(build(base, extra_games=[later[index]], extra_props=[props[index]])) == judge(build(base))


@pytest.mark.parametrize("finished,used", [((6, 15), True), ((6, 16), False)])
def test_earlier_game_must_have_finished_six_hours_before(finished, used):
    late = ("late", CHECK.replace(day=19, hour=23, minute=0).isoformat(), CHECK.replace(hour=finished[0], minute=finished[1]).isoformat(), OTHER, TEAM)
    history = build([HIT] * 15, first=2, extra_games=[late], extra_props=[("late", "Test Player", TEAM, "PTS", 20, 0)])
    assert judge(history)[1]["hits_l15"] == (14 if used else 15)


def test_utc_start_after_midnight_belongs_to_the_previous_eastern_day():
    # 00:30 UTC on Dec 20 is 7:30 pm Eastern on Dec 19, so it is an earlier game at the Dec 20 check.
    late = ("utc", "2026-12-20T00:30:00Z", "2026-12-20T03:00:00Z", OTHER, TEAM)
    history = build([HIT] * 15, first=2, extra_games=[late], extra_props=[("utc", "Test Player", TEAM, "PTS", 20, 0)])
    assert judge(history)[1]["hits_l15"] == 14


def test_ranges_use_thresholds_and_the_pra_sum():
    spans = stat_ranges([("PTS", 20, 1), ("PTS", 25, 0), ("REB", 5, 1), ("REB", 7, 0), ("AST", 4, 1), ("AST", 6, 0)])
    assert spans == {"PTS": (20, 24), "REB": (5, 6), "AST": (4, 5), "PRA": (29, 35)}
    assert stat_ranges([("PRA", 30, 1), ("PTS", 21, 0), ("REB", 6, 0)])["AST"] == (5, math.inf)


def test_contradictory_or_void_results_prove_nothing():
    assert stat_ranges([("PTS", 20, 1), ("PTS", 15, 0)]) == dict.fromkeys(rules.STATS, (0, math.inf))
    assert stat_ranges([("PRA", 30, 0), ("PTS", 20, 1), ("REB", 12, 1)]) == dict.fromkeys(rules.STATS, (0, math.inf))
    assert stat_ranges([("PTS", 20, 0.5), ("PTS", None, 1)]) == {}


def test_cleared_only_when_certain():
    assert cleared((20, 24), 20) is True
    assert cleared((20, 24), 25) is False
    assert cleared((20, 24), 22) is None


def test_spread_rule_blocks_only_scoring_props_of_a_big_favorite():
    assert spread_reason("PTS", TEAM, TEAM, 9) == "big favorite"
    assert spread_reason("PRA", TEAM, TEAM, 8.5) is None
    assert spread_reason("PTS", TEAM, OTHER, 12) is None
    assert spread_reason("PTS", TEAM, None, None) == "spread unknown"
    assert spread_reason("REB", TEAM, TEAM, 15) is None and spread_reason("AST", TEAM, None, None) is None


def test_main_spread_is_the_most_balanced_line_with_both_prices_in_range():
    assert main_spread([(3.5, TEAM, .60, .42), (5.5, TEAM, .51, .50), (9.5, OTHER, .71, .30)]) == (TEAM, 5.5)
    assert main_spread([(3.5, TEAM, .30, .70)]) == (TEAM, 3.5)
    assert main_spread([(3.5, TEAM, .29, .70), (4.5, TEAM, None, .5)]) == (None, None)


def test_names_ignore_accents_suffixes_and_punctuation():
    assert plain_name("Luka Dončić") == "luka doncic"
    assert plain_name("Jimmy Butler III") == plain_name("Jimmy Butler")
    assert plain_name("Shai Gilgeous-Alexander") == "shai gilgeous alexander"


def test_fee_and_edge_arithmetic():
    result = score([("g1", .80, 1), ("g2", .60, 0)], resamples=100)
    assert result["hit_rate"] == .5 and result["price"] == pytest.approx(.70)
    assert result["fee"] == pytest.approx((.11 * .8 * .2 + .11 * .6 * .4) / 2)
    assert result["edge"] == pytest.approx(result["hit_rate"] - result["price"] - result["fee"])
    lower = score([("g1", .80, 1), ("g2", .60, 0)], fee_rate=.0695, resamples=100)
    assert lower["edge"] - result["edge"] == pytest.approx((.11 - .0695) * (.16 + .24) / 2)


def test_only_exact_settlements_enter_the_edge():
    settled = [("g1", .80, 1), ("g2", .60, 0)]
    mixed = score(settled + [("g3", .9, .5), ("g4", .9, None)], resamples=50)
    assert (mixed["recorded"], mixed["settled"], mixed["void_or_fractional"], mixed["waiting"]) == (4, 2, 1, 1)
    assert mixed["edge"] == score(settled, resamples=50)["edge"]
    assert "edge" not in score([("g1", .8, None)])


def test_resampling_draws_whole_games():
    # Each game holds a win and a loss at the same price, so every draw of whole games has the same edge.
    rows = [(f"g{i}", .5, value) for i in range(10) for value in (0, 1)]
    by_game = score(rows, resamples=300)
    assert by_game["low"] == pytest.approx(by_game["edge"]) and by_game["high"] == pytest.approx(by_game["edge"])
    by_row = score([(f"row{i}", ask, value) for i, (_, ask, value) in enumerate(rows)], resamples=300)
    assert by_row["high"] - by_row["low"] > .2


def test_resampling_is_repeatable_and_needs_two_games():
    rows = [(f"g{i}", .8, int(i % 5 != 0)) for i in range(20)]
    assert score(rows, resamples=200) == score(rows, resamples=200)
    assert "low" not in score([("g1", .8, 1), ("g1", .7, 0)], resamples=50)
