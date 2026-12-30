import json
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import check_tier_parity as parity
from parlaybot import purple_rules, purple_test, stats_feed
from parlaybot.dashboard_purple import render_purple_test
from parlaybot.pm_client import PMError
from parlaybot.stats_feed import StatsFeed, StatsUnavailable

NOW = datetime(2026, 12, 29, 17, 15, tzinfo=timezone.utc)      # 12:15 ET
TODAY = date(2026, 12, 29)
TIP = "2026-12-30T00:00:00Z"
HAWKS = {"id": 1, "name": "Hawks", "full_name": "Atlanta Hawks"}
BULLS = {"id": 5, "name": "Bulls", "full_name": "Chicago Bulls"}


class Reply:
    def __init__(self, status, body=None):
        self.status_code, self.body = status, body

    def json(self):
        if self.body is None:
            raise ValueError("not json")
        return self.body


class FakeApi:
    """Serves BALLDONTLIE-shaped pages. `fail` maps a path to replies to give first."""

    def __init__(self, games=16, minutes="33:20", points=25):
        self.requests, self.fail = [], {}
        self.games = [{"id": 100 + i, "date": (date(2026, 12, 28) - timedelta(days=2 * i)).isoformat(), "status": "Final", "status_state": "final",
                       "postseason": False, "postponed": False, "ist_stage": None, "home_team": HAWKS, "visitor_team": BULLS,
                       "home_team_score": 110, "visitor_team_score": 104} for i in range(games)]
        self.stats = {}
        for game in self.games:
            rows = []
            for team in (HAWKS, BULLS):
                for slot in range(6):
                    star = slot == 0
                    rows.append({"id": game["id"] * 100 + team["id"] * 10 + slot, "min": minutes if star else "20", "pts": points if star else 6,
                                 "reb": 5, "ast": 3, "game": {"id": game["id"]}, "team": team,
                                 "player": {"id": team["id"] * 10 + slot, "first_name": "Star" if star else f"Bench{'abcdef'[slot]}",
                                            "last_name": team["name"], "position": "G-F" if star else "F"}})
            rows.append({"id": game["id"] * 100 + 99, "min": "00", "pts": 0, "reb": 0, "ast": 0, "game": {"id": game["id"]}, "team": HAWKS,
                         "player": {"id": 999, "first_name": "Did", "last_name": "Notplay", "position": "C"}})
            self.stats[game["id"]] = rows
        self.injuries = [{"player": {"first_name": "Hurt", "last_name": "Guy", "team_id": 5}, "status": "Out", "description": "out", "return_date": "Jan 5"}]

    def get(self, url, params, headers, timeout):
        path = url.removeprefix(stats_feed.BASE_URL)
        query = {}
        for key, value in params:
            query.setdefault(key, []).append(value)
        self.requests.append((path, query, headers))
        if self.fail.get(path):
            reply = self.fail[path].pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        if path == "/v1/games":
            data = self.games if query["season_type"] == ["regular"] else []
        elif path == "/v1/stats":
            data = [row for game_id in query["game_ids[]"] for row in self.stats[game_id]]
        elif path == "/v1/players/active":
            data = [{"id": team["id"] * 10 + s, "first_name": "Star" if s == 0 else f"Bench{'abcdef'[s]}", "last_name": team["name"],
                     "position": "G-F" if s == 0 else "F", "team": team} for team in (HAWKS, BULLS) for s in range(6)]
            data += [{"id": 5000 + i, "first_name": "Other", "last_name": str(i), "position": "G", "team": {"id": 77}} for i in range(300)]
        else:
            data = self.injuries
        start = int(query.get("cursor", [0])[0])
        meta = {"per_page": 100}
        if start + 100 < len(data):
            meta["next_cursor"] = start + 100
        return Reply(200, {"data": data[start:start + 100], "meta": meta})


def make_feed(conn, api):
    clock = [0.0]
    return StatsFeed("test-key", conn, session=api, clock=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + s))


@pytest.fixture
def conn(cfg):
    connection = purple_test.connect(cfg.db_path)
    yield connection
    connection.close()


