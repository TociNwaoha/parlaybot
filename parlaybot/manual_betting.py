"""Manual quote and placement flow. A quote alone never accepts an order."""
from __future__ import annotations
import hashlib
import hmac
import html
import json
import math
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo
from .db import DB, utcnow
from .executor import Executor, _find, _quotes_list
from .game_start import GameStartChecker, _identity, _time
from .pm_client import PMError, amount
from .risk import buying_power_from

ET=ZoneInfo("America/New_York")

class ManualError(Exception):
    pass

def positive_money(value):
    try:
        x=Decimal(str(value))
    except (InvalidOperation,ValueError):
        raise ManualError("Enter a valid dollar amount.") from None
    if not x.is_finite() or x<=0 or x>Decimal("1000000"):
        raise ManualError("Enter a positive amount in dollars and cents.")
    try:
        if x!=x.quantize(Decimal("0.01")): raise ManualError("Enter a positive amount in dollars and cents.")
    except InvalidOperation:
        raise ManualError("Enter a valid dollar amount.") from None
    return x

def setting(name,default):
    try: return positive_money(os.environ.get(name,default))
    except ManualError: raise ManualError("Manual betting limits are not configured correctly.") from None

def configured_pin(base):
    # Read only the named setting, never return or print other values.
    result=None
    try:
        for line in (base/".env").read_text().splitlines():
            key,sep,value=line.partition("=")
            if sep and key.strip().removeprefix("export ").strip()=="BET_PIN":
                result=value.strip().strip("\"'") 
    except OSError: pass
    return result or os.environ.get("BET_PIN","")

def authorized(pin,expected):
    return bool(len(expected)==4 and expected.isascii() and expected.isdigit() and
                len(pin)==4 and pin.isascii() and pin.isdigit() and
                hmac.compare_digest(pin,expected))

def within_ten_percent(new,shown):
    return shown>0 and abs(new-shown)<=shown*Decimal("0.10")

def words(error):
    if isinstance(error,ManualError): return str(error)
    if isinstance(error,PMError):
        detail=str(error.body or "").lower()
        if "insufficient" in detail and ("balance" in detail or "fund" in detail or "buying power" in detail):
            return "Insufficient balance."
        if "expired" in detail:return "The quote expired. Get a new quote."
        if "closed" in detail:return "The market is closed."
        if error.outcome_unknown: return "The exchange response was unclear. Check Polymarket before trying again."
        if error.status in (401,403): return "Polymarket authentication failed."
        if error.status in (404,409,410,422): return "The market is closed or the quote has expired."
        if error.status==429: return "The exchange is busy. Try again later."
    return "Could not contact Polymarket. Try again later."

