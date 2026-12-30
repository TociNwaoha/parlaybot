import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from parlaybot import light_purple_page, light_purple_rules as rules, light_purple_test as paper
from parlaybot.hit_count_rules import cleared, stat_ranges
from parlaybot.light_purple_rules import History, Roster, injury_block

NOW = datetime(2026, 11, 21, 22, 45, tzinfo=timezone.utc)      # 17:45 ET
TIP = "2026-11-22T00:30:00Z"
SLUG = "nba-aaa-bbb-2026-11-21"
PUBLISHED_RULES = Path(__file__).resolve().parent.parent / "docs" / "research" / "light-purple-v1-rules.md"
LOCKED_HASH = "ebee043c67f8d8f1b5468188b92ef57f42f9f0a97e584509c0d6326a9cf64acb"      # "combined" in the server's RULES.sha256


@pytest.fixture(autouse=True)
def use_published_rules_text(monkeypatch):
    """data/ is not in the repository, so the hash is taken from the identical copy in docs/research."""
    if not rules.RULES_FILE.exists():
        monkeypatch.setattr(rules, "RULES_FILE", PUBLISHED_RULES)


def around(game, player, stat, low, high, team="A"):
    """Two settled lines that put a stat between low and high."""
    return [(game, player, team, stat, low, 1), (game, player, team, stat, high + 1, 0)]


GAMES = [(f"g{i}", f"2026-11-{i:02d}T00:30:00Z", f"2026-11-{i:02d}T03:00:00Z", "A", "B") for i in range(1, 17)]
PROPS = sum([around(g[0], "Al Best", "PTS", 18, 22) + around(g[0], "Al Best", "REB", 3, 4) + around(g[0], "Cy Dunn", "PTS", 18, 22) for g in GAMES], [])


def history(props=PROPS, games=GAMES):
    return History(games, props)


def judge(line=15, stat="PTS", group="guard", favorite="B", margin=3, h=None, player="Al Best"):
    return (h or history()).judge_light(player, "A", stat, line, NOW, group, favorite, margin)[0]


# ------------------------------------------------------------------ ranges and hits
def test_ranges_from_lines():
    spans = stat_ranges([("PTS", 10, 1), ("PTS", 15, 0)])
    assert spans["PTS"] == (10, 14)
    assert (cleared(spans["PTS"], 10), cleared(spans["PTS"], 15), cleared(spans["PTS"], 12)) == (True, False, None)


def test_void_lines_say_nothing():
    assert stat_ranges([("PTS", 10, .6), ("REB", 4, None)]) == {}


def test_contradictory_lines_are_unknown():
    assert stat_ranges([("PTS", 10, 0), ("PTS", 15, 1)])["PTS"] == (0, float("inf"))


def test_results_after_the_check_are_never_used():
    later = ("late", "2026-11-22T00:30:00Z", "2026-11-22T03:00:00Z", "A", "B")
    h = history(PROPS + around("late", "Al Best", "PTS", 2, 3), GAMES + [later])
    assert "late" not in [g[2] for g in h.window("Al Best", NOW)]


def test_uncertain_game_is_not_replaced_by_an_older_one():
    props = [p for p in PROPS if not (p[1] == "Al Best" and p[0] in ("g16", "g15"))]
    props += [("g16", "Al Best", "A", "REB", 3, 1), ("g15", "Al Best", "A", "REB", 3, 1)]
    assert history(props).judge("Al Best", "A", "PTS", 15, NOW)[0] == "uncertain counts"


# ------------------------------------------------------------------ rules 4 to 11
def test_estimates():
    h = history(around("g1", "Al Best", "PTS", 10, 14) + [("g2", "Al Best", "A", "PTS", 25, 1), ("g3", "Al Best", "A", "REB", 4, 1)])
    assert h.estimates("Al Best", "PTS", h.window("Al Best", NOW)) == [None, 25, 12]