# ---------------------------------------------------------------- stats feed
def test_feed_pages_caches_and_sends_key_only_in_header(conn):
    api = FakeApi()
    feed = make_feed(conn, api)
    assert feed.sync(TODAY) == {"season_games": 16, "box_scores_fetched": 16}
    first = len(api.requests)
    assert all("test-key" not in str(query) and headers == {"Authorization": "test-key"} for _, query, headers in api.requests)
    assert any("cursor" in query for path, query, _ in api.requests if path == "/v1/stats") is False
    assert feed.sync(TODAY)["box_scores_fetched"] == 2             # only the last three days are checked again
    assert len(api.requests) - first == 3
    assert len(feed.roster()) == 312                                # four pages


def test_feed_limits_requests_and_waits_after_429(conn):
    api = FakeApi()
    clock, sleeps = [0.0], []

    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds
    feed = StatsFeed("k", conn, session=api, clock=lambda: clock[0], sleep=sleep)
    api.fail["/v1/player_injuries"] = [Reply(429)]
    feed.injuries(TODAY)
    assert 30 in sleeps
    clock[0] = 1000
    feed._get("/v1/player_injuries", [])
    before = clock[0]
    feed._get("/v1/player_injuries", [])
    assert clock[0] - before >= 1.09


@pytest.mark.parametrize("replies", [[Reply(401)], [Reply(500)] * 4, [Reply(200, None)], [Reply(200, {"data": []})],
                                     [stats_feed.requests.ConnectionError("https://secret")] * 4])
def test_feed_faults_raise_unavailable_without_details(conn, replies):
    api = FakeApi()
    api.fail["/v1/player_injuries"] = replies
    with pytest.raises(StatsUnavailable) as caught:
        make_feed(conn, api).injuries(TODAY)
    assert "secret" not in str(caught.value) and "test-key" not in str(caught.value)


def test_missing_key_and_missing_box_score(conn):
    with pytest.raises(StatsUnavailable):
        StatsFeed("", conn)
    api = FakeApi()
    api.stats[100] = api.stats[100][:3]
    feed = make_feed(conn, api)
    feed.sync(TODAY)
    assert feed.incomplete_teams(TODAY) == {1, 5}
    assert conn.execute("SELECT COUNT(*) FROM stats_feed_lines WHERE game_id=100").fetchone()[0] == 0


# ---------------------------------------------------------------- rules adapter
def test_players_logs_use_only_earlier_games_and_rule_formats(conn):
    make_feed(conn, FakeApi()).sync(TODAY)
    history = purple_rules.History(conn)
    players, stars = purple_rules.build_players(history.roster_as_of("2026-12-20"), history, "2026-12-20")
    star = next(p for p in players if p.name == "Star Hawks")
    assert star.position == "G" and star.team == "Atlanta Hawks" and star.game_logs[0]["date"] == "2026-12-18"
    assert star.game_logs[0]["MIN"] == 33 and star.game_logs[0]["margin"] == 6
    assert ("atlanta hawks", "star hawks") in stars and len(stars) == 4
    assert "Did Notplay" not in {p.name for p in players}


def test_team_names_match_saved_rules():
    assert purple_rules.team_name("Los Angeles Clippers") == "LA Clippers"
    assert purple_rules.team_name("Portland Trail Blazers") == "Portland Trail Blazers"
    assert purple_rules.teams_in_label("POR Trail Blazers vs. PHI 76ers") == ["Philadelphia 76ers", "Portland Trail Blazers"]
    assert len(purple_rules.NICKNAMES) == 30


def test_hash_changes_with_settings(monkeypatch):
    before = purple_rules.rules_hash()
    assert before == purple_rules.rules_hash()
    monkeypatch.setenv("BLOWOUT_SPREAD", "7")
    assert purple_rules.rules_hash() != before


