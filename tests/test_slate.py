"""Slate tests using the LIVE Polymarket US shape: list endpoint returns only the
moneyline (with deprecated `outcomes`); event detail returns props via marketSides."""

import json
from dataclasses import replace

from parlaybot.research import GameResearch
from parlaybot.slate import run_slate

from .conftest import NOW, TIP, FakePM


class FakeTG:
    def __init__(self):
        self.sent = []

    def send(self, text, buttons=None):
        self.sent.append((text, buttons))
        return len(self.sent)


def _ml(slug, home, away, ask, bid):
    """Moneyline as the list endpoint returns it today (deprecated outcomes list)."""
    return {"slug": slug, "title": f"{home} vs {away}", "active": True, "closed": False,
            "outcomes": [home.split()[-1], away.split()[-1]],
            "bestAskQuote": {"value": str(ask), "currency": "USD"},
            "bestBidQuote": {"value": str(bid), "currency": "USD"}}


def _ml_detail(slug, home, away, ask, bid):
    m = _ml(slug, home, away, ask, bid)
    m.pop("outcomes")
    m.update(sportsMarketType="basketball_team_full_game_moneyline", comboEnabled=True,
             status="MARKET_STATUS_OPEN",
             marketSides=[{"long": True, "description": home.split()[-1], "tradable": True},
                          {"long": False, "description": away.split()[-1], "tradable": True}])
    return m


def _prop(slug, player, line, ask, bid, stat="points"):
    return {"slug": slug, "title": f"{player} {stat.title()}", "active": True, "closed": False,
            "status": "MARKET_STATUS_OPEN", "comboEnabled": True, "line": line,
            "sportsMarketType": f"basketball_player_{stat}", "sportsMarketTypeV2": "SPORTS_MARKET_TYPE_PROP",
            "subject": {"name": player, "displayName": player, "subjectType": "player"},
            "bestAskQuote": {"value": str(ask)}, "bestBidQuote": {"value": str(bid)}, "volume": 1000,
            "marketSides": [{"long": True, "description": f"Over {line}"},
                            {"long": False, "description": f"Under {line}"}]}


def _pm():
    pm = FakePM()
    pm.events = [
        {"slug": "aec-nba-gs-uta", "title": "Golden State Warriors vs Utah Jazz", "startTime": TIP.isoformat(),
         "markets": [_ml("aec-nba-gs-uta", "Golden State Warriors", "Utah Jazz", 0.80, 0.78)]},
        {"slug": "aec-nba-bos-was", "title": "Boston Celtics vs Washington Wizards", "startTime": TIP.isoformat(),
         "markets": [_ml("aec-nba-bos-was", "Boston Celtics", "Washington Wizards", 0.85, 0.83)]},
    ]
    pm.details = {
        "aec-nba-gs-uta": {"slug": "aec-nba-gs-uta", "markets": [
            _ml_detail("aec-nba-gs-uta", "Golden State Warriors", "Utah Jazz", 0.80, 0.78),
            _prop("curry-pts", "Stephen Curry", 19.5, 0.62, 0.60),
            {"slug": "gs-uta-spread", "title": "Spread", "sportsMarketType": "basketball_team_full_game_spread",
             "marketSides": [{"long": True, "description": "Warriors -8.5"}],
             "bestAskQuote": {"value": "0.5"}, "bestBidQuote": {"value": "0.48"}},
        ]},
        "aec-nba-bos-was": {"slug": "aec-nba-bos-was", "markets": [
            _ml_detail("aec-nba-bos-was", "Boston Celtics", "Washington Wizards", 0.85, 0.83),
            _prop("tatum-pts", "Jayson Tatum", 19.5, 0.70, 0.68),
        ]},
    }
    return pm


def _research_ok(*a, injuries=None, injuries_ok=True, **k):
    return GameResearch(ok=True, teams=["A", "B"], team_form={}, players=[],
                        injuries=injuries or [], injuries_ok=injuries_ok)


def _catalog_ids(user):
    return [l.split(":")[0].strip("- ") for l in user.splitlines() if l.startswith("- g")]


