from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from parlaybot.strategy_phase1 import evaluate_leg, strategies, validate_parlay

NOW = datetime(2026, 11, 18, 20, tzinfo=timezone.utc)
TIP = NOW + timedelta(hours=3)
A, C, B = strategies(True)


def cand(stat="PTS", line=19.5, cost=.8, kind="prop", outcome="Over 19.5", side="SIDE_BUY"):
    return SimpleNamespace(stat=stat, line=line, cost=cost, kind=kind, outcome=outcome, side=side,combo_enabled=True)


def logs(value=25, minutes=32, attempts=7):
    return [{"PTS":value,"REB":10,"AST":7,"3PM":3,"3PA":attempts,"MIN":minutes,"margin":5} for _ in range(15)]


def evaluate(candidate=None, games=None, position="F", injury="", strategy=A, tip=TIP, injury_ok=True):
    return evaluate_leg(candidate or cand(), games if games is not None else logs(), position,
                        injury, tip, NOW, strategy, injury_ok)


def leg(slug, *, kind="prop", event="game1", team="team1", player="star", stat="PTS", price=.7, **extra):
    return {"market_slug":slug,"kind":kind,"event_slug":event,"team":team,"player":player,
            "stat":stat,"market_price":price,"combo_enabled":True,"filter":{"passed":True,"measurements":{"cushion":.4,"median_minutes_l5":32,"top_two":["PTS","REB"]}},
            "why":"specific matchup reason", **extra}


def test_default_strategy_order_and_modes():
    assert [(s.code,s.mode,s.max_picks) for s in strategies(True)] == [("A","live",5),("C","paper",3),("B","paper",1)]
    assert all(s.mode == "paper" for s in strategies(False))
    assert B.min_edge == 1.5*A.min_edge and (A.min_legs,A.max_legs)==(2,5)
    assert (B.min_legs,B.max_legs)==(1,3) and (C.min_legs,C.max_legs)==(2,6)


@pytest.mark.parametrize("price,passed",[(.54,False),(.55,True),(.93,True),(.931,False)])
def test_leg_price_and_injury_and_tip(price,passed):
    assert evaluate(cand(cost=price))["checks"]["price"] == passed
    assert not evaluate(injury="Doubtful")["checks"]["injury"]
    assert not evaluate(injury="Out")["checks"]["injury"]
    assert not evaluate(injury_ok=False)["checks"]["injury"]
    assert evaluate(injury="Questionable")["measurements"]["caution"]
    assert not evaluate(tip=NOW+timedelta(minutes=9))["checks"]["tip"]
    assert evaluate(tip=NOW+timedelta(minutes=10))["checks"]["tip"]
    c=cand(); c.combo_enabled=None
    assert not evaluate(c)["checks"]["combo_eligible"]


def test_exact_line_hit_rate_and_samples():
    g=logs(); g[0]["PTS"]=19.5; g[1]["PTS"]=19.5
    assert evaluate(games=g)["checks"]["hits_l10"]
    g[2]["PTS"]=19.5
    assert not evaluate(games=g)["checks"]["hits_l10"]
    g=logs(); g[10]["PTS"]=0; g[11]["PTS"]=0; g[12]["PTS"]=0; g[13]["PTS"]=0
    assert evaluate(games=g)["checks"]["hits_l15"]
    g[14]["PTS"]=0
    assert not evaluate(games=g)["checks"]["hits_l15"]
    assert evaluate(games=logs()[:14])["checks"]["hits_l15"]
    assert not evaluate(games=logs()[:9])["checks"]["hits_l15"]


def test_cushion_and_minutes_with_blowout_exception():
    assert evaluate(cand(line=21.25))["checks"]["cushion"]
    assert not evaluate(cand(line=21.3))["checks"]["cushion"]
    g=logs(minutes=23)
    assert not evaluate(games=g)["checks"]["minutes_median"]
    g=logs(); g[0]["MIN"]=14; g[0]["margin"]=19
    assert not evaluate(games=g)["checks"]["minutes_floor"]
    g[0]["margin"]=20
    assert evaluate(games=g)["checks"]["minutes_floor"]
    g[0]["margin"]=None
    assert not evaluate(games=g)["checks"]["minutes_floor"]