# ---------------------------------------------------------------- recorder
class FakeMarkets:
    def __init__(self, ask="0.80", size="50", player="Star Hawks", tip=TIP):
        self.ask, self.size, self.settlements, self.book_error = ask, size, {}, None
        market = lambda slug, line, quote: {
            "slug": slug, "title": f"{player} {line}+ points", "question": f"Will {player} record at least {line} points?", "active": True, "closed": False,
            "comboEnabled": True, "marketType": "props", "sportsMarketType": "basketball_player_points", "line": line, "feeCoefficient": 0.11,
            "subject": {"name": player, "subjectType": "player"}, "bestAskQuote": {"value": quote}, "bestBidQuote": {"value": "0.70"},
            "marketSides": [{"description": "Yes", "long": True}, {"description": "No", "long": False}]}
        spread = {"slug": "spread", "sportsMarketType": "basketball_team_full_game_spread", "active": True, "closed": False,
                  "marketSides": [{"description": "-3.5", "long": True, "quote": {"value": ".5"}, "team": {"name": "Atlanta Hawks"}},
                                  {"description": "+3.5", "long": False, "quote": {"value": ".5"}, "team": {"name": "Chicago Bulls"}}]}
        self.event = {"slug": "nba-chi-atl", "gameId": "77", "title": "CHI Bulls vs. ATL Hawks", "startTime": tip, "active": True,
                      "markets": [market("star-18", 18, ask), market("star-40", 40, "0.60"), spread]}

    def league_events(self, slug, **query):
        return {"events": [self.event]}

    def event_by_slug(self, slug):
        return {"event": self.event}

    def _request(self, method, path):
        assert method == "GET" and path.endswith("/book")
        if self.book_error:
            raise PMError("book", self.book_error)
        return {"marketData": {"offers": [{"px": {"value": "0.99"}, "qty": "500"}, {"px": {"value": self.ask}, "qty": self.size}]}}

    def settlement(self, slug):
        value = self.settlements.get(slug, 404)
        if value in (404, 403):
            raise PMError("no", value)
        return {"settlement": value}


def ready(conn, api, snapshots=3):
    purple_test.set_state(conn, "parity", {"passed": True, "hash": purple_rules.rules_hash()})
    assert purple_test.lock(conn, NOW) == "locked"
    feed = make_feed(conn, api)
    for back in range(1, snapshots + 1):
        with conn:
            conn.execute("INSERT INTO stats_feed_injuries VALUES(?,?,?)", ((TODAY - timedelta(days=back)).isoformat(), "x", "[]"))
    return lambda _: feed


def run_record(cfg, conn, pm, feed, now=NOW, alerts=None):
    return purple_test.record(cfg, conn, pm, feed, now=now, clock=lambda: now, alert=lambda _, text: (alerts if alerts is not None else []).append(text))


def test_records_purple_once_with_price_size_inputs_and_hash(cfg, conn):
    feed, pm = ready(conn, FakeApi()), FakeMarkets()
    result = run_record(cfg, conn, pm, feed)
    assert result["status"] == "ok" and result["counts"]["recorded_purple"] == 1 and result["error_count"] == 0
    assert run_record(cfg, conn, pm, feed)["counts"].get("recorded_purple") is None
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM purple_test_entries").fetchall()
    assert len(rows) == 1
    row = rows[0]
    assert (row["tier"], row["ask"], row["ask_size"], row["usd_at_ask"], row["fee_rate"]) == ("PURPLE", .8, 50, 40, .0695)
    assert row["rules_hash"] == purple_rules.rules_hash() and row["tip_time"].startswith("2026-12-30T00:00")
    assert len(json.loads(row["inputs"])["game_logs"]) == 15


def test_price_at_the_book_decides_the_tier(cfg, conn):
    feed, pm = ready(conn, FakeApi()), FakeMarkets()
    pm.ask = "0.97"                                                 # moved above the 93c rule limit since the listing
    result = run_record(cfg, conn, pm, feed)
    assert result["counts"]["changed_at_book"] == 1 and conn.execute("SELECT COUNT(*) FROM purple_test_entries").fetchone()[0] == 0


def test_nothing_recorded_after_tip_or_during_warmup(cfg, conn):
    feed = ready(conn, FakeApi(), snapshots=2)
    assert run_record(cfg, conn, FakeMarkets(), feed)["status"] == "warming_up"
    with conn:
        conn.execute("INSERT INTO stats_feed_injuries VALUES('2026-12-20','x','[]')")
    assert run_record(cfg, conn, FakeMarkets(tip="2026-12-29T17:00:00Z"), feed)["games"] == 0
    assert conn.execute("SELECT COUNT(*) FROM purple_test_entries").fetchone()[0] == 0


