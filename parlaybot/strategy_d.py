"""Strategy D rules; missing research fails closed."""
from __future__ import annotations
import math
import statistics
from collections import Counter
from .strategy_phase1 import _minutes, _stat, _number


def under_filter(candidate,games,position,injury_status,injury_report_ok,starter_out,spread,*,team=None):
    line=_number(candidate.line);price=_number(candidate.cost)
    values=[_stat(g,candidate.stat) for g in games[:15]]
    valid=len(values)>=15 and all(v is not None for v in values)
    recent=values[:10] if valid else []
    minutes=[_minutes(g.get("MIN")) for g in games[:10]]
    median=statistics.median(minutes) if len(minutes)==10 and all(m is not None for m in minutes) else None
    pos=str(position or "").upper().replace(" ","")
    bench=median is not None and median<22
    center=("C" in pos)
    wing=("G" in pos or "F" in pos or "WING" in pos) and not center
    role_ok=(center and candidate.stat in ("AST","PTS")) or (wing and candidate.stat=="REB") or (bench and candidate.stat in ("PTS","AST") and bool(pos))
    checks={
      "short_side":candidate.kind=="prop" and candidate.side=="SIDE_SELL" and bool(getattr(candidate,"line_inclusive",False)),
      "price":price is not None and .88<=price<=.97,
      "stat":candidate.stat in ("PTS","REB","AST") and line is not None,
      "logs":valid,
      "under_l10":valid and line is not None and sum(v<line for v in recent)==10,
      "under_l15":valid and line is not None and sum(v<line for v in values)>=14,
      "line_at_least_l10_max":valid and line is not None and line>=max(recent),
      "role":bool(role_ok),
      "minutes_known":median is not None,
      "injury":bool(injury_report_ok and not (injury_status or "").strip()),
      "starter_status":starter_out is False,
      "spread":not bench or (spread is not None and spread<10),
      "team_known":bool(team),
      "combo_eligible":getattr(candidate,"combo_enabled",None) is True,
    }
    return {"passed":all(checks.values()),"checks":checks,"measurements":{
        "under_l10":sum(v<line for v in recent) if valid and line is not None else None,
        "under_l15":sum(v<line for v in values) if valid and line is not None else None,
        "l10_max":max(recent) if recent else None,"minutes_median":median,"bench":bench,"spread":spread,
        "position":position,"line":line,"price":price,"team":team}}


def rank_fillers(reports):
    return sorted((x for x in reports if x.get("passed")),key=lambda x:(
        -(x["measurements"].get("under_l15") or 0),
        -((x["measurements"].get("line") or 0)-(x["measurements"].get("l10_max") or 0)),
        -(x["measurements"].get("price") or 0)))[:25]


def validate_d(legs,anchor_legs=(),filler_legs=(),p_with=None,p_fillers=None):
    errors=[]
    if not 3<=len(legs)<=10:errors.append("D requires 3–10 legs")
    anchors=set(anchor_legs);fillers=set(filler_legs)
    ids=[str(l.get("id")) for l in legs]
    if len(ids)!=len(set(ids)) or anchors&fillers or set(ids)!=(anchors|fillers):errors.append("D leg classification")
    if len(anchors)>2:errors.append("D at most two anchors")
    if not fillers:errors.append("D requires fillers")
    prices=[_number(l.get("market_price")) for l in legs]
    if any(v is None or not 0<v<1 for v in prices):combined=None
    else:combined=math.prod(prices)
    if combined is None or not 1/3<=combined<=1/1.5:errors.append("D payout 1.5x–3x")
    teams=Counter()
    player_stats=set()
    for leg in legs:
        lid=str(leg.get("id"));price=_number(leg.get("market_price"))
        side=leg.get("side");tier=leg.get("filter",{}).get("color")
        if lid in anchors and not (leg.get("kind")=="prop" and side=="SIDE_BUY" and leg.get("filter",{}).get("passed") is True and tier in ("PURPLE","GREEN") and price is not None and .70<=price<=.90):
            errors.append("D invalid anchor")
        if lid in fillers:
            teams[leg.get("team")]+=1
            under=leg.get("kind")=="prop" and side=="SIDE_SELL" and leg.get("filter",{}).get("passed") is True and leg.get("filter",{}).get("checks",{}).get("short_side") is True and price is not None and .88<=price<=.97
            star=leg.get("kind")=="prop" and side=="SIDE_BUY" and leg.get("filter",{}).get("passed") is True and leg.get("is_star") is True and tier=="PURPLE" and price is not None and .90<=price<=.93
            if not (under or star):errors.append("D invalid filler")
        key=(str(leg.get("player") or "").casefold(),str(leg.get("stat") or "").upper())
        if not key[0] or not key[1] or key in player_stats:errors.append("D duplicate or unknown player/stat")
        player_stats.add(key)
    if any(team is None or n>3 for team,n in teams.items()):errors.append("D at most three fillers per team")
    if anchors:
        try:
            pw,pf=float(p_with),float(p_fillers)
            if not all(math.isfinite(v) and 0<=v<=1 for v in (pw,pf)) or pf-pw>.10+1e-9:errors.append("D anchor probability reduction")
        except (ValueError,TypeError):errors.append("D anchor probability reduction")
        filler_prices=[_number(l.get("market_price")) for l in legs if str(l.get("id")) in fillers]
        base=math.prod(filler_prices) if filler_prices and all(v is not None and v>0 for v in filler_prices) else None
        # Adding anchors must move the payout toward, not above, the target interval.
        if base is None or combined is None or base<=1/3 or combined>=base:
            errors.append("D anchor does not improve target payout")
    return list(dict.fromkeys(errors))



def daily_capacity(conn,since_iso):
    count=conn.execute("SELECT COUNT(*) FROM parlays WHERE strategy='D' AND created_at>=? AND status NOT IN ('PRICER_REJECTED','WATCHLIST','COUNCIL_PASSED')",(since_iso,)).fetchone()[0]
    return max(0,2-count)