@pytest.mark.parametrize("stat,line,position,game_value,passed",[
    ("REB",5.5,"C",6,True),("REB",5.5,"F",6,False),("REB",5.5,"F",7,True),
    ("REB",5.5,"G",10,False),("AST",3.5,"G",5,True),("AST",3.5,"G",4,True),
    ("PTS",10.5,"G",15,True),("PTS",10.5,"G",14,False),("PRA",25.5,"G",0,True)])
def test_stat_role_rules(stat,line,position,game_value,passed):
    g=logs()
    if stat!="PRA":
        for row in g: row[stat]=game_value
    assert evaluate(cand(stat=stat,line=line),games=g,position=position)["checks"]["role"] == passed


def test_three_point_attempts_and_lines():
    assert not evaluate(cand(stat="3PM",line=1.5),games=logs(attempts=6))["checks"]["role"]
    assert not evaluate(cand(stat="3PM",line=1.5),games=logs(attempts=5))["checks"]["role"]
    assert not evaluate(cand(stat="3PM",line=2.5),games=logs(attempts=7))["checks"]["role"]


def test_moneyline_range_and_reason():
    assert evaluate(cand(kind="moneyline",cost=.9))["checks"]["moneyline_price"]
    assert not evaluate(cand(kind="moneyline",cost=.91))["checks"]["moneyline_price"]
    ml=leg("ml",kind="moneyline",price=.8,player=None,why="They are better")
    assert "moneyline reason" in validate_parlay(A,[ml,leg("prop")])


def test_strategy_a_structure_and_blowout_cushion():
    ml=leg("ml",kind="moneyline",price=.8,player=None)
    prop=leg("prop",price=.7,is_star=True)
    role=leg("role",price=.8,stat="REB",is_star=False)
    assert not validate_parlay(A,[ml,prop,role])
    assert "same market" in validate_parlay(A,[ml,{**prop,"market_slug":"ml"}])
    assert "A same game" in validate_parlay(A,[ml,{**prop,"event_slug":"game2"}])
    assert "A same team" not in validate_parlay(A,[ml,{**prop,"team":"other"}])
    assert "A blowout cushion" in validate_parlay(A,[ml,{**prop,"filter":{"passed":True,"measurements":{"cushion":.2}}}],expected_blowout=True)
    assert "combined price" in validate_parlay(A,[{**ml,"market_price":.95},{**prop,"market_price":.95}])


def test_strategy_b_rules():
    one=leg("one",kind="moneyline",price=.6,player=None)
    assert not validate_parlay(B,[one],unanimous=True)
    assert "B unanimity unavailable" in validate_parlay(B,[one])
    assert "combined price" in validate_parlay(B,[{**one,"market_price":.7}],unanimous=True)
    two=leg("two",kind="moneyline",price=.7,player=None)
    assert "B different games" in validate_parlay(B,[one,two],unanimous=True)
    assert not validate_parlay(B,[one,{**two,"event_slug":"game2"}],unanimous=True)


def test_strategy_c_limits_and_injury_reasons():
    legs=[leg("1",player="one"),leg("2",player="two"),leg("3",player="three")]
    assert not validate_parlay(C,legs,risks="weakest: one")
    assert "C weakest leg not named" in validate_parlay(C,legs)
    assert "C weakest leg not named" in validate_parlay(C,legs,risks="one is healthy")
    assert "C max per game" in validate_parlay(C,legs+[leg("4",player="four")],risks="weakest one")
    assert "C max per player" not in validate_parlay(C,[leg("1"),leg("2"),leg("3")],risks="weakest one")
    assert "C props only" in validate_parlay(C,[leg("1"),leg("2",kind="moneyline")],risks="weakest one")
    l=leg("caution",filter={"passed":True,"measurements":{"caution":True}},why="")
    assert "questionable risk not named" in validate_parlay(C,[l,leg("2",player="other")],risks="weakest one")
    l["why"]="Questionable ankle injury may limit minutes"
    assert "questionable risk not named" not in validate_parlay(C,[l,leg("2",player="other")],risks="weakest one")


