"""Read-only performance calculations and server-rendered charts."""
from __future__ import annotations

import html
import math
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .dashboard_shell import PICKERS, RETIRED
from .pm_client import PolymarketUS, amount
from .dashboard_legs import LegSources, enrich_legs, leg_result, final_score

ET = ZoneInfo("America/New_York")
OPEN = ("FILLED", "UNKNOWN", "PRACTICE")
FEW = 30        # below this many results a percentage says very little


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _time(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return datetime.min.replace(tzinfo=timezone.utc)


class BalanceCache:
    """Cache both successful and failed balance lookups for 60 seconds."""
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.checked_at = None
        self.value = None

    def get(self, cfg):
        with self.lock:
            now = self.clock()
            if self.checked_at is not None and now - self.checked_at < 60:
                return self.value
            try:
                client = PolymarketUS(cfg.pm_key_id, cfg.pm_secret_key, cfg.pm_api_base, cfg.pm_gateway_base)
                response = client.balances()
                balances = response.get("balances", [])
                usd = next((b for b in balances if str(b.get("currency", "")).upper() == "USD"), None)
                if usd is None and len(balances) == 1:
                    usd = balances[0]
                self.value = _number(amount(usd.get("currentBalance"))) if isinstance(usd, dict) else None
            except Exception:
                self.value = None
            self.checked_at = self.clock()
            return self.value


def gather_performance(conn, mode, strategy=None, version=None, variant=None):
    if mode not in ("live", "paper"):
        mode = "live"
    result = {"mode": mode, "strategy": strategy, "version": version, "settled": [], "open": [], "pnl": 0.0, "staked": 0.0,
              "roi": None, "wins": 0, "win_rate": None, "at_risk": 0.0,
              "average_price": None, "implied_payout": None, "longest_loss": 0, "losses": 0, "equity": [], "breakdowns": {}, "range": "all",
              "expected_profit": 0.0, "cumulative": [], "daily": [], "tracked_rejected": [], "watchlist": [], "watchlist_pnl": 0.0, "variant": variant, "tier_calibration": [], "strategy_calibration": [], "top2_block_calibration": None}
    if conn is None:
        return result
    extra = (" AND p.strategy=?" if strategy else "") + (" AND p.spec_version=?" if version is not None else "")
    args = [mode] + ([strategy] if strategy else []) + ([version] if version is not None else [])
    if variant:
        extra += " AND COALESCE(p.variant,'single')=?"
        args.append(variant)
    result['manual_bets']=[]
    if mode == 'live' and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manual_bets'").fetchone():
        result['manual_bets']=[dict(r) for r in conn.execute("SELECT p.id,p.status,p.outcome,p.cost_usd,p.pnl_usd,m.stake FROM manual_bets m JOIN parlays p ON p.id=m.parlay_id ORDER BY p.id DESC")]
    rows = [dict(r) for r in conn.execute(
        "SELECT p.*, r.id AS existing_run_id FROM parlays p LEFT JOIN runs r ON r.id=p.run_id "
        "WHERE p.mode=? AND p.status IN ('SETTLED','FILLED','UNKNOWN','PRACTICE')" + extra, args)]
    sources = LegSources(conn)
    for p in rows:
        p["legs"] = enrich_legs(conn,p,[dict(r) for r in conn.execute("SELECT * FROM legs WHERE parlay_id=? ORDER BY idx", (p["id"],))], sources)
    settled = sorted((p for p in rows if p["status"] == "SETTLED"),
                     key=lambda p: (_time(p["settled_at"] or p["updated_at"]), p["id"]))
    opened = sorted((p for p in rows if p["status"] in OPEN),
                    key=lambda p: (_time(p["approved_at"] or p["updated_at"] or p["created_at"]), p["id"]), reverse=True)
    result["settled"], result["open"] = settled, opened
    result["strategy_results"]=[]
    for code in ("A","B","C","D"):
        subset=[p for p in settled if p.get("strategy")==code]
        cost=sum(_number(p.get("cost_usd")) or 0 for p in subset)
        pnl=sum(_number(p.get("pnl_usd")) or 0 for p in subset)
        calibrated=[p for p in subset if p.get("outcome") in ("WON","LOST") and _number(p.get("model_p_joint")) is not None]
        brier=(sum((_number(p["model_p_joint"])-(p["outcome"]=="WON"))**2 for p in calibrated)/len(calibrated)) if calibrated else None
        result["strategy_results"].append({"strategy":code,"settled":len(subset),"roi":pnl/cost if cost else None,"brier":brier})
    result["pnl"] = sum(_number(p["pnl_usd"]) or 0 for p in settled)
    result["staked"] = sum(_number(p["cost_usd"]) or 0 for p in rows)
    result["roi"] = result["pnl"] / result["staked"] if result["staked"] else None
    result["wins"] = sum(p["outcome"] == "WON" for p in settled)
    result["losses"] = sum(p["outcome"] == "LOST" for p in settled)
    decided=result["wins"]+result["losses"]
    result["win_rate"] = result["wins"] / decided if decided else None
    result["at_risk"] = sum(_number(p["cost_usd"]) or 0 for p in opened)
    prices = [v for p in rows if (v := _number(p["fill_price"])) is not None and v > 0]
    if prices:
        result["average_price"] = sum(prices) / len(prices)
        result["implied_payout"] = 1 / result["average_price"]
    streak = 0
    daily = defaultdict(float)
    cumulative = 0.0
    for p in settled:
        streak = streak + 1 if p["outcome"] == "LOST" else 0
        result["longest_loss"] = max(result["longest_loss"], streak)
        pnl = _number(p["pnl_usd"]) or 0
        cumulative += pnl
        result["cumulative"].append(cumulative)
        result['equity'].append({'at':p['settled_at'] or p['updated_at'],'parlay':p.get('game_label') or ('#'+str(p['id'])),'pnl':pnl,'cumulative':cumulative})
        date = _time(p["settled_at"] or p["updated_at"])
        if date.year > 1:
            daily[date.astimezone(ET).date().isoformat()] += pnl
        edge, cost, limit = (_number(p[k]) for k in ("edge_est", "cost_usd", "limit_price"))
        if edge is not None and cost is not None and limit is not None and limit > 0:
            result["expected_profit"] += edge * cost / limit
    result["daily"] = sorted(daily.items())
    groups={'strategy':defaultdict(list),'legs':defaultdict(list),'tier':defaultdict(list),'stat':defaultdict(list)}
    for p in settled:
        groups['strategy'][(p.get('strategy') or 'Legacy')+' · '+PICKERS.get(p.get('variant') or 'single','Older')].append(p)
        groups['legs'][str(len(p['legs']))].append(p)
        for leg in p['legs']:
            outcome=leg_result(leg)[0]
            if outcome not in ('WON','LOST'):
                continue
            try:snapshot=__import__('json').loads(leg.get('filter_snapshot') or '{}')
            except (TypeError,ValueError):snapshot={}
            tier=snapshot.get('color') if isinstance(snapshot,dict) else None
            data={'won':outcome=='WON','market':_number(leg.get('market_price'))}
            groups['tier'][tier or 'Unknown'].append(data)
            groups['stat'][leg.get('stat') or ('Moneyline' if leg.get('kind')=='moneyline' else 'Unknown')].append(data)
    for kind in ('strategy','legs'):
        result['breakdowns'][kind]=[{'label':label,'n':len(ps),'wins':sum(x['outcome']=='WON' for x in ps),
            'pnl':sum(_number(x.get('pnl_usd')) or 0 for x in ps)} for label,ps in sorted(groups[kind].items())]
    for kind in ('tier','stat'):
        result['breakdowns'][kind]=[]
        for label,legs in sorted(groups[kind].items()):
            prices=[x['market'] for x in legs if x['market'] is not None]
            result['breakdowns'][kind].append({'label':label,'n':len(legs),'wins':sum(x['won'] for x in legs),
                'market':sum(prices)/len(prices) if prices else None})
    result["tracked_rejected"] = [dict(r) for r in conn.execute(
        "SELECT p.id,p.outcome,p.model_p_joint,p.market_p_indep,p.strategy,p.spec_version FROM parlays p "
        "WHERE p.mode=? AND p.status='PRICER_REJECTED' AND p.outcome IN ('WON','LOST')" + extra, args)]
    if conn.execute("SELECT 1 FROM pragma_table_info('parlays') WHERE name='hypo_pnl_usd'").fetchone():
        result["watchlist"] = [dict(r) for r in conn.execute("SELECT p.id,p.outcome,p.hypo_pnl_usd,p.hypo_cost_usd FROM parlays p WHERE p.mode=? AND p.status='WATCHLIST'"+extra,args)]
        result["watchlist_pnl"] = sum(_number(r.get('hypo_pnl_usd')) or 0 for r in result["watchlist"])
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='evaluated_legs'").fetchone():
        observations=[dict(r) for r in conn.execute("SELECT * FROM evaluated_legs WHERE settled_at IS NOT NULL AND hit IS NOT NULL AND exchange_settlement IN (0,1) AND id IN (SELECT MAX(id) FROM evaluated_legs WHERE settled_at IS NOT NULL GROUP BY event_slug,market_slug,side)")]
        for tier in ('PURPLE','GREEN','YELLOW'):
            subset=[r for r in observations if r['tier']==tier and _number(r['price']) is not None]
            if subset:
                result['tier_calibration'].append({'tier':tier,'n':len(subset),'hit_rate':sum(r['hit'] for r in subset)/len(subset),'market':sum(r['price'] for r in subset)/len(subset)})
        blocked=[r for r in observations if r['top2_blocked']]
        result['top2_block_calibration']={'n':len(blocked),'hits':sum(r['hit'] for r in blocked)}
    query="SELECT p.strategy,p.variant,COUNT(*) n,AVG(p.outcome='WON') hit_rate,AVG(p.market_p_indep) market FROM parlays p WHERE p.mode=? AND p.outcome IN ('WON','LOST')"+extra+" GROUP BY p.strategy,p.variant"
    result['strategy_calibration']=[dict(r) for r in conn.execute(query,args)]
    return result


def _cumulative_chart(values, points=None):
    if not values:
        return "<p class=dim>No settled bets yet.</p>"
    lo, hi = min(0, *values), max(0, *values)
    if lo == hi:
        lo, hi = lo - 1, hi + 1
    lo, hi = lo - (hi-lo)*.08, hi + (hi-lo)*.08
    signed = lambda v: ("−" if v < 0 else "+") + f"${abs(v):.2f}"
    x = lambda i: 64 + (i * 636 / max(len(values)-1, 1))
    y = lambda v: 190 - (v-lo) * 160 / (hi-lo)
    line = " ".join(f"{x(i):.2f},{y(v):.2f}" for i, v in enumerate(values))
    marks = []
    for i, v in enumerate(values):
        text = f"Bet {i+1} · total {signed(v)}"
        if points:
            text = (f"{_time(points[i]['at']).astimezone(ET).strftime('%b %-d, %-I:%M %p')} ET · {points[i]['parlay']} · "
                    f"{signed(points[i]['pnl'])} · total {signed(v)}")
        text = html.escape(text, quote=True)
        marks.append(f'<circle class=hit cx="{x(i):.2f}" cy="{y(v):.2f}" r="5" data-tip="{text}"><title>{text}</title></circle>')
    zero, last = y(0), len(values)-1
    end = signed(values[-1])
    return ("<div class=chart><svg data-chart viewBox='0 0 780 240' role='img' aria-label='Cumulative profit and loss by settled bet'>"
            f"<path d='M{x(0):.2f} {zero:.2f}L{line.replace(' ', 'L')}L{x(last):.2f} {zero:.2f}Z' fill='var(--info)' opacity='.12'/>"
            f"<line x1='64' y1='{zero:.2f}' x2='700' y2='{zero:.2f}' stroke='var(--ink-3)' stroke-width='1'/>"
            f"<polyline class=trace pathLength=1 points='{line}' fill='none' stroke='var(--info)' stroke-width='2' stroke-linejoin='round'/>"
            f"<circle cx='{x(last):.2f}' cy='{y(values[-1]):.2f}' r='5' fill='var(--info)' stroke='var(--surface)' stroke-width='2'/>{''.join(marks)}"
            f"<text x='710' y='{y(values[-1])+5:.2f}' style='fill:var(--ink);font-weight:600'>{end}</text>"
            + (f"<text x='56' y='34' text-anchor='end'>${hi:.2f}</text>" if zero-30 > 16 else "") +
            f"<text x='56' y='{zero+4:.2f}' text-anchor='end'>$0</text>"
            + (f"<text x='56' y='194' text-anchor='end'>-${abs(lo):.2f}</text>" if abs(190-zero) > 16 else "")
            + f"<text x='64' y='212'>1</text><text x='700' y='212' text-anchor='end'>{len(values)}</text>"
            "<text x='382' y='230' text-anchor='middle'>Settled bet number</text></svg></div>")


def _daily_chart(days):
    if not days:
        return "<p class=dim>No settled bets yet.</p>"
    width = max(780, len(days) * 26 + 90)
    scale = max((abs(v) for _, v in days), default=0) or 1
    slot = (width - 90) / len(days)
    every = max(1, math.ceil(74 / slot))      # room for a date label
    thick = min(slot * .7, 34)
    bars = []
    for i, (day, value) in enumerate(days):
        x, h = 60 + i * slot + slot / 2, abs(value) / scale * 75
        top = 105-h if value >= 0 else 105
        name = datetime.fromisoformat(day).strftime("%b %-d")
        label = html.escape(f"{name}: {'−' if value < 0 else '+'}${abs(value):.2f}", quote=True)
        bars.append(f"<rect x='{x-thick/2:.2f}' y='{top:.2f}' width='{thick:.2f}' height='{h:.2f}' rx='{min(4, h/2):.1f}' "
                    f"fill='var(--{'good' if value >= 0 else 'bad'})' data-tip='{label}'><title>{label}</title></rect>")
        if i % every == 0:
            bars.append(f"<text x='{x:.2f}' y='205' text-anchor='middle'>{html.escape(name)}</text>")
    return (f"<div class=chart><svg data-chart viewBox='0 0 {width} 230' role='img' aria-label='Daily profit and loss by Eastern date'>"
            f"<line x1='60' y1='105' x2='{width-30}' y2='105' stroke='var(--ink-3)'/>"
            f"<text x='52' y='34' text-anchor='end'>${scale:.2f}</text><text x='52' y='109' text-anchor='end'>$0</text>"
            f"<text x='52' y='184' text-anchor='end'>-${scale:.2f}</text><text x='{width/2:.0f}' y='226' text-anchor='middle'>Settlement date (ET)</text>"
            + "".join(bars) + "</svg></div>")


def _compare(label, n, actual, market):
    """One row: how often it happened (bar) against what the market price said (tick)."""
    mark = "" if market is None else f'<u style="left:{min(max(market, 0), 1):.1%}"></u>'
    said = "—" if market is None else f"{market:.1%}"
    return (f"<div class=cmp><b>{html.escape(str(label))}</b><div class=bars aria-hidden=true><i style='width:{min(max(actual, 0), 1):.1%}'></i>{mark}</div>"
            f"<span class=num>hit {f'{actual:.1%} of {n}' if n >= FEW else f'{round(actual * n)} of {n}'} · price said {said}</span></div>")


def render_performance(d, balance=None, scores=None, now=None):
    e = lambda v: html.escape(str(v if v is not None else "—"), quote=True)
    money = lambda v: ("−" if v < 0 else "") + f"${abs(v):,.2f}"
    percent = lambda v: "—" if v is None else f"{v:+.1%}"
    mode = d["mode"]
    tiles = [(money(d["pnl"]), "Profit or loss"), (percent(d["roi"]), "Return on money bet"),
             (f"{d['wins']}-{d['losses']}", "Won and lost"),
             ("—" if d["win_rate"] is None else f"{d['win_rate']:.1%}" if d["wins"] + d["losses"] >= FEW else f"{d['wins']} of {d['wins'] + d['losses']}", "Win rate"),
             (str(len(d["open"])), "Open bets"), (money(d["staked"]), "Total bet"),
             (str(len(d["settled"])), "Finished bets"), (money(d["at_risk"]), "In open bets now"),
             ("—" if d["average_price"] is None else f"{d['average_price']:.3f}", "Average price paid"),
             ("—" if d["implied_payout"] is None else f"{d['implied_payout']:.2f}x", "Average payout when one hits"),
             (str(d["longest_loss"]), "Longest losing streak")]
    if mode == "live":
        tiles.append(("balance unavailable" if balance is None else money(balance), "Polymarket account balance"))
    def link(label, on=False, **changes):
        keep = {"mode": mode, "variant": d.get("variant"), "strategy": d.get("strategy"), "version": d.get("version"), "range": d.get("range", "all"), **changes}
        query = urlencode({key: value for key, value in keep.items() if value is not None})
        return f"<a href='/performance?{e(query)}'" + (" aria-current='page'" if on else "") + f">{e(label)}</a>"
    choices = lambda key, options, name: (f"<nav class=seg aria-label='{name}'>" + "".join(link(label, d.get(key) == value, **{key: value}) for value, label in options if value not in RETIRED or d.get(key) == value) + "</nav>")
    out = ["<div class=segs>", choices("mode", [("live", "Live"), ("paper", "Paper")], "Mode"),
           choices("strategy", [(None, "All strategies"), ("A", "Strategy A"), ("B", "Strategy B"), ("C", "Strategy C")], "Strategy"),
           choices("variant", [(None, "All pickers"), *PICKERS.items()], "Picker"), "</div>",
           f"<p class=dim>Spec version: {e(d.get('version') or 'all')}</p>" if d.get("version") is not None else "", "<div class=tiles>"]
    out.extend(f"<div class=tile><b>{e(value)}</b><span>{e(label)}</span></div>" for value,label in tiles)
    out.append("</div><div class=card>The watchlist was tracked but never bet. It would have made " + e(money(d['watchlist_pnl'])) + " (" + e(len(d['watchlist'])) + " parlays).</div>")
    out.append("<div class=sec-h><h2>Profit over time</h2>" + choices("range", [("7d", "7 days"), ("30d", "30 days"), ("all", "All")], "Time range") + "</div>")
    now=now or datetime.now(timezone.utc)
    span=d.get('range','all');cutoff=now-timedelta(days=7 if span=='7d' else 30) if span in ('7d','30d') else None
    points=[point for point in d.get('equity',[]) if cutoff is None or _time(point['at'])>=cutoff]
    out.append(_cumulative_chart([point['cumulative'] for point in points],points))
    if d.get("mode")=="live":
        manual=d.get("manual_bets",[])
        out.append("<h2>Manual bets</h2>")
        if not manual:out.append("<p>No manual bets yet.</p>")
        for bet in manual:
            out.append(f"<div class=card>#{int(bet['id'])} · {e(str(bet.get('outcome') or bet.get('status')))} · stake ${float(bet.get('cost_usd') or bet['stake']):.2f} · P&amp;L {e(money(bet['pnl_usd']) if bet.get('pnl_usd') is not None else '—')}</div>")
    out.append("<h2>Profit by day</h2>" + _daily_chart(d["daily"]))
    out.append("<details class=fold data-key=detail><summary>More detail: prop grades, strategies and breakdowns</summary><div>")
    out.append(f"<h2>Expected vs actual</h2><div class=card>Expected profit {e(money(d['expected_profit']))} · "
               f"Actual realized P&amp;L {e(money(d['pnl']))} <span class=dim>(settled bets)</span></div>")
    if d.get("tracked_rejected"):
        tracked = d["tracked_rejected"]
        won = sum(r["outcome"] == "WON" for r in tracked)
        out.append(f"<h2>Tracked rejected picks</h2><div class=card>{len(tracked)} settled · {won} won · "
                   f"{len(tracked)-won} lost. These were not traded and are excluded from P&amp;L.</div>")
    out.append("<h2>Prop grades against the market price</h2><p>These count props inside parlays only. Some results from before Dec 29 are still marked wrong because of a date mistake: 491 of 4,064 saved props show a hit as a miss or the other way round. They have not been corrected yet.</p>")
    out.append('<p class=dim>The bar is how often it hit. The white mark is what the market price implied.</p>')
    out.extend(_compare(row['tier'].capitalize(), row['n'], row['hit_rate'], row['market']) for row in d['tier_calibration'])
    if not d['tier_calibration']:out.append('<p>No settled data yet.</p>')
    blocks=d.get('top2_block_calibration')
    if blocks is not None:
        out.append(f"<div class=card>Top-two stat blocks settled: {blocks['n']} · would have hit: {blocks['hits']}</div>")
    out.append("<h2>Results by strategy</h2>")
    for row in d.get("strategy_results",[]):
        roi="—" if row["roi"] is None else f"{row['roi']:.1%}"
        brier="—" if row["brier"] is None else f"{row['brier']:.3f}"
        out.append(f"<div class=card>Strategy {e(row['strategy'])} · settled {row['settled']} · ROI {e(roi)} · Brier {e(brier)}</div>")
    out.append("<h2>Strategies against the market price</h2>")
    out.extend(_compare(f"{row['strategy'] or 'Legacy'} · {PICKERS.get(row['variant'] or 'single', 'Older')}", row['n'], row['hit_rate'], row['market']) for row in d['strategy_calibration'])
    if not d['strategy_calibration']:out.append('<p>No settled data yet.</p>')
    out.append("<h2>Breakdowns</h2>")
    for kind,title in [('strategy','Strategy and picker'),('legs','Leg count'),('tier','Leg tier'),('stat','Stat type')]:
        out.append(f"<h3>{e(title)}</h3>")
        entries=d.get('breakdowns',{}).get(kind,[])
        if not entries:out.append('<p>No settled data yet.</p>')
        for row in entries:
            if kind in ('tier','stat'):
                out.append(_compare(row['label'], row['n'], row['wins']/row['n'] if row['n'] else 0, row['market']))
                continue
            else:
                text=f"{row['label']} · n={row['n']} · wins {row['wins']} · P&L {money(row['pnl'])}"
            out.append('<div class=card>'+e(text)+'</div>')
    if not d['settled']:
        out.append('<p>No settled '+e(mode)+' bets yet.</p>')
    out.append("</div></details>")
    out.append("<h2>Every bet</h2><div class=scroll><table style='min-width:760px'>"
               "<thead><tr><th>Date (ET)</th><th>Legs</th><th>Stake</th><th>Price</th><th>Payout</th><th>P&amp;L</th><th>Outcome</th><th>Run</th></tr></thead><tbody>")
    for p in d["open"] + list(reversed(d["settled"])):
        opened = p["status"] in OPEN
        stamp = p["settled_at"] if not opened else (p["approved_at"] or p["updated_at"] or p["created_at"])
        dt = _time(stamp)
        date = dt.astimezone(ET).strftime("%Y-%m-%d %I:%M %p") if dt.year > 1 else "—"
        leg_lines=[]
        for leg in p['legs']:
            if p.get('variant') in ('rules','extra'):
                value=leg.get('settlement');value=value if leg.get('side')!='SIDE_SELL' or value is None else 1-value
                leg_lines.append(e(str(leg.get('title') or '')+('' if value is None else ' · hit' if value>=.999 else ' · missed' if value<=.001 else f' · paid {value:.0%}')))
                continue
            text=(leg.get('player') or leg.get('title') or leg.get('market_slug') or '')+' · '+(leg.get('stat') or ('Moneyline' if leg.get('kind')=='moneyline' else 'Prop'))
            if not opened:
                status,detail=leg_result(leg)
                if leg.get('kind')=='moneyline':detail=final_score(leg,scores or {}) or 'Final score unavailable'
                text+=' · '+status+(' · '+detail if detail else ' · result unavailable')
            leg_lines.append(e(text))
        legs='<br>'.join(leg_lines)
        val = lambda key, fmt: "—" if _number(p.get(key)) is None else fmt.format(_number(p[key]))
        run = f"<a href='/run/{int(p['existing_run_id'])}'>Decision</a>" if p.get("existing_run_id") is not None else "—"
        out.append(f"<tr><td>{e(date)}</td><td>{legs}</td><td>{e(val('cost_usd', '${:.2f}'))}</td>"
                   f"<td>{e(val('fill_price', '{:.3f}'))}</td><td>{e(val('payout_usd', '${:.2f}'))}</td>"
                   f"<td>{e(money(_number(p['pnl_usd'])) if _number(p.get('pnl_usd')) is not None else '—')}</td><td>{'OPEN' if opened else e(p['outcome'])}</td><td>{run}</td></tr>")
    if not d["open"] and not d["settled"]:
        out.append("<tr><td colspan='8'>No bets in this mode.</td></tr>")
    out.append("</tbody></table></div>")
    return "".join(out)