class ManualBets:
    def __init__(self,cfg,pm,telegram=None,checker=None,sleep=time.sleep,clock=time.monotonic):
        self.cfg,self.pm,self.telegram=cfg,pm,telegram
        self.checker=checker or GameStartChecker()
        self.sleep,self.clock=sleep,clock
        self.lock=threading.Lock()
        self.event_lock=threading.Lock()
        self.event_cache={}
        self.sessions={}

    def _enabled(self):
        if os.environ.get("MANUAL_BETTING_ENABLED","").lower()!="true":
            raise ManualError("Manual betting is disabled.")

    def _source(self,db,pid):
        p=db.get(pid)
        if p is None: raise ManualError("This parlay was not found.")
        legs=db.legs(pid)
        if not legs: raise ManualError("This parlay has no available legs.")
        return p,legs

    def _polymarket_event(self,slug):
        if not slug:return None
        with self.event_lock:
            cached=self.event_cache.get(slug)
            if cached and self.clock()-cached[0]<120:
                return cached[1]
            try:
                response=self.pm.event_by_slug(slug)
                event=response.get("event",response) if isinstance(response,dict) else None
                if not isinstance(event,dict) or event.get("slug",slug)!=slug:return None
            except Exception:
                return None
            self.event_cache[slug]=(self.clock(),event)
            return event

    def _not_started(self,p,legs):
        now=datetime.now(timezone.utc)
        loaded=set()
        for leg in legs:
            item=dict(leg);parent=dict(p)
            codes,day,tip=_identity(item,parent)
            try:
                snapshot=json.loads(item.get("filter_snapshot") or "{}")
                game=(snapshot.get("candidate") or {}).get("game")
            except (ValueError,TypeError,AttributeError):
                game=None
            if game:parent["game_label"]=game
            pm=self._polymarket_event(item.get("event_slug"))
            safe_pm=False
            if pm is not None:
                start=_time(pm.get("startTime"))
                status=str(pm.get("status") or "").lower()
                if pm.get("live") is True or pm.get("closed") is True or pm.get("ended") is True or pm.get("active") is False or status in ("live","closed","ended","in_progress","inactive","final","event_status_live","event_status_closed","event_status_ended","event_status_in_progress","event_status_inactive","event_status_final"):
                    raise ManualError("A game has started. This parlay cannot be placed.")
                if start is not None and now>=start:
                    raise ManualError("A game has started. This parlay cannot be placed.")
                safe_pm=(start is not None and pm.get("active") is True and pm.get("live") is False and pm.get("closed") is False)
            # A trustworthy stored scheduled time can block, never by itself allow.
            if not safe_pm and tip is not None and now>=tip:
                raise ManualError("A game has started. This parlay cannot be placed.")
            espn=None
            if day and (codes or " / " not in str(parent.get("game_label") or "")):
                if isinstance(self.checker,GameStartChecker):
                    events=self.checker.events(day,force=day not in loaded)
                    loaded.add(day)
                    if events is not None:
                        espn=self.checker.started(parent,[item],now=now,force=False)
                else:
                    try:espn=self.checker.started(parent,[item],now=now,force=True)
                    except Exception:espn=None
            if espn is True:
                raise ManualError("A game has started. This parlay cannot be placed.")
            if not safe_pm and espn is not False:
                raise ManualError("Can't confirm game status")

    def indicative(self,legs):
        prices=[]
        try:
            for leg in legs:
                r=self.pm.bbo(leg["market_slug"])
                data=r.get("marketData",r)
                if leg["side"]=="SIDE_BUY":price=amount(data.get("bestAsk"))
                else:
                    bid=amount(data.get("bestBid"))
                    price=None if bid is None else 1-bid
                if price is None or not math.isfinite(price) or not 0<price<1:return None
                prices.append(price)
        except Exception:return None
        return math.prod(prices) if prices else None

    def _amount(self,value):
        x=positive_money(value)
        if x>setting("MANUAL_MAX_STAKE","25"):raise ManualError("Amount exceeds the manual maximum stake.")
        return x

    def _best(self,rfq,stake,deadline):
        best=None
        while self.clock()<deadline:
            try:
                remaining=max(0.01,deadline-self.clock())
                old_timeout=getattr(self.pm,"timeout",None)
                if old_timeout is not None:self.pm.timeout=min(old_timeout,remaining)
                try:
                    response=self.pm.quotes_once(rfq) if hasattr(self.pm,"quotes_once") else self.pm.quotes(rfq)
                finally:
                    if old_timeout is not None:self.pm.timeout=old_timeout
                for q in _quotes_list(response):
                    if q.get("status")!="QUOTE_STATUS_ACTIVE" or not q.get("id"):continue
                    price=amount(q.get("buyPrice"));qty=amount(q.get("buyQtyDecimal"))
                    if price is None or qty is None or not math.isfinite(price) or not math.isfinite(qty) or not 0<price<1 or qty<=0:continue
                    if Decimal(str(qty))*Decimal(str(price))>stake:continue
                    item={"id":q["id"],"price":price,"payout":Decimal(str(qty))}
                    if best is None or item["payout"]>best["payout"]:best=item
            except PMError:pass
            if best is not None:break
            self.sleep(min(1,max(0,deadline-self.clock())))
        return best

    def quote(self,pid,value):
        self._enabled();stake=self._amount(value)
        db=DB(self.cfg.db_path)
        try:
            p,legs=self._source(db,pid);self._not_started(p,legs)
            combo=self.pm.create_combo([{"symbol":l["market_slug"],"side":l["side"]} for l in legs])
            symbol=_find(combo,"symbol","comboSymbol")
            if not symbol:raise ManualError("The exchange could not create this parlay.")
            rfq=_find(self.pm.create_manual_cash_rfq(symbol,stake),"rfqId","id")
            if not rfq:raise ManualError("The exchange did not return a quote request.")
            quote=self._best(rfq,stake,self.clock()+20)
            if not quote:
                try:self.pm.delete_rfq(rfq)
                except PMError:pass
                raise ManualError("No quote arrived. No bet was placed.")
            token=secrets.token_urlsafe(32)
            leg_key=tuple((l["market_slug"],l["side"]) for l in legs)
            with self.lock:self.sessions[token]={"pid":pid,"stake":stake,"rfq":rfq,"symbol":symbol,"quote":quote,"state":"ready","created":self.clock(),"legs":leg_key}
            return token,stake,quote["payout"]
        finally:db.conn.close()

    def _fresh(self,session):
        if self.clock()-session["created"]>120:raise ManualError("The quote expired. Get a new quote.")
        quotes=_quotes_list(self.pm.quotes(session["rfq"]))
        options=[]
        for q in quotes:
            if q.get("status")!="QUOTE_STATUS_ACTIVE" or not q.get("id"):continue
            price=amount(q.get("buyPrice"));qty=amount(q.get("buyQtyDecimal"))
            if price is None or qty is None or not math.isfinite(price) or not math.isfinite(qty) or not 0<price<1 or qty<=0:continue
            if Decimal(str(qty))*Decimal(str(price))>session["stake"]:continue
            options.append({"id":q["id"],"price":price,"payout":Decimal(str(qty))})
        if not options:raise ManualError("The quote expired. Get a new quote.")
        return max(options,key=lambda q:q["payout"])

    def place(self,pid,token,value,pin):
        self._enabled();stake=self._amount(value)
        if not authorized(pin,configured_pin(self.cfg.base_dir)):raise ManualError("Incorrect PIN or PIN not configured.")
        with self.lock:
            session=self.sessions.get(token)
            if not session or session["pid"]!=pid or session["state"]!="ready" or session["stake"]!=stake:
                raise ManualError("Quote unavailable or already used. Get a new quote.")
            session["state"]="checking"
        db=DB(self.cfg.db_path)
        recorded=False
        try:
            p,legs=self._source(db,pid);self._not_started(p,legs)
            if tuple((l["market_slug"],l["side"]) for l in legs)!=session["legs"]:
                raise ManualError("The parlay changed. Get a new quote.")
            balance=buying_power_from(self.pm.balances())
            if balance is None or not math.isfinite(balance):raise ManualError("Account balance unavailable.")
            fresh=self._fresh(session)
            if not within_ten_percent(fresh["payout"],session["quote"]["payout"]):
                with self.lock:
                    session["quote"]=fresh;session["state"]="ready"
                return {"confirm":True,"token":token,"stake":stake,"payout":fresh["payout"]}
            # Serialize daily budget and duplicate prevention before contacting accept.
            now=datetime.now(timezone.utc);local=now.astimezone(ET)
            start=datetime(local.year,local.month,local.day,tzinfo=ET).astimezone(timezone.utc).isoformat()
            with db.tx() as conn:
                total=conn.execute("SELECT COALESCE(SUM(m.stake),0) FROM manual_bets m JOIN parlays p ON p.id=m.parlay_id WHERE m.created_at>=? AND p.status NOT IN ('FAILED','NO_FILL')",(start,)).fetchone()[0]
                pending=conn.execute("SELECT COALESCE(SUM(m.stake),0) FROM manual_bets m JOIN parlays p ON p.id=m.parlay_id WHERE p.status IN ('EXECUTING','UNKNOWN')").fetchone()[0]
                if Decimal(str(total))+stake>setting("MANUAL_DAILY_CAP","100"):raise ManualError("Today's manual betting limit would be exceeded.")
                if stake+Decimal(str(pending))>Decimal(str(balance)):raise ManualError("Insufficient available balance.")
                source=dict(p);stamp=utcnow()
                fields={"run_id":source["run_id"],"created_at":stamp,"updated_at":stamp,"mode":"live","game_label":source["game_label"],"tip_time":source["tip_time"],"model_p_joint":source["model_p_joint"],"market_p_indep":source["market_p_indep"],"p_used":source["p_used"],"indicative_price":fresh["price"],"limit_price":fresh["price"],"fee_est":source["fee_est"],"edge_est":source["edge_est"],"rationale":source["rationale"],"status":"EXECUTING","stake_usd":float(stake),"approved_at":stamp,"combo_symbol":session["symbol"],"rfq_id":session["rfq"],"quote_id":fresh["id"],"quoted_price":fresh["price"],"strategy":source.get("strategy"),"variant":source.get("variant"),"spec_version":source.get("spec_version")}
                keys=list(fields);new_id=conn.execute("INSERT INTO parlays("+",".join(keys)+") VALUES("+",".join("?" for _ in keys)+")",[fields[k] for k in keys]).lastrowid
                for leg in legs:
                    data=dict(leg);keys=[k for k in data if k not in ("id","parlay_id","settlement","actual_stat","stat_margin")]
                    conn.execute("INSERT INTO legs(parlay_id,"+",".join(keys)+") VALUES("+",".join("?" for _ in range(len(keys)+1))+")",[new_id]+[data[k] for k in keys])
                conn.execute("INSERT INTO manual_bets(parlay_id,proposal_id,source,stake,created_at,nonce) VALUES(?,?,?,?,?,?)",(new_id,pid,"manual",float(stake),stamp,hashlib.sha256(token.encode()).hexdigest()))
            recorded=True
            with self.lock:session["state"]="used"
            try:
                self._not_started(p,legs)
            except ManualError as exc:
                db.transition(new_id,["EXECUTING"],"NO_FILL","game status changed before acceptance")
                return {"result":str(exc),"id":new_id}
            try:
                try:
                    self.pm.accept_quote(session["rfq"],fresh["id"],"SIDE_BUY")
                except PMError as exc:
                    if not exc.outcome_unknown:
                        db.transition(new_id,["EXECUTING"],"NO_FILL","manual quote rejected")
                        return {"result":"The quote expired or was rejected. No bet was placed.","id":new_id}
                result=Executor(self.cfg,db,self.pm)._await_execution(new_id,session["rfq"],fresh["id"],fresh["price"])
            except Exception:
                db.transition(new_id,["EXECUTING"],"UNKNOWN","manual execution outcome unknown")
                if self.telegram:
                    try:self.telegram.send("Manual bet outcome unknown. Check Polymarket before trying again.")
                    except Exception:db.audit(new_id,"manual_telegram_failed",{"reason":"notification failed"})
                return {"result":"The order outcome is unclear. Check Polymarket before trying again.","id":new_id}
            if self.telegram and result.status in ("FILLED","UNKNOWN"):
                try:
                    names=", ".join(str(l["title"] or l["market_slug"]) for l in legs)
                    saved=db.get(new_id)
                    if result.status=="FILLED" and saved["fill_qty"] is not None and saved["cost_usd"] is not None:
                        amounts="stake $"+format(saved["cost_usd"],".2f")+" · payout $"+format(saved["fill_qty"],".2f")
                    else:
                        amounts="requested stake $"+format(stake,".2f")+" · quoted payout $"+format(fresh["payout"],".2f")+"; check Polymarket"
                    self.telegram.send("Manual bet "+html.escape(result.status)+": "+html.escape(names)+" · "+amounts)
                except Exception:db.audit(new_id,"manual_telegram_failed",{"reason":"notification failed"})
            return {"result":result.message,"id":new_id}
        finally:
            if not recorded:
                with self.lock:
                    if session["state"]=="checking":session["state"]="ready"
            db.conn.close()