def test_backups_use_sqlite_snapshot_and_rotate(tmp_path):
    import sqlite3
    from datetime import date
    from parlaybot.backups import backup_database
    path=tmp_path/"data"/"parlaybot.db"; path.parent.mkdir()
    con=sqlite3.connect(path); con.execute("create table values_table (x integer)"); con.execute("insert into values_table values(7)"); con.commit()
    backup=backup_database(path,date(2026,11,18))
    assert sqlite3.connect(backup).execute("select x from values_table").fetchone()[0] == 7
    old=backup.parent/"parlaybot-2026-10-19.sqlite3"; old.write_text("old")
    keep=backup.parent/"parlaybot-2026-10-20.sqlite3"; keep.write_text("keep")
    other=backup.parent/"unrelated-2026-01-01.sqlite3"; other.write_text("keep")
    backup_database(path,date(2026,11,18))
    assert not old.exists() and keep.exists() and other.exists()
    con.close()


def test_espn_game_evidence_regular_season_and_minutes():
    from .test_markets_espn import _espn, GAMELOG
    from copy import deepcopy
    response=deepcopy(GAMELOG)
    response["seasonTypes"][0]["displayName"]="2026-27 Regular Season"
    response["events"]["1"]["score"]="130-108"
    response["seasonTypes"][0]["categories"][0]["events"][1]["stats"][0]="35:30"
    report=_espn({"/athletes/3975/gamelog":response}).research("Golden State Warriors vs Utah Jazz",players=["Stephen Curry"])
    player=report.players[0]
    assert player.position == "PG" and player.team == "Golden State Warriors"
    assert player.game_logs[0]["MIN"] == 35.5 and player.game_logs[0]["3PA"] == 12
    assert player.game_logs[0]["margin"] == 22 and player.game_logs[0]["regular_season_verified"]


def test_duplicate_includes_rejected_parlays(cfg, db):
    from .test_core import _insert
    from parlaybot.db import leg_key
    _insert(db,cfg,status="PRICER_REJECTED")
    key=leg_key([{"market_slug":"gsw-win","side":"SIDE_BUY"},{"market_slug":"curry-20","side":"SIDE_BUY"}])
    assert db.duplicate_proposed(key,"2000-01-01")