def test_qualifies_and_each_skip_reason():
    assert judge() == "ok"
    assert judge(line=18) == "line too close to the median"
    assert judge(favorite="A", margin=9, line=16) == "big favorite"
    assert judge(favorite="A", margin=9, line=15) == "ok"            # 15 = 75% of 20
    assert judge(favorite="A", margin=8.5, line=16) == "ok"
    assert judge(favorite=None, margin=None) == "spread unknown"


def test_inconsistent_player_is_skipped():
    swing = sum([around(g[0], "Al Best", "PTS", *((15, 17) if i % 2 else (40, 44))) for i, g in enumerate(GAMES)], [])
    assert judge(line=15, h=history(swing)) == "inconsistent"


def test_roles():
    rebounds = lambda low, high: history(sum([around(g[0], "Al Best", "REB", low, high) for g in GAMES], []))
    assert judge(3, "REB", "center", h=rebounds(4, 6)) == "ok"
    assert judge(3, "REB", "forward", h=rebounds(4, 6)) == "role"
    assert judge(5, "REB", "forward", h=rebounds(7, 9)) == "ok"
    assert judge(5, "REB", "guard", h=rebounds(7, 9)) == "role"


def test_needs_all_five_team_games():
    extra = [("g17", "2026-11-17T00:30:00Z", "2026-11-17T03:00:00Z", "A", "B")]
    assert judge(h=history(PROPS, GAMES + extra)) == "missed recent team games"


def test_third_best_stat_is_skipped():
    props = sum([around(g[0], "Al Best", "PTS", 29, 31) + around(g[0], "Al Best", "AST", 9, 11) + around(g[0], "Al Best", "REB", 7, 8) for g in GAMES], [])
    assert judge(5, "REB", "center", h=history(props)) == "not a top-two stat"


def test_name_matching():
    roster = Roster([("Nic Claxton", "A", "C", None), ("Sam Hill", "A", "PG", None), ("Pat Moss", "A", "SF", None), ("Pat Moss", "A", "SG", None)])
    assert roster.find("Nicolas Claxton", "A")["name"] == "Nic Claxton"
    assert roster.find("Nicolas Claxton", "B") is None
    assert roster.find("Sam Hill Jr.", "A")["group"] == "guard"
    assert roster.find("Pat Moss", "A") is None                       # two people: never guess


# ------------------------------------------------------------------ injury rules
def roster(al=None, cy=None, cy_position="SG"):
    return Roster([("Al Best", "A", "PG", al), ("Cy Dunn", "A", cy_position, cy)])


def blocked(today, earlier, stat="PTS"):
    return injury_block(history(), today.find("Al Best", "A"), "A", stat, NOW, today, earlier)


@pytest.mark.parametrize("status", ["Out", "DTD", "GTD", "IR", "Questionable"])
def test_any_injury_status_blocks(status):
    assert blocked(roster(al=status), [roster()] * 3) == "injury status: " + status


def test_returning_teammate():
    healthy, was_out = roster(), roster(cy="Out")
    assert blocked(healthy, [healthy, healthy, was_out]) == "returning teammate: Cy Dunn"
    assert blocked(healthy, [healthy] * 3) is None
    assert blocked(was_out, [was_out] * 3) is None                     # still out
    assert blocked(healthy, [was_out] * 3, "PRA") is None
    assert blocked(roster(cy_position="C"), [was_out] * 3) is None     # different position group


