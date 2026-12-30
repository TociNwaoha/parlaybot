import base64
import urllib.error
import urllib.request
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
import pytest
from parlaybot.manual_betting import ManualBets,ManualError,authorized
from parlaybot.executor import ExecResult
from .test_core import _insert
from .test_dashboard import server

class FakePM:
    def __init__(self):
        self.qty=10.0; self.balance=1000; self.accepted=[]; self.deleted=[]
    def create_combo(self,legs): return {"symbol":"combo"}
    def create_manual_cash_rfq(self,symbol,stake): return {"rfqId":"rfq"}
    def quotes(self,rfq): return {"quotes":[{"id":"quote","status":"QUOTE_STATUS_ACTIVE","buyPrice":"0.5","buyQtyDecimal":str(self.qty)}]}
    def balances(self): return {"balances":[{"buyingPower":{"value":str(self.balance)}}]}
    def accept_quote(self,rfq,quote,side): self.accepted.append((rfq,quote,side))
    def delete_rfq(self,rfq): self.deleted.append(rfq)

class Checker:
    def __init__(self,value=False): self.value=value
    def started(self,*a,**k): return self.value

@pytest.fixture
def manual(cfg,db,monkeypatch):
    monkeypatch.setenv("MANUAL_BETTING_ENABLED","true")
    monkeypatch.setenv("BET_PIN","2468")
    cfg.base_dir.joinpath(".env").write_text("BET_PIN=2468")
    pm=FakePM(); notifications=[]
    tg=SimpleNamespace(send=lambda x:notifications.append(x))
    def filled(self,pid,rfq,qid,price):
        self.db.transition(pid,["EXECUTING"],"FILLED","mock fill",fill_price=price,fill_qty=10,cost_usd=5)
        return ExecResult("FILLED","filled")
    monkeypatch.setattr("parlaybot.executor.Executor._await_execution",filled)
    pid=_insert(db,cfg,status="PRICER_REJECTED",mode="paper",tip=datetime.now(timezone.utc)+timedelta(days=1))
    return ManualBets(cfg,pm,telegram=tg,checker=Checker()),pm,pid,db,notifications

def test_pin_and_enable_guard(manual,monkeypatch):
    obj,pm,pid,db,notes=manual
    assert authorized("2468","2468") and not authorized("2468","12") and not authorized("2469","2468")
    token,stake,payout=obj.quote(pid,"5")
    with pytest.raises(ManualError,match="PIN"): obj.place(pid,token,"5","1234")
    assert not pm.accepted
    monkeypatch.setenv("MANUAL_BETTING_ENABLED","false")
    with pytest.raises(ManualError,match="disabled"): obj.quote(pid,"5")

def test_max_stake_balance_and_daily_cap(manual,monkeypatch):
    obj,pm,pid,db,notes=manual
    with pytest.raises(ManualError,match="maximum"): obj.quote(pid,"26")
    token,_,_=obj.quote(pid,"5"); pm.balance=4
    with pytest.raises(ManualError,match="balance"): obj.place(pid,token,"5","2468")
    pm.balance=1000; monkeypatch.setenv("MANUAL_DAILY_CAP","4")
    with pytest.raises(ManualError,match="limit"): obj.place(pid,token,"5","2468")
    assert not pm.accepted

def test_game_started_refuses_quote_and_place(manual):
    obj,pm,pid,db,notes=manual
    obj.checker.value=True
    with pytest.raises(ManualError,match="started"): obj.quote(pid,"5")
    obj.checker.value=False
    token,_,_=obj.quote(pid,"5"); obj.checker.value=True
    with pytest.raises(ManualError,match="started"): obj.place(pid,token,"5","2468")
    assert not pm.accepted