def test_single_picker_flow_strategy_modes_filters_and_stamps(cfg, db):
    import json
    from parlaybot.phase1_slate import run_phase1
    from parlaybot.research import GameResearch,PlayerReport
    from .test_slate import _pm, _prop, add_balanced_spreads
    from .conftest import NOW as FIXTURE_NOW
    pm=_pm()
    add_balanced_spreads(pm)
    pm.details['aec-nba-gs-uta']['markets'].append(_prop('curry-ast','Stephen Curry',4.5,.75,.73,'assists'))
    (cfg.base_dir / "agents").mkdir()
    (cfg.base_dir / "agents" / "PLAYBOOK.md").write_text("Playbook first")
    def researcher(label, texts, players=None, n_games=15):
        if "Warriors" in label:
            teams=["Golden State Warriors","Utah Jazz"]; name="Stephen Curry"; team=teams[0]
        else:
            teams=["Boston Celtics","Washington Wizards"]; name="Jayson Tatum"; team=teams[0]
        player=PlayerReport(name=name,player_id=1,games=15,last_n={},vs_opponent=[],minutes_trend=[32]*5,
                            position="G",team=team,game_logs=logs())
        return GameResearch(ok=True,teams=teams,players=[player],injuries_ok=True)
    picker_attempts=[]
    def picker(key, model, prompt):
        assert prompt.startswith("# TOASTY'S PLAYBOOK\nPlaybook first")
        assert "absorb their role" in prompt
        if "Strategy A:" in prompt:
            picker_attempts.append(prompt)
            if len(picker_attempts) == 1:
                return json.dumps({"parlays":[{"legs":[{"id":"g0m0"},{"id":"g0m1"}]}]})
            assert "parlay 0: weakest_leg must contain a selected id and nonempty why" in prompt
            return json.dumps({"parlays":[{"legs":[{"id":"g0m0","p":.9,"why":"injury matchup"},
                                                    {"id":"g0m1","p":.9,"why":"recent form"},
                                                    {"id":"g0m2","p":.9,"why":"rebounding role"}],
                                           "weakest_leg":{"id":"g0m2","why":"rebounds can vary"},"moneyline_reason":"injury matchup","contender_clash":False,
                                           "p_joint":.8,"rationale":"strong form","risks":"late scratch",
                                           "expected_blowout":False,"expected_win_margin":8}]})
        return json.dumps({"parlays":[]})
    live=replace(cfg,live_trading=True,stake_usd=2,max_daily_stake_usd=16)
    result=run_phase1(live,db,pm,None,now=FIXTURE_NOW,llm=picker,research=researcher)
    assert [(s,result['strategies'][s]['mode']) for s in ("A","C","B")] == [("A","live"),("C","paper"),("B","paper")]
    assert result["strategies"]["A"]["picks"],result
    assert len(picker_attempts)==2
    row=db.conn.execute("select * from parlays where strategy='A' and status='PENDING'").fetchone()
    assert row and row["spec_version"]==14 and row["model"]==cfg.picker_model and row["needs_to_hit"] is not None
    import hashlib
    saved_hash=db.conn.execute("select playbook_hash from runs where id=?",(row["run_id"],)).fetchone()[0]
    assert saved_hash == hashlib.sha256(b"Playbook first").hexdigest()
    assert json.loads(row["settings_snapshot"])["stake_usd"]==2
    assert all(l["filter_snapshot"] for l in db.legs(row["id"]))
    from parlaybot.pricer import fee
    assert row["qty"]*(row["limit_price"]+fee(cfg.combo_fee_rate,row["limit_price"])) <= 2
    assert result["strategies"]["B"]["rejected"] and not pm.calls
    from parlaybot.telegram import card
    shown=card(row,db.legs(row["id"]),mode="live")
    assert "Needs to hit" in shown and "Recent hits" in shown


def test_caution_appears_in_yellow_on_card(cfg, db):
    from .test_core import _insert
    from parlaybot.telegram import card
    pid=_insert(db,cfg)
    db.conn.execute("update legs set injury_status='Questionable' where parlay_id=?",(pid,))
    assert "🟨 Injury risk: Questionable" in card(db.get(pid),db.legs(pid),mode="paper")


def test_cannot_disguise_questionable_player_with_other_injury():
    l=leg("1",player="Curry",filter={"passed":True,"measurements":{"caution":True}},why="good form")
    assert "questionable risk not named" in validate_parlay(C,[l,leg("2",player="Other")],risks="Other injury is weakest")


def test_multi_game_and_normalized_player_limits():
    from parlaybot.strategy_phase1 import validate_parlay
    values=[leg("1",player="Nikola Jokić",event="e1"),leg("2",player="Nikola Jokic",event="e2"),
            leg("3",player="NIKOLA JOKIC",event="e3")]
    assert "C max per player" not in validate_parlay(C,values,risks="weakest Nikola")
    values=[{**leg(str(i),player=str(i),event=f"market-event-{i}"),"game_key":"game-123"} for i in range(4)]
    assert "C max per game" in validate_parlay(C,values,risks="weakest 0")


def test_live_limits_do_not_count_paper(cfg, db):
    from .test_core import _insert
    from parlaybot.risk import check
    _insert(db,cfg,status="FILLED",mode="paper")
    c=replace(cfg,max_open_parlays=1)
    assert check(c,db,cost_usd=1,tip_time=TIP,now_utc=NOW,mode="live").ok
    assert not check(c,db,cost_usd=1,tip_time=TIP,now_utc=NOW,mode="paper").ok


