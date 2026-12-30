from parlaybot.markets import candidates_from_market, classify, prop_stat
from parlaybot.research_espn import EspnResearch, blocked_players, norm_name


# ------------------------------------------------------------- classify
def test_classify_types():
    assert classify({"sportsMarketType": "basketball_team_full_game_moneyline"}) == ("moneyline", None)
    assert classify({"sportsMarketTypeV2": "SPORTS_MARKET_TYPE_MONEYLINE"}) == ("moneyline", None)
    assert classify({"sportsMarketType": "basketball_team_first_half_moneyline"}) is None
    assert classify({"sportsMarketType": "basketball_team_first_quarter_winner",
                     "sportsMarketTypeV2": "SPORTS_MARKET_TYPE_MONEYLINE"}) is None
    assert classify({"sportsMarketType": "basketball_team_full_game_spread"}) is None
    assert classify({"sportsMarketType": "basketball_team_total"}) is None
    assert classify({"sportsMarketType": "basketball_player_points"}) == ("prop", "PTS")
    assert classify({"sportsMarketType": "basketball_player_points_rebounds_assists"}) == ("prop", "PRA")
    assert classify({"sportsMarketType": "basketball_player_threes"}) == ("prop", "3PM")
    assert classify({"sportsMarketType": "basketball_player_steals"}) is None
    assert classify({"sportsMarketTypeV2": "SPORTS_MARKET_TYPE_PROP", "title": "Nikola Jokic Rebounds",
                     "subject": {"subjectType": "player"}}) == ("prop", "REB")
    assert classify({"title": "Warriors vs Jazz"}) is None       # untyped -> handled by fallback


def test_prop_stat_words():
    assert prop_stat("Points + Rebounds + Assists") == "PRA"
    assert prop_stat("3-Pointers Made") == "3PM"
    assert prop_stat("Double-Double") is None


def test_market_sides_long_short_and_skips():
    m = {"slug": "ml", "title": "Nuggets vs Pelicans", "sportsMarketType": "basketball_team_full_game_moneyline",
         "bestAskQuote": {"value": "0.66"}, "bestBidQuote": {"value": "0.64"},
         "marketSides": [{"long": False, "description": "Pelicans"}, {"long": True, "description": "Nuggets"}]}
    cs = candidates_from_market(m)
    by = {c.outcome: c for c in cs}
    assert by["Nuggets"].side == "SIDE_BUY" and by["Nuggets"].cost == 0.66
    assert by["Pelicans"].side == "SIDE_SELL" and by["Pelicans"].cost == 0.36
    assert candidates_from_market({**m, "comboEnabled": False}) == []
    assert candidates_from_market({**m, "status": "MARKET_STATUS_HALTED"}) == []
    assert candidates_from_market({**m, "closed": True}) == []


def test_deprecated_outcomes_fallback_from_list_endpoint():
    # Exactly what Codex saw: no type fields, no marketSides, outcomes ["Nuggets","Pelicans"]
    m = {"slug": "aec-nba-den-no-2026-11-14", "title": "Denver Nuggets vs New Orleans Pelicans",
         "outcomes": '["Nuggets","Pelicans"]'}
    cs = candidates_from_market(m)
    assert [(c.outcome, c.side) for c in cs] == [("Nuggets", "SIDE_BUY"), ("Pelicans", "SIDE_SELL")]


def test_props_take_over_side_only():
    m = {"slug": "p", "title": "Curry Points", "sportsMarketType": "basketball_player_points", "line": 19.5,
         "subject": {"name": "Stephen Curry", "subjectType": "player"},
         "marketSides": [{"long": True, "description": "Over 19.5"}, {"long": False, "description": "Under 19.5"}]}
    cs = candidates_from_market(m)
    assert len(cs) == 1 and cs[0].outcome == "Over 19.5" and cs[0].player == "Stephen Curry"
    assert cs[0].stat == "PTS" and cs[0].line == 19.5


# ----------------------------------------------------------------- ESPN
TEAMS = {"sports": [{"leagues": [{"teams": [
    {"team": {"id": "9", "abbreviation": "GS", "displayName": "Golden State Warriors",
              "shortDisplayName": "Warriors", "name": "Warriors", "location": "Golden State"}},
    {"team": {"id": "26", "abbreviation": "UTAH", "displayName": "Utah Jazz",
              "shortDisplayName": "Jazz", "name": "Jazz", "location": "Utah"}},
    {"team": {"id": "13", "abbreviation": "LAL", "displayName": "Los Angeles Lakers",
              "shortDisplayName": "Lakers", "name": "Lakers", "location": "Los Angeles"}},
    {"team": {"id": "12", "abbreviation": "LAC", "displayName": "LA Clippers",
              "shortDisplayName": "Clippers", "name": "Clippers", "location": "Los Angeles"}},
]}]}]}


def _sched(team_id, results):
    evs = []
    for i, (pf, pa) in enumerate(results):
        evs.append({"date": f"2026-11-{10 - i:02d}T00:00Z", "competitions": [{
            "status": {"type": {"completed": True}},
            "competitors": [{"id": team_id, "score": {"value": pf}, "winner": pf > pa},
                            {"id": "x", "score": {"value": pa}, "winner": pa > pf}]}]})
    evs.append({"date": "2026-11-20T00:00Z", "competitions": [{"status": {"type": {"completed": False}},
                                                              "competitors": []}]})
    return {"events": evs}


ROSTER = {"athletes": [{"position": "Guards", "items": [
    {"id": "3975", "displayName": "Stephen Curry", "jersey": "30", "position": {"abbreviation": "PG"}}]}]}