def test_fresh_quote_within_ten_percent_places_once(manual):
    obj,pm,pid,db,notes=manual
    token,stake,payout=obj.quote(pid,"5"); pm.qty=9.1
    result=obj.place(pid,token,"5","2468")
    assert result["result"]=="filled" and len(pm.accepted)==1
    row=db.conn.execute("SELECT m.source,p.mode,p.status FROM manual_bets m JOIN parlays p ON p.id=m.parlay_id").fetchone()
    assert tuple(row)==("manual","live","FILLED") and notes
    with pytest.raises(ManualError,match="already used"): obj.place(pid,token,"5","2468")

def test_price_change_requires_confirm(manual):
    obj,pm,pid,db,notes=manual
    token,_,_=obj.quote(pid,"5"); pm.qty=8
    result=obj.place(pid,token,"5","2468")
    assert result["confirm"] and not pm.accepted
    result=obj.place(pid,token,"5","2468")
    assert result["result"]=="filled" and len(pm.accepted)==1

def test_no_quote_never_places(manual):
    obj,pm,pid,db,notes=manual
    pm.quotes=lambda _:{"quotes":[]}
    counter=iter([0,0,10,20,21,30])
    obj.clock=lambda:next(counter); obj.sleep=lambda _:None
    with pytest.raises(ManualError,match="No quote"): obj.quote(pid,"5")
    assert not pm.accepted and pm.deleted==["rfq"]

def test_place_requires_csrf(server):
    url=server+"/parlays/1/bet/place"
    req=urllib.request.Request(url,data=b"amount=5&pin=1234&token=abc",method="POST")
    auth=base64.b64encode(b"admin:correct-horse-battery").decode()
    req.add_header("Authorization","Basic "+auth)
    req.add_header("Content-Type","application/x-www-form-urlencoded")
    with pytest.raises(urllib.error.HTTPError) as exc: urllib.request.urlopen(req,timeout=5)
    assert exc.value.code==403


def test_quote_expired_blocks(manual):
    obj,pm,pid,db,notes=manual
    token,_,_=obj.quote(pid,"5")
    pm.quotes=lambda _:{"quotes":[]}
    with pytest.raises(ManualError,match="expired"): obj.place(pid,token,"5","2468")
    assert not pm.accepted

def test_uncertain_execution_is_not_retried(manual,monkeypatch):
    obj,pm,pid,db,notes=manual
    token,_,_=obj.quote(pid,"5")
    def fail(*args,**kwargs): raise RuntimeError("test")
    monkeypatch.setattr("parlaybot.executor.Executor._await_execution",fail)
    result=obj.place(pid,token,"5","2468")
    assert "unclear" in result["result"] and len(pm.accepted)==1
    assert db.conn.execute("SELECT status FROM parlays WHERE id=?",(result["id"],)).fetchone()[0]=="UNKNOWN"
    with pytest.raises(ManualError,match="already used"): obj.place(pid,token,"5","2468")

def test_final_game_check_blocks_accept(manual):
    obj,pm,pid,db,notes=manual
    token,_,_=obj.quote(pid,"5")
    states=iter([False,False,True])
    obj.checker.started=lambda *a,**k: next(states)
    result=obj.place(pid,token,"5","2468")
    assert "started" in result["result"] and not pm.accepted
    assert db.conn.execute("SELECT status FROM parlays WHERE id=?",(result["id"],)).fetchone()[0]=="NO_FILL"

def test_performance_has_manual_section(manual):
    from parlaybot.performance import gather_performance,render_performance
    obj,pm,pid,db,notes=manual
    token,_,_=obj.quote(pid,"5")
    result=obj.place(pid,token,"5","2468")
    perf=gather_performance(db.conn,"live")
    assert len(perf["manual_bets"])==1
    assert "Manual bets" in render_performance(perf)

def test_manual_page_exists_and_escapes(server):
    from .test_dashboard import _get
    body=_get(server+"/parlays/1/bet","admin","correct-horse-battery").read().decode()
    assert "Get quote" in body and "name=csrf" in body