# ------------------------------------------------------------------ the recorder
class FakeReader:
    def __init__(self, ask=.80, tip=TIP, broken=()):
        self.ask, self.tip, self.broken, self.sleeper_calls = ask, tip, broken, 0
        side = {"long": True, "team": {"name": "A"}, "tradable": True, "quote": {"value": str(ask)}}
        self.prop = {"slug": "al-pts-15", "sportsMarketType": "basketball_player_points", "line": 15, "title": "Al Best 15+ points", "status": "MARKET_STATUS_OPEN",
                     "active": True, "closed": False, "metadata": {"playerName": "Al Best"}, "marketSides": [side], "feeCoefficient": .11}
        spread = {"slug": "sp", "sportsMarketType": "basketball_team_full_game_spread", "active": True, "closed": False,
                  "marketSides": [{"description": "+3.5", "team": {"name": "A"}, "quote": ".5"}, {"description": "-3.5", "team": {"name": "B"}, "quote": ".52"}]}
        self.listing = {"slug": SLUG, "title": "A vs. B", "startTime": tip, "teams": [{"name": "A"}, {"name": "B"}]}
        self.detail = {**self.listing, "markets": [self.prop, spread]}
        self.settlement_value = 1

    def polymarket(self, path, **params):
        if any(word in path for word in self.broken):
            raise paper.SourceError(path, 503)
        if path == "/v1/events":
            return {"events": [self.listing, {**self.listing, "slug": "nba-lead-pts-2026-11-21"}]}
        if path.endswith("/book"):
            return {"marketData": {"offers": [{"px": {"value": str(self.ask + .02)}, "qty": "5"}, {"px": {"value": str(self.ask)}, "qty": "50"}]}}
        if path.endswith("/settlement"):
            return {"settlement": self.settlement_value}
        raise AssertionError(path)

    def event(self, slug):
        if "events/slug" in self.broken:
            raise paper.SourceError(slug, 503)
        return self.detail

    def sleeper(self):
        self.sleeper_calls += 1
        if "sleeper" in self.broken:
            raise paper.SourceError("sleeper", 503)
        teams = {"AAA": {"position": "DEF", "first_name": "", "last_name": "A"}}
        return {**teams, **{str(i): {"full_name": f"P{i}", "team": "AAA", "position": "C", "active": True, "injury_status": "Out" if i == 1 else None} for i in range(450)}}


def add_report(conn, day, al=None, cy=None):
    with conn:
        conn.execute("INSERT INTO light_purple_reports VALUES(?,?,?)", (day, day, json.dumps([["Al Best", "A", "PG", al], ["Cy Dunn", "A", "SG", cy]])))


@pytest.fixture
def conn(tmp_path):
    c = paper.connect(tmp_path / "lp.db")
    with c:
        c.executemany("INSERT INTO light_purple_games(slug,start_time,finished,away,home,final) VALUES(?,?,?,?,?,1)", GAMES)
        c.executemany("INSERT INTO light_purple_props VALUES(?,?,?,?,?,?,?)", [(f"m{i}", g, p, t, s, l, y) for i, (g, p, t, s, l, y) in enumerate(PROPS)])
    yield c
    c.close()


@pytest.fixture
def ready(conn):
    for day in ("2026-11-18", "2026-11-19", "2026-11-20", "2026-11-21"):
        add_report(conn, day)
    return conn


def run(conn, reader=None, now=NOW, **kwargs):
    return paper.record(conn, reader or FakeReader(), now, clock=lambda: now, locked=rules.rules_hash(), **kwargs)


def entries(conn):
    return conn.execute("SELECT kind,block_reason,market_slug,ask,ask_size,usd_at_ask,fee_rate FROM light_purple_entries").fetchall()


def test_records_best_ask_and_size_once(ready):
    assert run(ready)["counts"]["entered"] == 1
    assert entries(ready) == [("ENTRY", None, "al-pts-15", .80, 50, 40, .0695)]
    run(ready)
    assert len(entries(ready)) == 1


def test_daily_leader_events_are_not_games(ready):
    run(ready)
    assert [r[0] for r in ready.execute("SELECT slug FROM light_purple_games WHERE final=0")] == [SLUG]


def test_blocked_props_are_saved_apart(conn):
    for day in ("2026-11-18", "2026-11-19", "2026-11-20"):
        add_report(conn, day)
    add_report(conn, "2026-11-21", al="GTD")
    run(conn)
    assert entries(conn)[0][:2] == ("BLOCKED", "injury status: GTD")
    assert paper.summarise(conn, NOW)["results"]["ENTRY"]["recorded"] == 0