def test_feed_down_is_logged_and_next_run_recovers(cfg, conn):
    api = FakeApi()
    feed = ready(conn, api)
    api.fail["/v1/games"] = [Reply(503)] * 4
    down = run_record(cfg, conn, FakeMarkets(), feed)
    assert down["status"] == "feed_down" and "503" in down["reason"]
    assert run_record(cfg, conn, FakeMarkets(), feed)["counts"]["recorded_purple"] == 1


def test_missing_box_score_and_book_error_skip_only_what_they_affect(cfg, conn):
    api = FakeApi()
    api.stats[100] = []
    feed = ready(conn, api)
    assert run_record(cfg, conn, FakeMarkets(), feed)["skipped_games"] == {"CHI Bulls vs. ATL Hawks": "stats feed is missing an earlier box score"}
    api.stats[100] = FakeApi().stats[100]
    pm = FakeMarkets()
    pm.book_error = 500
    result = run_record(cfg, conn, pm, feed)
    assert result["status"] == "ok" and result["error_count"] == 1


def test_injured_player_is_not_purple(cfg, conn):
    api = FakeApi()
    api.injuries = [{"player": {"first_name": "Star", "last_name": "Hawks", "team_id": 1}, "status": "Out"}]
    assert "PURPLE" not in run_record(cfg, conn, FakeMarkets(), ready(conn, api))["counts"]


def test_rule_change_stops_recording_and_alerts_once(cfg, conn, monkeypatch):
    feed, alerts = ready(conn, FakeApi()), []
    monkeypatch.setenv("BLOWOUT_SPREAD", "5")
    for _ in range(2):
        assert run_record(cfg, conn, FakeMarkets(), feed, alerts=alerts)["status"] == "rules_changed"
    assert len(alerts) == 1
    assert purple_test.lock(conn, NOW).startswith("REFUSED")


def test_lock_needs_a_passing_check_of_these_rules(cfg, conn):
    assert purple_test.lock(conn, NOW).startswith("REFUSED")
    purple_test.set_state(conn, "parity", {"passed": True, "hash": "other"})
    assert purple_test.lock(conn, NOW).startswith("REFUSED")
    assert run_record(cfg, conn, FakeMarkets(), None)["status"] == "not_started"


def test_fee_rate_follows_the_entry_date():
    assert purple_test.fee_rate(datetime(2027, 1, 1, 4, 59, tzinfo=timezone.utc), .11) == .0695
    assert purple_test.fee_rate(datetime(2027, 1, 1, 5, 0, tzinfo=timezone.utc), .11) == .11
    assert purple_test.fee_rate(datetime(2027, 1, 5, tzinfo=timezone.utc), None) == .11