INJ = {"injuries": [
    {"displayName": "Golden State Warriors", "injuries": [
        {"athlete": {"displayName": "Draymond Green"}, "status": "Out", "shortComment": "calf"},
        {"athlete": {"displayName": "Stephen Curry"}, "status": "Day-To-Day", "shortComment": "rest"}]},
    {"displayName": "Boston Celtics", "injuries": [{"athlete": {"displayName": "X"}, "status": "Out"}]}]}
GAMELOG = {
    "labels": ["MIN", "FG", "3PT", "REB", "AST", "PTS"],
    "events": {"1": {"gameDate": "2026-11-08T03:00Z", "opponent": {"abbreviation": "UTAH"}, "gameResult": "W"},
               "2": {"gameDate": "2026-11-06T03:00Z", "opponent": {"abbreviation": "PHX"}, "gameResult": "L"}},
    "seasonTypes": [{"categories": [{"events": [
        {"eventId": "2", "stats": ["33", "9-20", "4-11", "5", "6", "26"]},
        {"eventId": "1", "stats": ["35", "11-19", "6-12", "4", "7", "31"]}]}]}],
}


class FakeResp:
    def __init__(self, data, status=200):
        self._d, self.status_code, self.ok = data, status, status == 200

    def json(self):
        return self._d


class FakeSession:
    def __init__(self, routes):
        self.routes, self.headers = routes, {}

    def get(self, url, timeout=None):
        for k, v in self.routes.items():
            if url.endswith(k):
                return FakeResp(v) if not isinstance(v, int) else FakeResp({}, v)
        return FakeResp({}, 404)


def _espn(routes=None):
    base = {"/teams": TEAMS, "/teams/9/schedule": _sched("9", [(120, 100), (99, 110), (115, 105)]),
            "/teams/26/schedule": _sched("26", [(90, 100), (95, 101)]),
            "/teams/9/roster": ROSTER, "/teams/26/roster": {"athletes": []},
            "/injuries": INJ, "/athletes/3975/gamelog": GAMELOG}
    base.update(routes or {})
    return EspnResearch(pause=0, session=FakeSession(base))


def test_espn_research_full():
    r = _espn().research("Golden State Warriors vs Utah Jazz", players=["Stephen Curry"], n_games=15)
    assert r.ok, r.errors
    assert r.team_form["Golden State Warriors"]["record"] == "2-1"
    assert r.team_form["Utah Jazz"]["last10"] == "0-2"
    assert r.injuries_ok and {i["player"] for i in r.injuries} == {"Draymond Green", "Stephen Curry"}
    p = r.players[0]
    assert p.last_n["PTS"]["median"] == 28.5 and p.last_n["3PM"]["max"] == 6
    assert p.vs_opponent[0]["pts"] == 31 and p.minutes_trend == [35.0, 33.0]
    assert blocked_players(r.injuries) == {"draymond green"}       # Day-To-Day is not blocked


def test_espn_injuries_down_is_flagged_not_fatal():
    r = _espn({"/injuries": 503}).research("Golden State Warriors vs Utah Jazz", players=[])
    assert r.ok and not r.injuries_ok


def test_espn_team_disambiguation():
    e = _espn()
    names = [t["displayName"] for t in e.find_teams("Los Angeles Lakers vs LA Clippers")]
    assert names == ["Los Angeles Lakers", "LA Clippers"]


def test_espn_schedule_down_fails_game():
    r = _espn({"/teams/9/schedule": 500}).research("Golden State Warriors vs Utah Jazz")
    assert not r.ok and "team form" in r.errors[0]


def test_norm_name():
    assert norm_name("Jaren Jackson Jr.") == "jaren jackson"
    assert norm_name("Nikola Jokić") == "nikola jokic"


def test_live_probe_markets_only_keep_full_game_winner():
    """Exact market shapes from the Nov 15 live probe (IND @ PHI): only the moneyline survives."""
    def mk(st, v2, title, sides, slug):
        return {"slug": slug, "title": title, "sportsMarketType": st, "sportsMarketTypeV2": v2,
                "status": "MARKET_STATUS_OPEN", "comboEnabled": True,
                "bestAskQuote": {"value": "0.5"}, "bestBidQuote": {"value": "0.48"},
                "subject": {"name": None, "displayName": None, "subjectType": None},
                "marketSides": [{"long": True, "description": sides[0], "tradable": True},
                                {"long": False, "description": sides[1], "tradable": True}]}
    live = [
        mk("basketball_team_full_game_spread", "SPORTS_MARKET_TYPE_SPREAD",
           "Indiana Pacers wins by over 1.5 points", ("-1.50", "+1.50"), "asc"),
        mk("basketball_game_race_to_points", "SPORTS_MARKET_TYPE_PROP",
           "Philadelphia 76ers first to 10 points", ("Yes", "No"), "race"),
        mk("basketball_game_winning_margin", "SPORTS_MARKET_TYPE_PROP", "IND Pacers by 21+", ("Yes", "No"), "wm"),
        mk("basketball_team_full_game_total", "SPORTS_MARKET_TYPE_TOTAL", "Over 250.5 total points",
           ("Over", "Under"), "tot"),
        mk("basketball_team_first_quarter_winner", "SPORTS_MARKET_TYPE_PROP", "Tie in 1st quarter", ("Yes", "No"), "q1"),
        mk("basketball_game_overtime", "SPORTS_MARKET_TYPE_PROP", "Overtime", ("Yes", "No"), "ot"),
        mk("basketball_team_full_game_winner", "SPORTS_MARKET_TYPE_MONEYLINE",
           "Indiana Pacers vs Philadelphia 76ers", ("Pacers", "76ers"), "aec"),
    ]
    cands = [c for m in live for c in candidates_from_market(m)]
    assert {(c.slug, c.outcome, c.side) for c in cands} == {("aec", "Pacers", "SIDE_BUY"), ("aec", "76ers", "SIDE_SELL")}