def test_live_phase1_reserves_full_stake_for_daily_cap(cfg, db):
    from .test_core import _insert
    from datetime import datetime,timezone
    pid=_insert(db,cfg,status="FILLED",mode="live")
    db.update(pid,strategy="A",stake_usd=2,cost_usd=1.25,approved_at=datetime.now(timezone.utc).isoformat())
    assert db.stake_since("2000-01-01",mode="live")==2


def test_pre_version_live_card_is_blocked_after_guard_activation(cfg, db):
    from .test_core import _insert
    from .conftest import FakePM
    from parlaybot.executor import Executor
    from datetime import datetime,timedelta,timezone
    tip=datetime.now(timezone.utc)+timedelta(hours=2)
    pid=_insert(db,cfg,status="PENDING",mode="live",tip=tip,expires=tip)
    db.conn.execute("insert into app_meta(key,value) values ('phase1_guard','1')")
    pm=FakePM()
    outcome=Executor(replace(cfg,live_trading=True),db,pm).approve(pid,42)
    assert outcome.status=="FAILED" and not pm.calls
    assert db.get(pid)["status_reason"]=="not a current strategy A live pick"


def test_strategy_specific_threshold_override(monkeypatch):
    monkeypatch.setenv("STRATEGY_C_MIN_HITS_L10","9")
    a,c,b=strategies(True)
    assert a.min_hits_l10==8 and c.min_hits_l10==9 and b.min_hits_l10==8


def test_straight_moneyline_can_be_noncombo_eligible():
    from parlaybot.markets import candidates_from_market
    market={"slug":"m","title":"Team win","sportsMarketType":"moneyline", "comboEnabled":False,
            "marketSides":[{"long":True,"description":"Team"}],"bestAskQuote":{"value":"0.60"}}
    assert not candidates_from_market(market)
    candidate=candidates_from_market(market,allow_noncombo=True)[0]
    assert evaluate_leg(candidate,[],None,"",TIP,NOW,B,True)["passed"]
    one=leg("one",kind="moneyline",price=.6,player=None,combo_enabled=False)
    assert not validate_parlay(B,[one],unanimous=True)
    other=leg("two",kind="moneyline",price=.7,player=None,event="other")
    assert "combo eligibility" in validate_parlay(B,[one,other],unanimous=True)


def test_yes_milestone_uses_metadata_and_inclusive_threshold():
    from parlaybot.markets import candidates_from_market
    market={"slug":"astatc-example","title":"Example Player 20+ points", "line":20,
            "question":"Will Example Player record at least 20 points?", "comboEnabled":True,
            "metadata":{"playerName":"Example Player"}, "sportsMarketType":"basketball_player_points",
            "marketSides":[{"long":True,"description":"Yes","tradable":True}],
            "bestAskQuote":{"value":"0.80"}}
    c=candidates_from_market(market)[0]
    assert c.player=="Example Player" and c.affirmative_over and c.line_inclusive
    g=logs(value=20); result=evaluate_leg(c,g,"G","",TIP,NOW,A,True)
    assert result["checks"]["over_side"] and result["measurements"]["hits_l10"]==10
    market["question"]="Will Example Player not record at least 20 points?"
    neg=candidates_from_market(market)[0]
    assert not evaluate_leg(neg,g,"G","",TIP,NOW,A,True)["checks"]["over_side"]


def test_over_market_does_not_treat_equal_line_as_hit():
    c=cand(line=20)
    result=evaluate(c,games=logs(value=20))
    assert result["measurements"]["hits_l10"]==0


def test_strategy_dashboard_and_performance_filter(cfg, db):
    from parlaybot.dashboard import gather, render, make_handler
    from parlaybot.performance import gather_performance
    from .test_core import _insert
    from .test_dashboard import _get
    from http.server import ThreadingHTTPServer
    import threading
    a=_insert(db,cfg,status="SETTLED",mode="paper")
    c=_insert(db,cfg,status="SETTLED",mode="paper")
    db.update(a,strategy="A",spec_version=1,pnl_usd=1,cost_usd=1)
    db.update(c,strategy="C",spec_version=1,pnl_usd=3,cost_usd=1)
    assert gather_performance(db.conn,"paper","C",1)["pnl"] == 3
    assert "Strategy A" in render(gather(cfg,db.conn)) and "Strategy C" in render(gather(cfg,db.conn))
    server=ThreadingHTTPServer(("127.0.0.1",0),make_handler(cfg,"user","test-password"))
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        body=_get(f"http://127.0.0.1:{server.server_port}/strategies","user","test-password").read().decode()
        assert "Strategy A" in body and "Strategy B" in body and "Strategy C" in body
    finally:
        server.shutdown()