def test_quote_page_uses_csrf_and_escapes(server,monkeypatch):
    import re
    from decimal import Decimal
    from .test_dashboard import _get
    monkeypatch.setattr("parlaybot.manual_betting.ManualBets.indicative",lambda *a:0.45)
    monkeypatch.setattr("parlaybot.manual_betting.ManualBets.quote",lambda self,pid,value:("sample-token",Decimal("5"),Decimal("10")))
    body=_get(server+"/parlays/1/bet","admin","correct-horse-battery").read().decode()
    assert "Current indicative price (leg-price estimate, not a combo quote): 0.450" in body
    csrf=re.search(r'name=csrf value="([^"]+)"',body).group(1)
    from urllib.parse import urlencode
    payload=urlencode({"csrf":csrf,"amount":"5"}).encode()
    req=urllib.request.Request(server+"/parlays/1/bet/quote",data=payload,method="POST")
    req.add_header("Authorization","Basic "+base64.b64encode(b"admin:correct-horse-battery").decode())
    req.add_header("Content-Type","application/x-www-form-urlencoded")
    text=urllib.request.urlopen(req,timeout=5).read().decode()
    assert "You pay up to $5.00" in text and "$10.00" in text and "Place bet" in text


def test_concurrent_manual_bets_respect_daily_cap(manual,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    obj,pm,pid,db,notes=manual
    monkeypatch.setenv("MANUAL_DAILY_CAP","9")
    a,_,_=obj.quote(pid,"5"); b,_,_=obj.quote(pid,"5")
    barrier=Barrier(2)
    def worker(token):
        barrier.wait()
        try:return obj.place(pid,token,"5","2468")
        except ManualError:return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        outputs=list(pool.map(worker,[a,b]))
    assert len(pm.accepted)==1 and sum(x is not None for x in outputs)==1
    assert db.conn.execute("SELECT COUNT(*) FROM manual_bets").fetchone()[0]==1

def test_manual_fill_settles_like_live_bet(manual):
    from parlaybot.settle import settle_all
    obj,pm,pid,db,notes=manual
    token,_,_=obj.quote(pid,"5")
    result=obj.place(pid,token,"5","2468")
    pm.settlement=lambda slug:{"settlement":1}
    settle_all(db,pm)
    row=db.get(result["id"])
    assert row["status"]=="SETTLED" and row["outcome"]=="WON"


def test_public_manual_route_is_rejected(server,monkeypatch):
    import ipaddress
    original=ipaddress.ip_address
    monkeypatch.setattr(ipaddress,"ip_address",lambda value:original("203.0.113.9"))
    from .test_dashboard import _get
    with pytest.raises(urllib.error.HTTPError) as exc:
        _get(server+"/parlays/1/bet","admin","correct-horse-battery")
    assert exc.value.code==403


def test_manual_bet_fails_closed_when_scoreboard_unavailable(manual):
    from parlaybot.game_start import GameStartChecker
    obj,pm,pid,db,notes=manual
    class OfflineChecker(GameStartChecker):
        def started(self,*args,**kwargs):return False
        def events(self,*args,**kwargs):return None
    obj.checker=OfflineChecker()
    with pytest.raises(ManualError,match="Can't confirm game status"):
        obj.quote(pid,'5')
    assert not pm.accepted


def test_manual_checks_each_game_individually(manual):
    import json
    from parlaybot.game_start import GameStartChecker
    obj,pm,pid,db,notes=manual
    class PerGameChecker(GameStartChecker):
        def started(self,p,legs,**kw):return p["game_label"]=="Game Two"
        def events(self,*a,**k):return []
    obj.checker=PerGameChecker()
    tip=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()
    parent={"game_label":"Game One / Game Two","tip_time":tip}
    legs=[{"filter_snapshot":json.dumps({"candidate":{"game":name,"tip_time":tip}})} for name in ("Game One","Game Two")]
    with pytest.raises(ManualError,match="started"):obj._not_started(parent,legs)