@pytest.mark.parametrize("days,status", [((), "no_report"), (("2026-11-21",), "warming_up"), (("2026-11-10", "2026-11-19", "2026-11-20", "2026-11-21"), "warming_up"),
                                         (("2026-11-18", "2026-11-19", "2026-11-20"), "no_report")])
def test_no_entries_without_the_reports(conn, days, status):
    for day in days:
        add_report(conn, day)
    assert run(conn)["status"] == status and entries(conn) == []


def test_no_entry_after_tip_or_before_the_check_time(ready):
    assert run(ready, FakeReader(tip="2026-11-21T22:40:00Z"))["counts"] == {}
    assert run(ready, now=NOW - timedelta(hours=1))["status"] == "too_early"
    slow = paper.record(ready, FakeReader(), NOW, clock=iter([NOW, NOW + timedelta(hours=3)]).__next__, locked=rules.rules_hash())
    assert slow["counts"]["tipped off"] == 1 and entries(ready) == []


@pytest.mark.parametrize("ask,count", [(.54, 0), (.55, 1), (.93, 1), (.94, 0)])
def test_price_limits(ready, ask, count):
    run(ready, FakeReader(ask=ask))
    assert len(entries(ready)) == count


def test_changed_rules_stop_the_recorder(ready):
    assert paper.record(ready, FakeReader(), NOW, clock=lambda: NOW, locked="0" * 64)["status"] == "rules_changed"
    assert entries(ready) == []


def test_unsettled_earlier_game_skips_the_team(ready):
    with ready:
        ready.execute("INSERT INTO light_purple_games(slug,start_time,away,home) VALUES('nba-aaa-ccc-2026-11-20','2026-11-21T00:30:00Z','A','C')")
    assert SLUG in run(ready, FakeReader(broken=("events/slug",)))["skipped_games"]


def test_dry_run_writes_no_entries(conn):
    add_report(conn, "2026-11-21")
    result = run(conn, dry=True)
    assert len(result["rows"]) == 1 and entries(conn) == []


@pytest.mark.parametrize("broken", ["/v1/events", "/book", "events/slug"])
def test_a_source_failure_is_logged_not_raised(ready, broken):
    assert run(ready, FakeReader(broken=(broken,)))["status"] in ("market_error", "partial")
    assert entries(ready) == []


def test_fee_changes_after_the_published_date():
    assert rules.fee_rate(datetime(2027, 1, 1, 4, 0, tzinfo=timezone.utc)) == .0695      # still Dec 31 in New York
    assert rules.fee_rate(datetime(2027, 1, 1, 6, 0, tzinfo=timezone.utc), .11) == .11
    assert rules.fee_rate(datetime(2027, 1, 2, 22, 45, tzinfo=timezone.utc)) == .11


# ------------------------------------------------------------------ report, collection, settlement
def test_injury_report_is_downloaded_once_a_day(conn):
    reader = FakeReader()
    assert paper.report(conn, reader, NOW)["players_on_teams"] == 450
    paper.report(conn, reader, NOW + timedelta(minutes=15))
    assert reader.sleeper_calls == 1
    paper.report(conn, reader, NOW + timedelta(days=1))
    assert reader.sleeper_calls == 2


def test_bad_injury_report_is_not_saved(conn):
    reader = FakeReader()
    reader.sleeper = lambda: {"1": {"full_name": "X", "team": None, "position": "C", "active": True}}
    assert paper.report(conn, reader, NOW)["status"] == "source_down"
    assert paper.report(conn, FakeReader(broken=("sleeper",)), NOW)["status"] == "source_down"
    assert conn.execute("SELECT COUNT(*) FROM light_purple_reports").fetchone()[0] == 0


def test_game_is_saved_only_when_its_lines_are_settled(conn):
    reader, later = FakeReader(), NOW + timedelta(hours=8)
    reader.detail.update(ended=True, closed=True, finishedTimestamp="2026-11-22T03:00:00Z")
    assert paper.collect(conn, reader, later)[0]["waiting"] == [SLUG]
    reader.prop.update(status="MARKET_STATUS_RESOLVED")
    reader.prop["marketSides"][0]["price"] = "1"
    assert paper.collect(conn, reader, later)[0]["saved"] == 1
    assert conn.execute("SELECT yes FROM light_purple_props WHERE market_slug='al-pts-15'").fetchone()[0] == 1