def test_conservative_fee_curve_and_cash_rfq_payload():
    from parlaybot.pricer import phase1_fee
    from parlaybot.pm_client import PolymarketUS
    assert phase1_fee(.05,.50) == .03
    assert phase1_fee(.05,.50,single=True) == .03
    p=PolymarketUS()
    captured={}
    p._request=lambda method,path,**kwargs: captured.update(method=method,path=path,**kwargs) or {}
    p.create_cash_rfq("sample",2)
    assert captured['body']=={"symbol":"sample","cashOrderQty":"2.00","restRemainder":False}
    with pytest.raises(ValueError): p.create_cash_rfq("sample",2.01)


def test_live_strategy_a_uses_cash_budget_and_rejects_oversized_quotes(cfg, db):
    from .test_core import _insert
    from .conftest import FakePM, FakeClock
    from parlaybot.executor import Executor
    from datetime import datetime,timedelta,timezone
    class CashPM(FakePM):
        def __init__(self,quoted_qty):
            super().__init__(order={"order":{"cumQty":"3","avgPx":{"value":"0.48"}}})
            self.quoted_qty=quoted_qty
        def create_cash_rfq(self,symbol,cash):
            self.calls.append(("cash_rfq",cash)); return {"id":"cash-rfq"}
        def quotes(self,rfq_id,**kwargs):
            return {"quotes":[{"id":"q1","status":"QUOTE_STATUS_EXECUTED" if self.accepted else "QUOTE_STATUS_ACTIVE",
                              "buyPrice":"0.48","buyQtyDecimal":str(self.quoted_qty),"rfqCreatorOrderId":"o-1"}]}
    tip=datetime.now(timezone.utc)+timedelta(hours=2)
    c=replace(cfg,live_trading=True,stake_usd=2,max_daily_stake_usd=16)
    def pending():
        pid=_insert(db,c,status="PENDING",mode="live",tip=tip,expires=tip,qty=3,limit=.5)
        db.update(pid,strategy="A",spec_version=14,stake_usd=2)
        return pid
    pm=CashPM(3); clock=FakeClock()
    result=Executor(c,db,pm,sleep=clock.sleep,clock=clock).approve(pending(),42)
    assert result.status=="FILLED" and ("cash_rfq",2) in pm.calls
    assert all(call[0] != "create_rfq" for call in pm.calls)
    pm=CashPM(10); clock=FakeClock()
    result=Executor(c,db,pm,sleep=clock.sleep,clock=clock).approve(pending(),42)
    assert result.status=="NO_FILL" and not any(call[0]=="accept" for call in pm.calls)


def test_sections_one_and_three_boundaries():
    assert not evaluate(cand(kind="moneyline",cost=.91))["passed"]
    prop=leg("p",price=.7)
    ml=leg("m",kind="moneyline",price=.8,player=None)
    assert "A prop type" in validate_parlay(A,[ml,{**prop,"stat":"3PM"}])
    assert "A at most one moneyline and at least one prop" in validate_parlay(A,[ml,{**ml,"market_slug":"m2"}])
    assert "leg count" in validate_parlay(C,[prop])
    assert "leg count" in validate_parlay(C,[leg(str(i),player=str(i),event=str(i)) for i in range(7)],risks="weakest 0")
    assert "combined price" in validate_parlay(C,[leg("1",price=.7),leg("2",player="other",price=.7),
                                                  leg("3",player="third",price=.7),leg("4",player="fourth",price=.7,event="other")],risks="weakest star")