# ---------------------------------------------------------------- settlement, scoring, page
def add_entry(conn, number, tier="PURPLE", settlement=None, ask=.8, usd=40, name="Player", tip=None):
    tip = tip or (NOW - timedelta(days=30) + timedelta(hours=number)).isoformat()
    with conn:
        conn.execute("INSERT INTO purple_test_entries(tier,market_slug,event_slug,game_key,game,player,stat,line,side,recorded_at,tip_time,ask,ask_size,usd_at_ask,"
                     "fee_rate,rules_version,rules_hash,inputs,settlement) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (tier, f"m{number}", "e", str(number // 4), "A vs B", name, "PTS", 10, "SIDE_BUY", "x", tip, ask, 50, usd, .11, "v", "h", "{}", settlement))


def test_settles_from_exchange_and_stops_on_refusal(conn):
    for number in range(4):
        add_entry(conn, number)
    add_entry(conn, 9, tip=(NOW + timedelta(hours=3)).isoformat())
    pm = FakeMarkets()
    pm.settlements = {"m0": "1", "m1": "0.83", "m3": 403}
    result = purple_test.settle(conn, pm, NOW)
    assert (result["status"], result["settled"], result["waiting"]) == ("exchange_error", 2, 1)
    score = purple_test.score(conn.execute("SELECT game_key,ask,fee_rate,settlement FROM purple_test_entries").fetchall(), 100)
    assert (score["settled"], score["void_or_fractional"], score["waiting"]) == (1, 1, 3)
    assert score["edge"] == pytest.approx(1 - .8 - .11 * .8 * .2)


def test_decision_is_made_once_at_200_in_tip_order(cfg, conn, monkeypatch):
    monkeypatch.setattr(purple_test, "RESAMPLES", 200)
    for number in range(205):
        add_entry(conn, number, settlement=None if number == 50 else 1)
    assert purple_test.summarise(conn, NOW)["decision"] is None      # an earlier prop is still waiting
    with conn:
        conn.execute("UPDATE purple_test_entries SET settlement=0.7 WHERE market_slug='m50'")
    decision = purple_test.summarise(conn, NOW)["decision"]
    assert decision["passed"] and decision["result"]["settled"] == 200 and decision["result"]["void_or_fractional"] == 1
    with conn:
        conn.execute("UPDATE purple_test_entries SET settlement=0")
    assert purple_test.summarise(conn, NOW)["decision"] == decision
    purple_test.write_report(cfg, conn, NOW)
    text = (cfg.base_dir / "data" / "purple-test" / "report.md").read_text()
    assert purple_test.PASS_MARK in text and "**PASS**" in text


def test_page_escapes_and_labels_interim(conn):
    assert "not been set up" in render_purple_test(None)
    add_entry(conn, 1, settlement=1, name="<script>x</script>")
    add_entry(conn, 2, name="<b>today</b>", tip=TIP.replace("Z", "+00:00"))
    purple_test.summarise(conn, NOW)
    page = render_purple_test(conn, now=NOW)
    assert "<script>" not in page and "&lt;b&gt;today" in page and "not a decision" in page and "1 of 200" in page


def test_dashboard_route_needs_login(cfg, conn, monkeypatch):
    import base64, threading, urllib.error, urllib.request
    from http.server import ThreadingHTTPServer
    from parlaybot.dashboard import make_handler
    from parlaybot.db import DB
    DB(cfg.db_path).conn.close()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cfg, "admin", "correct-horse-battery"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/purple-test"
    try:
        with pytest.raises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(url, timeout=5)
        assert caught.value.code == 401
        request = urllib.request.Request(url, headers={"Authorization": "Basic " + base64.b64encode(b"admin:correct-horse-battery").decode()})
        body = urllib.request.urlopen(request, timeout=5).read().decode()
        assert "0 of 200" in body and 'href="/purple-test"' in body
    finally:
        server.shutdown()


# ---------------------------------------------------------------- parity
def test_parity_rebuilds_saved_tiers_and_fails_on_disagreement(cfg, conn):
    from parlaybot.db import DB
    make_feed(conn, FakeApi(games=40)).sync(TODAY)
    DB(cfg.db_path).conn.close()
    measured = {"injury_status": "not listed", "returning_teammates": [], "spread_favorite": "Atlanta Hawks", "spread_margin": 3.5}
    details = json.dumps({"checks": {"combo_eligible": True, "over_side": True}, "measurements": measured, "candidate": {"outcome": "Yes", "position": "G"}})

    def save(slug, tier):
        with conn:
            conn.execute("INSERT INTO evaluated_legs(run_id,observed_at,market_slug,side,tip_time,player,team,stat,line,line_inclusive,price,tier) "
                         "VALUES(1,'2026-12-02T17:15:00+00:00',?,'SIDE_BUY','2026-12-03T00:00:00+00:00','Star Hawks','Atlanta Hawks','PTS',18,1,.8,?)", (slug, tier))
            conn.execute("INSERT INTO strategy_leg_filters(run_id,strategy,event_slug,market_slug,side,passed,details) VALUES(1,'A','e',?,'SIDE_BUY',1,?)", (slug, details))
    save("a", "PURPLE")
    good = parity.compare(conn)
    assert good["passed"] and good["purple"]["both"] == 1
    save("b", "GREEN")
    bad = parity.compare(conn)
    assert not bad["passed"] and bad["purple"]["saved_kept"] == 1 and bad["purple"]["rebuilt_confirmed"] == .5
    assert bad["mismatches"][0]["market"] == "b"