def test_slate_end_to_end_sends_only_priced_parlays(cfg, db):
    seen = {}

    def llm(key, model, user):
        seen["user"] = user
        assert "PROP Stephen Curry PTS (line 19.5): Over 19.5" in user
        assert "MONEYLINE Golden State Warriors vs Utah Jazz: Warriors to win" in user
        assert "Spread" not in user                     # spreads filtered out
        return json.dumps({"parlays": [
            {"legs": [{"id": "g0m0", "p": 0.85}, {"id": "g0m2", "p": 0.75}], "p_joint": 0.66,
             "rationale": "edge"},
            {"legs": [{"id": "g1m0", "p": 0.85}, {"id": "g1m2", "p": 0.70}], "p_joint": 0.595,
             "rationale": "agrees with market"},
        ]})
    tg = FakeTG()
    s = run_slate(cfg, db, _pm(), tg, now=NOW, llm=llm, research=_research_ok)
    ids = _catalog_ids(seen["user"])
    assert ids[:3] == ["g0m0", "g0m1", "g0m2"]          # Warriors, Jazz, Curry over
    assert s["games"] == 2 and s["proposals"] == 2 and s["sent"] == 1, s
    cards = [t for t in tg.sent if t[1]]
    assert len(cards) == 1 and cards[0][1][0][0][1].startswith("a:")
    pending = db.by_status("PENDING")[0]
    legs = db.legs(pending["id"])
    assert [(l["market_slug"], l["side"]) for l in legs] == [("aec-nba-gs-uta", "SIDE_BUY"), ("curry-pts", "SIDE_BUY")]
    assert "injury report checked" in pending["rationale"]
    s2 = run_slate(cfg, db, _pm(), FakeTG(), now=NOW, llm=llm, research=_research_ok)
    assert s2["sent"] == 0                               # same legs never re-sent


def test_short_side_of_moneyline_is_sell(cfg, db):
    def llm(key, model, user):
        return json.dumps({"parlays": [{"legs": [{"id": "g0m1", "p": 0.35}, {"id": "g1m1", "p": 0.30}],
                                        "p_joint": 0.12}]})
    run_slate(cfg, db, _pm(), FakeTG(), now=NOW, llm=llm, research=_research_ok)
    rows = db.conn.execute("SELECT market_slug, side, market_price FROM legs ORDER BY id").fetchall()
    assert rows[0]["side"] == "SIDE_SELL" and abs(rows[0]["market_price"] - 0.22) < 1e-9   # 1 - 0.78 bid


def test_out_player_props_removed(cfg, db):
    captured = {}

    def llm(key, model, user):
        captured["user"] = user
        return '{"parlays": []}'
    inj = [{"player": "Stephen Curry", "team": "Golden State Warriors", "status": "Out", "comment": "ankle"}]
    s = run_slate(cfg, db, _pm(), FakeTG(), now=NOW, llm=llm,
                  research=lambda *a, **k: _research_ok(injuries=inj))
    assert "PROP Stephen Curry" not in captured["user"]
    assert "Stephen Curry (Golden State Warriors): Out" in captured["user"]   # still in the report
    assert "Jayson Tatum" in captured["user"]
    assert any("Out/Doubtful" in n for n in s["notes"])


def test_no_injury_report_drops_props_keeps_moneylines(cfg, db):
    captured = {}

    def llm(key, model, user):
        captured["user"] = user
        return '{"parlays": []}'
    run_slate(cfg, db, _pm(), FakeTG(), now=NOW, llm=llm,
              research=lambda *a, **k: _research_ok(injuries_ok=False))
    assert "PROP" not in captured["user"] and "MONEYLINE" in captured["user"]


def test_detail_failure_falls_back_to_list_moneyline(cfg, db):
    pm = _pm()
    pm.details = {}
    captured = {}

    def llm(key, model, user):
        captured["user"] = user
        return '{"parlays": []}'
    s = run_slate(cfg, db, pm, FakeTG(), now=NOW, llm=llm, research=_research_ok)
    assert s["games"] == 2 and "Warriors to win" in captured["user"] and "PROP" not in captured["user"]


def test_slate_failed_research_means_no_trade(cfg, db):
    called = []

    def llm(*a):
        called.append(1)
        return "{}"
    tg = FakeTG()
    s = run_slate(cfg, db, _pm(), tg, now=NOW, llm=llm,
                  research=lambda *a, **k: GameResearch(ok=False, errors=["blocked"]))
    assert s["sent"] == 0 and not called
    assert "No trade today" in tg.sent[-1][0]


def test_slate_respects_kill_switch(cfg, db):
    cfg.kill_file.write_text("x")
    s = run_slate(cfg, db, _pm(), FakeTG(), now=NOW, llm=lambda *a: "{}", research=_research_ok)
    assert s["games"] == 0 and "kill" in s["notes"][0]


def test_live_mode_label(cfg, db):
    c = replace(cfg, live_trading=True)

    def llm(*a):
        return json.dumps({"parlays": [{"legs": [{"id": "g0m0", "p": 0.85}, {"id": "g0m2", "p": 0.75}],
                                        "p_joint": 0.66}]})
    tg = FakeTG()
    run_slate(c, db, _pm(), tg, now=NOW, llm=llm, research=_research_ok)
    assert "LIVE" in [t for t in tg.sent if t[1]][0][0]


def add_balanced_spreads(pm):
    for slug, detail in pm.details.items():
        team = 'Golden State Warriors' if 'gs-uta' in slug else 'Boston Celtics'
        detail['markets'].append({'sportsMarketType':'basketball_team_full_game_spread', 'active':True,
                                  'marketSides':[{'description':'-4.5','team':{'name':team},'quote':{'value':'0.5'}},
                                                 {'description':'+4.5','team':{'name':'Other'},'quote':{'value':'0.5'}}]})