def test_settlement_and_voids(ready):
    run(ready)
    reader = FakeReader()
    assert paper.settle(ready, reader, NOW)["settled"] == 0            # not finished yet
    reader.settlement_value = .62
    assert paper.settle(ready, reader, NOW + timedelta(hours=8))["settled"] == 1
    result = paper.summarise(ready, NOW)["results"]["ENTRY"]
    assert result["void_or_fractional"] == 1 and result["settled"] == 0


def fill(conn, count, value=1, start=0):
    with conn:
        for i in range(start, start + count):
            conn.execute("INSERT INTO light_purple_entries(kind,market_slug,game_slug,player,stat,line,recorded_at,tip_time,ask,ask_size,usd_at_ask,fee_rate,rules_hash,inputs,settlement) "
                         "VALUES('ENTRY',?,?,'P','PTS',10,'',?,.8,10,8,.11,'','{}',?)", (f"e{i}", f"g{i % 20}", f"2026-12-01T{i:05d}", value))


def test_decision_is_made_once_at_200(conn):
    fill(conn, 199)
    assert paper.summarise(conn, NOW)["decision"] is None
    fill(conn, 1, start=199)
    assert paper.summarise(conn, NOW)["decision"]["passed"] is True
    fill(conn, 300, value=0, start=200)
    assert paper.summarise(conn, NOW)["decision"]["passed"] is True


def test_decision_waits_for_an_unsettled_earlier_entry(conn):
    fill(conn, 1, value=None)
    fill(conn, 250, start=1)
    assert paper.summarise(conn, NOW)["decision"] is None


def test_edge_uses_each_entrys_fee():
    result = rules.score([("g", .8, 1, .11), ("h", .8, 0, .0695)])
    assert result["edge"] == pytest.approx(.5 - .8 - (.11 + .0695) / 2 * .16)


# ------------------------------------------------------------------ safety and page
def test_no_order_code_is_loaded_and_only_get_is_used():
    code = "import sys, parlaybot.light_purple_test; print(','.join(m for m in sys.modules if m.startswith('parlaybot.')))"
    loaded = set(subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip().split(","))
    assert loaded == {"parlaybot.light_purple_test", "parlaybot.light_purple_rules", "parlaybot.hit_count_rules"}
    source = open(paper.__file__).read()
    assert not any(word in source for word in (".post(", ".put(", ".delete(", ".patch(", ".request(", "environ", "load_config", "espn"))


def test_locked_rules_match_the_saved_hash():
    if not (paper.FOLDER / "RULES.sha256").exists():
        pytest.skip("rules file is only on the server")
    assert paper.locked_hash() == rules.rules_hash()


def test_published_rules_match_the_locked_hash(monkeypatch):
    monkeypatch.setattr(rules, "RULES_FILE", PUBLISHED_RULES)
    assert rules.rules_hash() == LOCKED_HASH


def test_page(tmp_path):
    assert "not been set up" in light_purple_page.render_light_purple(tmp_path)
    folder = tmp_path / "data" / "light-purple"
    folder.mkdir(parents=True)
    c = paper.connect(folder / "light_purple.db")
    assert "no runs yet" in light_purple_page.render_light_purple(tmp_path)
    fill(c, 2)
    with c:
        c.execute("UPDATE light_purple_entries SET player='<b>x</b>', tip_time='2026-11-22T00:30:00+00:00'")
    paper.log_run(c, NOW, "report", "source_down", reason="<i>bad</i>")
    paper.summarise(c, NOW)
    c.close()
    page = light_purple_page.render_light_purple(tmp_path, NOW)
    assert "Interim numbers: not a decision" in page and "&lt;b&gt;x&lt;/b&gt;" in page and "<b>x</b>" not in page and "<i>bad" not in page
