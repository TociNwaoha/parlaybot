from dataclasses import replace
from types import SimpleNamespace
import pytest
from parlaybot.markets import Candidate,candidates_from_market
from parlaybot.strategy_d import under_filter,validate_d,rank_fillers


def under(**kwargs):
    values={"slug":"x","title":"Player 10+ assists","outcome":"No","yes_ask":.95,"yes_bid":.08,
            "side":"SIDE_SELL","kind":"prop","player":"Player","stat":"AST","line":10,
            "combo_enabled":True,"line_inclusive":True}
    values.update(kwargs);return Candidate(**values)

def logs(value=2,minutes=30):
    return [{"PTS":value,"REB":value,"AST":value,"MIN":minutes} for _ in range(15)]

def check(candidate=None,games=None,position="C",injury_status="",injury_report_ok=True,starter_out=False,spread=5,team="A"):
    return under_filter(candidate or under(),logs() if games is None else games,position,injury_status,injury_report_ok,starter_out,spread,team=team)


def test_parse_milestone_no_and_price():
    market={"slug":"m","title":"Player 10+ points","line":10,"sportsMarketType":"basketball_player_points","comboEnabled":True,
            "bestAskQuote":{"value":"0.95"},"bestBidQuote":{"value":"0.08"},
            "marketSides":[{"long":True,"description":"Yes"},{"long":False,"description":"No"}]}
    default=candidates_from_market(market)
    assert len(default)==1 and default[0].side=="SIDE_BUY"
    result=candidates_from_market(market,include_unders=True)
    short=next(c for c in result if c.side=="SIDE_SELL")
    assert short.cost==pytest.approx(.92) and short.line_inclusive

@pytest.mark.parametrize("name,patch",[
 ("short_side",{"candidate":under(side="SIDE_BUY")}),
 ("price",{"candidate":under(yes_bid=.20)}),
 ("stat",{"candidate":under(stat="3PM")}),
 ("logs",{"games":logs()[:14]}),
 ("under_l10",{"games":[{"PTS":2,"REB":2,"AST":10,"MIN":30}]+logs()[1:]}),
 ("under_l15",{"games":logs()[:10]+[{"PTS":2,"REB":2,"AST":10,"MIN":30}]*2+logs()[12:]}),
 ("line_at_least_l10_max",{"games":[{"PTS":2,"REB":2,"AST":11,"MIN":30}]+logs()[1:]}),
 ("role",{"position":"G"}),
 ("injury",{"injury_status":"Questionable"}),
 ("injury",{"injury_report_ok":False}),
 ("starter_status",{"starter_out":True}),
 ("starter_status",{"starter_out":None}),
 ("team_known",{"team":None}),
 ("combo_eligible",{"candidate":under(combo_enabled=False)}),
])
def test_under_rejections(name,patch):
    assert not check(**patch)["checks"][name]


@pytest.mark.parametrize("position,stat,minutes,expected",[
 ("C","AST",30,True),("C","PTS",30,True),("C","REB",30,False),
 ("G","REB",30,True),("SF","REB",30,True),("G","AST",30,False),
 ("G","AST",21,True),("G","PTS",21,True),("", "PTS",21,False)])
def test_role_mapping(position,stat,minutes,expected):
    report=check(candidate=under(stat=stat),games=logs(minutes=minutes),position=position)
    assert report["checks"]["role"] is expected


def test_bench_spread_rule_and_measurements():
    assert check(games=logs(minutes=21),spread=9)["passed"]
    assert not check(games=logs(minutes=21),spread=10)["checks"]["spread"]
    assert not check(games=logs(minutes=21),spread=None)["checks"]["spread"]
    report=check()
    assert report["passed"] and report["measurements"]["under_l10"]==10 and report["measurements"]["under_l15"]==15


def legs():
    return [{"id":str(i),"market_price":.90,"side":"SIDE_SELL","team":"A" if i<2 else "B",
             "player":str(i),"stat":"AST","kind":"prop","filter":{"passed":True,"checks":{"short_side":True}}} for i in range(4)]


def test_d_leg_limits_payout_team_and_duplicates():
    l=legs()
    assert not validate_d(l,filler_legs=[x["id"] for x in l])
    assert "D requires 3–10 legs" in validate_d(l[:2],filler_legs=["0","1"])
    altered=[{**x,"team":"A"} for x in l]
    assert "D at most three fillers per team" in validate_d(altered,filler_legs=[x["id"] for x in altered])
    dup=[*l[:3],{**l[3],"player":l[0]["player"]}]
    assert "D duplicate or unknown player/stat" in validate_d(dup,filler_legs=[x["id"] for x in dup])
    poor=[{**x,"market_price":.97} for x in l]
    assert "D payout 1.5x–3x" in validate_d(poor,filler_legs=[x["id"] for x in poor])


def test_anchor_reduction_and_payout():
    l=legs();a={"id":"a","market_price":.8,"side":"SIDE_BUY","team":"C","player":"A","stat":"PTS","kind":"prop","filter":{"color":"GREEN","passed":True}}
    alllegs=l+[a];ids=[x["id"] for x in l]
    assert not validate_d(alllegs,anchor_legs=["a"],filler_legs=ids,p_with=.80,p_fillers=.90)
    assert "D anchor probability reduction" in validate_d(alllegs,anchor_legs=["a"],filler_legs=ids,p_with=.79,p_fillers=.90)
    assert "D anchor probability reduction" in validate_d(alllegs,anchor_legs=["a"],filler_legs=ids)


def test_filler_ranking_is_limited_and_sorted():
    items=[{"passed":True,"measurements":{"under_l15":15,"line":10+i,"l10_max":9,"price":.90}} for i in range(30)]
    ranked=rank_fillers(items)
    assert len(ranked)==25 and ranked[0]["measurements"]["line"]==39


def test_role_player_under_board_escapes_and_shows_checks(db):
    from parlaybot.dashboard import render_leg_board
    run=db.new_run("2026-11-24","paper")
    candidate=under()
    report=check()
    report["candidate"]={"player":"<Player>"}
    db.save_leg_filter(run,"D",candidate,report)
    page=render_leg_board(db.conn,"2026-11-24")
    assert "Role-player unders" in page and "&lt;Player&gt;" in page
    assert "15/15" in page and "10/10" in page


def test_strategy_results_settled_roi_and_brier_are_informational(db,cfg):
    from .test_core import _insert
    from parlaybot.performance import gather_performance,render_performance
    pid=_insert(db,cfg,status="SETTLED",mode="paper")
    db.update(pid,strategy="D",outcome="WON",cost_usd=10,pnl_usd=2,model_p_joint=.8)
    data=gather_performance(db.conn,"paper")
    row=next(x for x in data["strategy_results"] if x["strategy"]=="D")
    assert row["settled"]==1 and row["roi"]==pytest.approx(.2) and row["brier"]==pytest.approx(.04)
    assert "Strategy results (information only)" in render_performance(data)


def test_fresh_polymarket_reschedule_overrides_old_tip():
    from .test_manual_event_status import data, PM, Offline
    from parlaybot.manual_betting import ManualBets
    p,legs,event=data();p["tip_time"]="2000-01-01T00:00:00+00:00"
    ManualBets(SimpleNamespace(),PM(event),checker=Offline())._not_started(p,legs)



def test_espn_gamelog_requests_are_cached(monkeypatch):
    from parlaybot.research_espn import EspnResearch
    source=EspnResearch()
    calls=[]
    monkeypatch.setattr(source,"_get",lambda url:(calls.append(url) or {"labels":["PTS"],"seasonTypes":[]}))
    assert source.gamelog("7")==[] and source.gamelog("7")==[]
    assert len(calls)==1



def test_daily_d_cap_combines_variants(db,cfg):
    from .test_core import _insert
    from parlaybot.strategy_d import daily_capacity
    first=_insert(db,cfg,status="PENDING");db.update(first,strategy="D",variant="single")
    second=_insert(db,cfg,status="PENDING");db.update(second,strategy="D",variant="council")
    assert daily_capacity(db.conn,"2000-01-01")==0


def test_filler_star_and_anchor_limits():
    rows=legs()
    star={"id":"star","market_price":.91,"side":"SIDE_BUY","kind":"prop","team":"C","player":"Star","stat":"PTS",
          "is_star":True,"filter":{"passed":True,"color":"PURPLE"}}
    combined=rows+[star]
    assert not validate_d(combined,filler_legs=[x["id"] for x in combined])
    bad={**star,"market_price":.95}
    assert "D invalid filler" in validate_d(rows+[bad],filler_legs=[x["id"] for x in rows]+["star"])
    anchors=[{"id":f"a{i}","market_price":.9,"side":"SIDE_BUY","kind":"prop","team":f"T{i}","player":f"Anchor{i}","stat":"PTS",
              "filter":{"passed":True,"color":"GREEN"}} for i in range(3)]
    assert "D at most two anchors" in validate_d(rows+anchors,anchor_legs=[a["id"] for a in anchors],filler_legs=[x["id"] for x in rows],p_with=.8,p_fillers=.85)
    nonprop={**anchors[0],"kind":"moneyline"}
    assert "D invalid anchor" in validate_d(rows+[nonprop],anchor_legs=["a0"],filler_legs=[x["id"] for x in rows],p_with=.8,p_fillers=.85)
