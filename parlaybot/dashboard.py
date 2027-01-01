"""Read-only web dashboard: picks, legs, status, results, calibration.

  python -m parlaybot dashboard          (port DASHBOARD_PORT, default 8095)

* Opens the SQLite file READ-ONLY. There are no buttons: approving still
  happens only in Telegram, so a leaked dashboard password can't move money.
* HTTP Basic auth (DASHBOARD_USER / DASHBOARD_PASSWORD). Refuses to start
  without a password. Plain HTTP sends that password unencrypted, so use a
  unique password you don't use anywhere else.
* DASHBOARD_LOGIN=off removes the login. That only starts on a localhost
  address, for a dashboard opened through an SSH tunnel.
* No dependencies beyond the standard library.
"""

from __future__ import annotations

import base64
import gzip
import contextvars
import secrets
import hmac
import html
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from urllib.parse import parse_qs, urlsplit

from .config import Config
from .links import event_url
from .performance import BalanceCache, gather_performance, render_performance
from .picker import _extract_json
from .risk import et_day_start_utc
from .settle import report
from .dashboard_schedule import ScheduleCache, ScoreCache
from .dashboard_shell import CSS, INTRO, PICKERS, document, subnav
from .dashboard_today import PAGE_SIZE, render_today, gather_parlays, recent_parlays, render_parlays

ET = ZoneInfo("America/New_York")

_HEADER = contextvars.ContextVar("dashboard_header", default={})

STATUS_TONE = {
    "PENDING": "warn", "APPROVED": "warn", "EXECUTING": "warn",
    "FILLED": "info", "SETTLED": "ok", "UNKNOWN": "bad", "FAILED": "bad",
    "NO_FILL": "mute", "DECLINED": "mute", "EXPIRED": "mute", "PRICER_REJECTED": "mute", "WATCHLIST": "warn",
}



def _ro_connect(path) -> sqlite3.Connection | None:
    if not os.path.exists(path):
        return None
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _et(iso: str | None) -> str:
    if not iso:
        return "—"
    try:
        return datetime.fromisoformat(iso).astimezone(ET).strftime("%b %-d %-I:%M %p")
    except ValueError:
        return iso


def _money(v) -> str:
    v = v or 0
    return f"{'+' if v >= 0 else '-'}${abs(v):.2f}"


def _f(v, fmt="{:.2f}", none="—"):
    return none if v is None else fmt.format(v)


def gather(cfg: Config, conn: sqlite3.Connection | None, limit: int = 60) -> dict:
    data = {
        "mode": "LIVE" if cfg.live_trading else "PAPER",
        "killed": cfg.killed,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "parlays": [], "counts": {}, "today_stake": 0.0, "open": 0,
        "settled": [], "rules": [], "latest_slate_report": None, "report": "No database yet. It appears after the first slate runs.",
    }
    reports = sorted((cfg.base_dir / 'data' / 'reports').glob('20*.md'), reverse=True)
    if reports:
        try:
            data['latest_slate_report'] = {'name': reports[0].name, 'text': reports[0].read_text()}
        except (OSError, UnicodeDecodeError):
            pass
    if conn is None:
        return data
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rules'").fetchone():
        data["rules"] = [dict(r) for r in conn.execute("SELECT id,text FROM rules WHERE active=1 ORDER BY id")]
    day0 = et_day_start_utc(datetime.now(timezone.utc))
    data["counts"] = {r[0]: r[1] for r in conn.execute(
        "SELECT status, COUNT(*) FROM parlays GROUP BY status")}
    data["today_stake"] = conn.execute(
        "SELECT COALESCE(SUM(COALESCE(cost_usd, stake_usd)),0) FROM parlays WHERE approved_at >= ? "
        "AND status IN ('APPROVED','EXECUTING','FILLED','SETTLED','UNKNOWN')", (day0,)).fetchone()[0]
    data["open"] = conn.execute(
        "SELECT COUNT(*) FROM parlays WHERE status IN ('APPROVED','EXECUTING','FILLED','UNKNOWN')"
    ).fetchone()[0]
    data["settled"] = [dict(r) for r in conn.execute(
        "SELECT mode, COUNT(*) n, SUM(outcome='WON') won, SUM(cost_usd) cost, SUM(pnl_usd) pnl "
        "FROM parlays WHERE status='SETTLED' GROUP BY mode")]
    rows = conn.execute("SELECT * FROM parlays ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    legs = {}
    if rows:
        ids = [r["id"] for r in rows]
        marks = ",".join("?" for _ in ids)
        for l in conn.execute(f"SELECT * FROM legs WHERE parlay_id IN ({marks}) ORDER BY parlay_id, idx", ids):
            legs.setdefault(l["parlay_id"], []).append(dict(l))
    data["parlays"] = [{**dict(r), "legs": legs.get(r["id"], [])} for r in rows]
    data["report"] = report(SimpleNamespace(conn=conn))
    from .dashboard_today import gather_today
    data.update(gather_today(conn))
    return data


def render(d: dict) -> str:
    return render_today(d, CSS, _HEADER.get())


def _page(title, body, refresh=False, heading=True, menu=None):
    """One inner page; `refresh` is True for "still loading, try again soon" or a number of seconds."""
    intro = f"<p class=intro>{html.escape(INTRO[title])}</p>" if title in INTRO else ""
    top = f"<h1>{html.escape(title)}</h1>{subnav(menu or title)}{intro}" if heading else ""
    return document(title, f"<main class=legacy>{top}{body}</main>", _HEADER.get(), menu or title,
                    refresh=5 if refresh is True else int(refresh or 0))


def _json(value, default):
    try:
        return json.loads(value) if value else default
    except (TypeError, ValueError):
        return default


def render_runs(conn):
    e = html.escape
    if conn is None:
        return _page("Run history", "<p>No database yet.</p>")
    rows = conn.execute("SELECT r.*, COUNT(p.id) proposals, SUM(p.tg_message_id IS NOT NULL) sent "
                        "FROM runs r LEFT JOIN parlays p ON p.run_id=r.id GROUP BY r.id ORDER BY r.id DESC")
    out = []
    has_inputs = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_inputs'").fetchone()
    for r in rows:
        count = int(r['proposals'])
        if has_inputs:
            saved = conn.execute("SELECT picker_raw FROM run_inputs WHERE run_id=?", (r['id'],)).fetchone()
            try:
                parsed = _extract_json(saved[0]) if saved and saved[0] else {}
            except (TypeError, ValueError):
                parsed = {}
            if isinstance(parsed, dict) and isinstance(parsed.get('parlays'), list):
                count = len(parsed['parlays'])
        strategy = r['strategy'] if 'strategy' in r.keys() else None
        usage_label = 'Usage not recorded'
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='llm_usage'").fetchone():
            usage = conn.execute("SELECT COUNT(*), SUM(prompt_tokens+completion_tokens), SUM(estimated_usd), SUM(CASE WHEN prompt_tokens IS NULL OR completion_tokens IS NULL OR estimated_usd IS NULL THEN 1 ELSE 0 END) FROM llm_usage WHERE run_id=?",(r['id'],)).fetchone()
            if usage[0]:
                usage_label = f"{usage[1] or 0:,} known tokens · ${usage[2] or 0:.4f} estimated peak price" + (' · incomplete usage' if usage[3] else '')
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='llm_reasoning_usage'").fetchone():
            reason = conn.execute("SELECT SUM(z.reasoning_tokens) FROM llm_reasoning_usage z JOIN llm_usage u ON u.id=z.usage_id WHERE u.run_id=?",(r['id'],)).fetchone()[0]
            if reason is not None:
                usage_label += f" · {reason:,} reasoning tokens"
        picker = str(r['variant'] or 'single') if 'variant' in r.keys() else 'single'
        made = f"{count} proposals<br><span class=dim>{int(r['sent'] or 0)} sent to Telegram</span>"
        if picker in ('rules', 'extra'):
            usage_label, made = 'None: made by rules', f"{count} pick{'s' if count != 1 else ''}"
        out.append(f"<tr><td><a href='/run/{int(r['id'])}'>{e(_et(r['created_at']))}</a><br><span class=dim>Run #{int(r['id'])}</span></td>"
                   f"<td>{e(str(strategy or 'Older version'))}</td><td>{PICKERS.get(picker, 'Single AI')}</td>"
                   f"<td>{e(str(r['notes'] or 'Games not recorded'))}</td><td class=keep>{made}</td>"
                   f"<td class=dim>{e(usage_label)}</td></tr>")
    out = ["<div class=scroll><table><thead><tr><th>When (ET)</th><th>Strategy</th><th>Picker</th><th>Games</th><th>Parlays</th><th>AI use</th></tr></thead><tbody>"
           + "".join(out) + "</tbody></table></div>"] if out else ["<p>The picker has not run yet.</p>"]
    table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prop_availability'").fetchone()
    out.append("<details class=fold data-key=props><summary>When player props first appeared</summary><p>First observed by the hourly logger; actual publication may have been earlier. Times are Eastern.</p>")
    if table:
        observations = conn.execute("SELECT event_slug, game, tip_time, MIN(CASE WHEN prop_count > 0 THEN observed_at END) first_seen, "
                                    "MAX(observed_at) last_seen FROM prop_availability GROUP BY event_slug, tip_time ORDER BY tip_time DESC").fetchall()
        for obs in observations:
            first = obs['first_seen']
            if first:
                try:
                    seen = datetime.fromisoformat(first.replace('Z', '+00:00'))
                    tip = datetime.fromisoformat(obs['tip_time'].replace('Z', '+00:00'))
                    minutes = round((tip - seen).total_seconds() / 60)
                    relative = f"{abs(minutes)} minutes {'before' if minutes >= 0 else 'after'} tip"
                    text = f"first observed {e(_et(first))} ET ({relative})"
                except (TypeError, ValueError):
                    text = "first observation time unavailable"
            else:
                text = "No player props observed yet (or details unavailable)"
            out.append(f"<div class=card>{e(str(obs['game']))} · tip {e(_et(obs['tip_time']))} ET · {text}</div>")
        if not observations:
            out.append("<p>No availability observations yet.</p>")
    else:
        out.append("<p>No availability observations yet.</p>")
    return _page("Run history", "".join(out) + "</details>")


def render_leg_board(conn, today=None, cfg=None, params=None):
    """The prop board. With `cfg` it opens on tonight's props; the bot's own graded props follow, under their date."""
    if cfg is None:
        return _page("Prop board", graded_props(conn, today))
    from .prop_board import gather_board, render_board
    first = lambda key: (params or {}).get(key, [""])[0]
    page = first("page")
    out = "<div id=props data-live>" + render_board(gather_board(cfg), first("game"), first("stat"), first("price"),
                                                    max(1, int(page)) if page.isdecimal() and len(page) < 5 else 1) + "</div>"
    if conn is not None and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='leg_board_snapshots'").fetchone():
        saved = conn.execute("SELECT slate_date FROM leg_board_snapshots ORDER BY id DESC LIMIT 1").fetchone()
        if saved:
            day = datetime.fromisoformat(saved[0]).strftime("%b %-d, %Y")
            out += (f"<details class=fold data-key=graded{' open' if saved[0] == datetime.now(ET).date().isoformat() else ''}><summary>The bot’s own graded props · {html.escape(day)}</summary>"
                    "<div><p>The parlay picker grades props with ESPN stats before it builds a parlay. Purple is its strictest grade, then green, then yellow. "
                    f"It last did this on {html.escape(day)}.</p>{graded_props(conn, saved[0])}</div></details>")
    return _page("Prop board", out, refresh=300)


def graded_props(conn, today=None):
    e = lambda value: html.escape(str(value if value is not None else "—"))
    if conn is None:
        return "<p>No database yet.</p>"
    today = today or datetime.now(ET).date().isoformat()
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='leg_board_snapshots'").fetchone()
    rows = conn.execute("SELECT details FROM leg_board_snapshots WHERE slate_date=? AND batch_id = "
                        "(SELECT batch_id FROM leg_board_snapshots WHERE slate_date=? ORDER BY id DESC LIMIT 1)",
                        (today,today)).fetchall() if exists else []
    entries = []
    for row in rows:
        item = _json(row['details'], {})
        if item.get('color') not in ('PURPLE','GREEN', 'YELLOW'):
            continue
        candidate, m = item.get('candidate') or {}, item.get('measurements') or {}
        entries.append(({'PURPLE':0,'GREEN':1,'YELLOW':2}[item['color']], candidate, m, item.get('color_reason') or ''))
    entries.sort(key=lambda x: (x[0], not (.70 <= (x[1].get('price') or 0) <= .88), -(x[2].get('cushion') or 0), str(x[1].get('player') or '')))
    out = ["<div class=scroll><table><thead><tr><th>Color / reason</th><th>Game</th><th>Player</th><th>Team</th><th>Stat</th><th>Line</th><th>Price</th><th>L10</th><th>L15 / available</th><th>Median</th><th>Cushion</th><th>Minutes</th><th>Position</th><th>CV</th><th>Top two stats</th></tr></thead><tbody>"]
    for tier, c, m, reason in entries:
        cushion = m.get('cushion')
        cushion = f"{cushion:.1%}" if isinstance(cushion, (int,float)) else None
        price,cv=(f'{v:.2f}' if isinstance(v,(int,float)) else v for v in (c.get('price'),m.get('cv')))
        vals = [('PURPLE','GREEN','YELLOW')[tier], reason, c.get('game'), c.get('player'), c.get('team'), c.get('stat'), c.get('line'), price, m.get('hits_l10'), f"{m.get('hits_l15', '—')}/{m.get('games_l15', '—')}", m.get('median'), cushion, m.get('median_minutes_l5'), c.get('position'), cv, ', '.join(m.get('top_two') or [])]
        badge=('prem','green','yellow')[tier];color=('var(--premium)','var(--good)','var(--warn)')[tier]
        out.append('<tr><td><span class="badge '+badge+'"><span class="tier-dot" style="background:'+color+'"></span>'+e(vals[0])+'</span>'+(' '+e(vals[1]) if vals[1] else '')+'</td>' + ''.join('<td class=keep>' + e(v) + '</td>' for v in vals[2:]) + '</tr>')
    out.append('</tbody></table></div>')
    if not entries:
        out.append('<p>No green or yellow legs recorded that day.</p>')
    has_filters=conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='strategy_leg_filters'").fetchone()
    under=conn.execute("SELECT details FROM strategy_leg_filters WHERE strategy='D' AND run_id=(SELECT MAX(f.run_id) FROM strategy_leg_filters f JOIN runs r ON r.id=f.run_id WHERE f.strategy='D' AND r.slate_date=?) ORDER BY id",(today,)).fetchall() if has_filters else []
    if under:
        out.append("<h2>Role-player unders</h2><div class=scroll><table><thead><tr><th>Player</th><th>Under L10/L15</th><th>L10 max</th><th>Line</th><th>Price</th><th>Minutes median</th><th>Result</th></tr></thead><tbody>")
        for row in under:
            report=_json(row["details"],{});c=report.get("candidate") or {};m=report.get("measurements") or {}
            failures=", ".join(k for k,v in (report.get("checks") or {}).items() if not v)
            vals=(c.get("player"),str(m.get("under_l10","—"))+"/10 · "+str(m.get("under_l15","—"))+"/15",
                  m.get("l10_max"),m.get("line"),m.get("price"),m.get("minutes_median"),"PASS" if report.get("passed") else failures)
            out.append("<tr>"+"".join("<td>"+e(v)+"</td>" for v in vals)+"</tr>")
        out.append("</tbody></table></div>")
    return ''.join(out)


def render_agents(base, conn=None):
    from .dashboard_explain import agents_body
    return _page('AI agents', agents_body(base, conn))


def render_run(conn, run_id):
    e = lambda value: html.escape(str(value if value is not None else "—"), quote=True)
    if conn is None:
        return None
    run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if run is None:
        return None
    table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_inputs'").fetchone()
    inp = conn.execute("SELECT * FROM run_inputs WHERE run_id=?", (run_id,)).fetchone() if table else None
    has_verdicts = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_verdicts'").fetchone()
    verdicts = {v['proposal_index']: dict(v) for v in conn.execute(
        "SELECT * FROM run_verdicts WHERE run_id=?", (run_id,))} if has_verdicts else {}
    parlays = [dict(r) for r in conn.execute("SELECT * FROM parlays WHERE run_id=? ORDER BY id", (run_id,))]
    for p in parlays:
        p["legs"] = [dict(x) for x in conn.execute("SELECT * FROM legs WHERE parlay_id=? ORDER BY idx", (p["id"],))]
    out = [f"<p>{e(_et(run['created_at']))} ET · {e(run['mode'])} · {e(run['notes'])}</p>"]
    evaluated = {}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='evaluated_legs'").fetchone():
        graded = {tuple(row) for row in conn.execute("SELECT event_slug,market_slug,side FROM strategy_leg_filters WHERE run_id=?",(run_id,))} if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='strategy_leg_filters'").fetchone() else set()
        # One pass over each table: matching them inside the query took minutes on the live data.
        for row in conn.execute("SELECT event_slug,market_slug,side,actual,margin FROM evaluated_legs WHERE settled_at IS NOT NULL ORDER BY id") if graded else ():
            if tuple(row)[:3] in graded:
                evaluated[row['market_slug'],row['side']] = dict(row)
    has_filters = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='strategy_leg_filters'").fetchone()
    if has_filters:
        filters = conn.execute("SELECT * FROM strategy_leg_filters WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
        if filters:
            out.append("<h2>Candidate objective filters</h2>")
            for f in filters:
                out.append(f"<div class=card>{e(f['market_slug'])} · {e(f['side'])} · "
                           f"{'PASS' if f['passed'] else 'FAIL'}<pre>{e(json.dumps(_json(f['details'], {}), indent=2))}</pre></div>")
    if not inp:
        out.append("<p>Detailed inputs were not recorded for this earlier run.</p>")
    else:
        catalog = _json(inp["catalog"], [])
        research = _json(inp["research"], {})
        by_id = {c.get("id"): c for c in catalog if isinstance(c, dict)}
        out.append("<h2>Games and candidates</h2>")
        last_game = None
        for c in catalog:
            if not isinstance(c, dict):
                continue
            if c.get("game") != last_game:
                last_game = c.get("game")
                out.append(f"<h3>{e(last_game)}</h3>")
            url = event_url(c.get("event_slug"))
            link = f' · <a href="{e(url)}" rel="noopener noreferrer">Open on Polymarket</a>' if url else ""
            ev=evaluated.get((c.get('market_slug'),c.get('side')))
            margin = f" · actual {e(ev['actual'])} · margin {e(ev['margin'])}" if ev and ev['actual'] is not None else ""
            out.append(f"<div class=card>{e(c.get('id'))} · {e(c.get('title'))} · player {e(c.get('player'))} · "
                       f"stat {e(c.get('stat'))} · line {e(c.get('line'))} · side {e(c.get('side'))} "
                       f"{e(c.get('outcome'))} · price {e(c.get('price'))}{margin}{link}</div>")
        out.append("<h2>Research by game</h2>")
        for r in research.values() if isinstance(research, dict) else []:
            if isinstance(r, dict):
                out.append(f"<h3>{e(r.get('game'))}</h3><pre>{e(r.get('text'))}</pre>")
        try:
            raw = _extract_json(inp["picker_raw"]) if inp["picker_raw"] else {}
        except (TypeError, ValueError):
            raw = {}
        proposals = raw.get("parlays", []) if isinstance(raw, dict) else []
        out.append("<h2>Picker proposals</h2>")
        if not proposals:
            out.append("<p>No parsed proposals recorded.</p>")
        for n, proposal in enumerate(proposals, 1):
            if not isinstance(proposal, dict):
                continue
            out.append(f"<div class=card><b>Proposal {n}</b> · model joint {e(proposal.get('p_joint'))}<ul>")
            keys = []
            for leg in proposal.get("legs") or []:
                if not isinstance(leg, dict):
                    continue
                c = by_id.get(leg.get("id"), {})
                if c:
                    keys.append((c.get("market_slug"), c.get("side")))
                out.append(f"<li>{e(leg.get('id'))}: {e(c.get('title'))} · model p {e(leg.get('p'))} · "
                           f"why: {e(leg.get('why'))}</li>")
            out.append("</ul>")
            match = next((p for p in parlays if keys and sorted(keys) ==
                          sorted((l['market_slug'], l['side']) for l in p['legs'])), None)
            decision = verdicts.get(n - 1)
            if decision:
                detail = _json(decision.get('details'), {})
                if not isinstance(detail, dict):
                    detail = {}
                out.append(f"<p>Verdict {'PASS' if decision['passed'] else 'FAIL'} · stage {e(decision['stage'])} · "
                           f"model p {e(proposal.get('p_joint'))} · market p {e(detail.get('market_p_indep'))} · "
                           f"p used {e(detail.get('p_used'))} · limit {e(detail.get('limit_price'))} · "
                           f"edge {e(detail.get('edge_est'))} · reason {e(decision['reason'])}</p>")
                indicative, estimated_fee = detail.get('indicative_price'), detail.get('fee_est')
                if isinstance(indicative,(int,float)):
                    out.append(f"<p>Needs to hit {e(f'{(indicative+(estimated_fee or 0)):.1%}')} to profit · "
                               f"picker says {e(proposal.get('p_joint'))}</p>")
            elif match:
                verdict = "FAIL" if match["status"] == "PRICER_REJECTED" else "PASS"
                out.append(f"<p>Verdict {verdict} · model p {e(match['model_p_joint'])} · market p "
                           f"{e(match['market_p_indep'])} · p used {e(match['p_used'])} · limit "
                           f"{e(match['limit_price'])} · edge {e(match['edge_est'])} · "
                           f"reason {e(match['status_reason'] or 'No rejection recorded')}</p>")
                if match.get('indicative_price') is not None:
                    needed = match['indicative_price'] + (match.get('fee_est') or 0)
                    out.append(f"<p>Needs to hit {e(f'{needed:.1%}')} to profit · picker says {e(proposal.get('p_joint'))}</p>")
            else:
                out.append("<p>Pricing verdict not recorded (proposal may have been invalid or a duplicate).</p>")
            out.append(f"<p>Rationale: {e(proposal.get('rationale'))} · Risks: {e(proposal.get('risks'))}</p></div>")
        out.append(f"<h2>Rules used</h2><pre>{e(json.dumps(_json(inp['rules'], []), indent=2))}</pre>")
    if parlays:
        out.append("<h2>Recorded parlays</h2>")
        for p in parlays:
            out.append(f"<div class=card>#{int(p['id'])} · {e(p['status'])} · {e(p['status_reason'])} · "
                       f"model {e(p['model_p_joint'])} · market {e(p['market_p_indep'])} · "
                       f"used {e(p['p_used'])} · limit {e(p['limit_price'])} · edge {e(p['edge_est'])}<ul>")
            needed = p.get("needs_to_hit")
            if needed is None and p.get("indicative_price") is not None:
                needed = p['indicative_price'] + (p.get('fee_est') or 0)
            if needed is not None:
                need_pct = f"{needed:.1%}"
                model_pct = f"{p['model_p_joint']:.1%}" if p['model_p_joint'] is not None else "—"
                out.append(f"<li>Needs to hit {e(need_pct)} to profit · picker says {e(model_pct)}</li>")
            for leg in p['legs']:
                url = event_url(leg.get('event_slug'))
                link = f' · <a href="{e(url)}" rel="noopener noreferrer">Open on Polymarket</a>' if url else ""
                margin = f" · actual {e(leg['actual_stat'])} · margin {e(leg['stat_margin'])}" if leg.get('actual_stat') is not None else ""
                out.append(f"<li>{e(leg.get('title') or leg.get('market_slug'))} · {e(leg.get('side'))} · "
                           f"model p {e(leg.get('model_p'))} · market {e(leg.get('market_price'))}{margin}{link}</li>")
            out.append("</ul></div>")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_outputs'").fetchone():
        agents=conn.execute("SELECT agent,attempt,file_hash,raw,error FROM agent_outputs WHERE run_id=? ORDER BY id",(run_id,)).fetchall()
        if agents:
            parsed = {}
            for agent in agents:
                if agent['attempt'] and not agent['error'] and agent['raw']:
                    parsed[agent['agent']] = _json(agent['raw'], {})
            for pick in parlays:
                pid = pick.get('council_id')
                if not pid:
                    continue
                builder = next((p for p in parsed.get('parlay_builder',{}).get('parlays',[]) if p.get('parlay_id') == pid), {})
                ids = set(builder.get('legs') or [])
                bundle = {'builder':builder,
                          'scout_grades':{name:[grade for grade in parsed.get(name,{}).get('legs',[]) if grade.get('leg_id') in ids] for name in ('stats_scout','lineup_scout','matchup_scout','offense_scout')},
                          'skeptic':next((v for v in parsed.get('skeptic',{}).get('reviews',[]) if v.get('parlay_id')==pid),{}),
                          'judge':next((v for v in parsed.get('judge',{}).get('picks',[]) if v.get('parlay_id')==pid),{})}
                out.append('<h2>Council reasoning for pick #'+e(str(pick['id']))+'</h2><pre>'+e(json.dumps(bundle,indent=2,ensure_ascii=False))+'</pre>')
            out.append("<h2>Council agent outputs</h2>")
            for agent in agents:
                out.append("<div class=card><b>"+e(str(agent['agent']))+"</b> · attempt "+e(str(agent['attempt']))+" · SHA-256 "+e(str(agent['file_hash']))+"<pre>"+e(str(agent['raw'] or agent['error'] or ''))+"</pre></div>")
    return _page(f"Run #{run_id}", "".join(out))


def _score_dates(parlays):
    found=set()
    for p in parlays:
        if p.get('status')!='SETTLED' and p.get('outcome') not in ('WON','LOST','VOID'):
            continue
        for leg in p.get('legs',[]):
            if leg.get('kind')!='moneyline':
                continue
            match=re.search(r'nba-[a-z0-9]+-[a-z0-9]+-(\d{4}-\d{2}-\d{2})',str(leg.get('event_slug') or ''),re.I)
            if match:found.add(match.group(1))
    return sorted(found)


def make_handler(cfg: Config, user: str, password: str | None):
    """`password` None means no login; only serve() may choose that, on a localhost address."""
    expected = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    balances = BalanceCache()
    schedule = ScheduleCache(cache_path=cfg.base_dir / "data" / "dashboard-schedule-cache.json")
    scores = ScoreCache()
    csrf = secrets.token_urlsafe(32)
    from .daily_picks import Button
    button = Button(cfg)
    from .manual_betting import ManualBets
    from .pm_client import PolymarketUS
    from .telegram import Telegram
    import threading
    manual=ManualBets(cfg,PolymarketUS(cfg.pm_key_id,cfg.pm_secret_key,cfg.pm_api_base,cfg.pm_gateway_base),
                      Telegram(cfg.telegram_bot_token,cfg.telegram_chat_id,cfg.telegram_allowed_user_ids))
    manual_lock=threading.RLock()

    def manual_connection_is_local(address):
        import ipaddress
        try:
            ip=ipaddress.ip_address(address)
            if getattr(ip,"ipv4_mapped",None) is not None:ip=ip.ipv4_mapped
            return ip.is_loopback or (ip.version==4 and ip in ipaddress.ip_network("100.64.0.0/10"))
        except ValueError:
            return False

    class Handler(BaseHTTPRequestHandler):
        server_version = "parlaybot"
        sys_version = ""

        def log_message(self, fmt, *args):  # no request logs (could include auth headers in errors)
            return

        def _authed(self) -> bool:
            if password is None:
                # Without a login, another website could point its own name at this address and read the pages.
                return local_name(self.headers.get("Host", ""))
            got = self.headers.get("Authorization", "")
            return hmac.compare_digest(got.encode(), expected.encode())

        def _send(self, code: int, body: str, ctype: str):
            b = body.encode()
            self.send_response(code)
            if len(b) > 2000 and 'gzip' in self.headers.get("Accept-Encoding", ""):
                b = gzip.compress(b, 5)     # the page often travels through an SSH tunnel
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if not self._authed():
                if password is None:
                    return self._send(403, "Open this dashboard at localhost.", "text/plain")
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="parlaybot"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            _HEADER.set({"mode": "LIVE" if cfg.live_trading else "PAPER", "stake": cfg.stake_usd})
            request_url = urlsplit(self.path)
            path = request_url.path
            run_match = re.fullmatch(r"/run/([0-9]+)", path)
            bet_match = re.fullmatch(r"/parlays/([0-9]+)/bet", path)
            strategy_match = re.fullmatch(r"/strategies/([abc])", path)
            if bet_match and not manual_connection_is_local(self.client_address[0]):
                return self._send(403,"Manual betting requires Tailscale or an SSH tunnel.","text/plain")
            if path == "/lines":
                from .lines_page import lines_body
                return self._send(200, _page("Lines", lines_body(cfg, parse_qs(request_url.query)), refresh=60, heading=False), "text/html; charset=utf-8")
            if path == "/player":
                from .player_page import render_player
                from .prop_board import gather_board
                query = parse_qs(request_url.query)
                title, body = render_player(cfg, gather_board(cfg), query.get("name", [""])[0][:80], query.get("stat", [""])[0])
                return self._send(200, _page(title, body, menu="Players"), "text/html; charset=utf-8")
            if path == "/light-purple":
                from .light_purple_page import render_light_purple
                return self._send(200, _page("Light purple", render_light_purple(cfg.base_dir)), "text/html; charset=utf-8")
            if path not in ("/", "/api/parlays", "/healthz", "/runs", "/performance", "/strategies", "/leg-board", "/agents", "/parlays", "/purple-test") and not run_match and not bet_match and not strategy_match:
                return self._send(404, "not found", "text/plain")
            if path == "/healthz":
                return self._send(200, "ok", "text/plain")
            conn = _ro_connect(cfg.db_path)
            try:
                if bet_match:
                    return self._send_bet_page(int(bet_match.group(1)),conn)
                if strategy_match:
                    from .daily_picks import injuries_as_of
                    from .strategy_page import render_strategy
                    code = strategy_match.group(1).upper()
                    title, body, seconds = render_strategy(conn, code, csrf, button.busy(code), button.failed(code), injuries=injuries_as_of(cfg, datetime.now(timezone.utc)))
                    body = _page(title, body, refresh=seconds, heading=False, menu="Strategies")
                elif path == "/parlays":
                    params=parse_qs(request_url.query)
                    strategy=params.get('strategy',[''])[0];strategy=strategy if strategy in ('A','B','C') else ''
                    variant=params.get('variant',[''])[0];variant=variant if variant in ('rules','extra','single','council') else ''
                    status=params.get('status',[''])[0];status=status if status in ('proposed','watchlist','placed','settled','pending','won','lost','expired') else ''
                    page=params.get('page',['1'])[0];page=max(1,int(page)) if page.isdecimal() and len(page)<6 else 1
                    picks,total=gather_parlays(conn,strategy,variant,status,limit=PAGE_SIZE,page=page)
                    score_days=_score_dates(picks);score_data=scores.get(score_days)
                    body=_page('Parlays',render_parlays(picks,strategy,variant,status,score_data,total,page),refresh=any(day not in score_data for day in score_days))
                elif path == "/purple-test":
                    from .dashboard_purple import render_purple_test
                    body = _page("Purple", render_purple_test(conn))
                elif path == "/runs":
                    body = render_runs(conn)
                elif path == "/agents":
                    body = render_agents(cfg.base_dir, conn)
                elif path == "/leg-board":
                    body = render_leg_board(conn, cfg=cfg, params=parse_qs(request_url.query))
                elif path == "/strategies":
                    from .dashboard_explain import strategies_body
                    body = _page("Strategies", strategies_body(conn, cfg), refresh=300)
                elif run_match:
                    body = render_run(conn, int(run_match.group(1)))
                elif path == "/performance":
                    usual = "live" if cfg.live_trading else "paper"
                    requested = parse_qs(request_url.query).get("mode", [usual])[0]
                    mode = requested if requested in ("live", "paper") else usual
                    params = parse_qs(request_url.query)
                    strat = params.get("strategy", [""])[0]
                    strat = strat if strat in ("A", "B", "C") else None
                    version = params.get("version", [""])[0]
                    version = int(version) if version.isdecimal() else None
                    variant = params.get("variant", [""])[0]
                    variant = variant if variant in ("rules", "extra", "single", "council") else None
                    span=params.get('range',['all'])[0];span=span if span in ('7d','30d','all') else 'all'
                    performance = gather_performance(conn, mode, strat, version, variant)
                    performance['range']=span
                    balance = balances.get(cfg) if mode == "live" else None
                    score_days=_score_dates(performance['settled']);score_data=scores.get(score_days)
                    body = _page("Results", render_performance(performance, balance, score_data),refresh=any(day not in score_data for day in score_days))
                else:
                    d = gather(cfg, conn)
                    if path == "/":
                        from .dashboard_home import gather_home
                        from .dashboard_explain import gather_status
                        from .prop_board import gather_board
                        d['home'] = gather_home(cfg)
                        d['today_parlays'] = recent_parlays(conn, d.get('today_parlays', []))
                        d['props'] = gather_board(cfg)
                        d['schedule'] = schedule.get(gateway=cfg.pm_gateway_base)
                        days=__import__('parlaybot.dashboard_schedule',fromlist=['dates']).dates()
                        selected=parse_qs(request_url.query).get('date',[days[0]])[0]
                        d['selected_date']=selected if selected in days else days[0]
                        d['status'] = gather_status(cfg, conn)
                        d['scores']=scores.get(_score_dates(d.get('today_parlays',[])))
            except sqlite3.Error as ex:
                return self._send(500, f"database error: {type(ex).__name__}", "text/plain")
            finally:
                if conn:
                    conn.close()
            if path in ("/runs", "/performance", "/strategies", "/leg-board", "/agents", "/parlays", "/purple-test") or run_match or strategy_match:
                return self._send(200, body, "text/html; charset=utf-8") if body is not None else self._send(404, "not found", "text/plain")
            if path == "/api/parlays":
                return self._send(200, json.dumps(d, default=str), "application/json")
            return self._send(200, render(d), "text/html; charset=utf-8")

        def _send_bet_page(self,pid,conn=None,error=None,quote=None,result=None):
            from .manual_betting import ManualError
            own=conn is None
            if own: conn=_ro_connect(cfg.db_path)
            try:
                row=conn.execute("SELECT * FROM parlays WHERE id=?",(pid,)).fetchone() if conn else None
                if row is None:return self._send(404,"Parlay not found.","text/plain")
                legs=conn.execute("SELECT * FROM legs WHERE parlay_id=? ORDER BY idx",(pid,)).fetchall()
                esc=lambda x:html.escape(str(x),quote=True)
                body=['<p><a href="/parlays">Back to parlays</a></p><div class=card>']
                body.append('<h2>Parlay #'+str(pid)+'</h2><ul>')
                for leg in legs:body.append('<li>'+esc(leg['title'] or 'Leg unavailable')+' · '+esc(leg['side'])+'</li>')
                indicative=manual.indicative(legs)
                body.append('</ul><p>Current indicative price (leg-price estimate, not a combo quote): '+esc(f"{indicative:.3f}" if indicative is not None else "unavailable")+'</p>')
                if error:body.append('<p>'+esc(error)+'</p>')
                if result:body.append('<p>'+esc(result)+'</p>')
                if quote:
                    token,stake,payout,confirm=quote
                    body.append(f'<p>You pay up to ${stake:.2f}, you get back ${payout:.2f} if it hits ({payout/stake:.2f}x).</p>')
                    if confirm:body.append('<p>Quote changed by more than 10%. Review these numbers and confirm again.</p>')
                    body.append(f'<form method=post action="/parlays/{pid}/bet/place"><input type=hidden name=csrf value="{esc(csrf)}"><input type=hidden name=token value="{esc(token)}"><input type=hidden name=amount value="{stake:.2f}"><label>4-digit PIN <input type=password name=pin inputmode=numeric pattern="[0-9]{{4}}" maxlength=4 required autocomplete=off></label><button type=submit>'+('Confirm new quote' if confirm else 'Place bet')+'</button></form>')
                else:
                    body.append(f'<form method=post action="/parlays/{pid}/bet/quote"><input type=hidden name=csrf value="{esc(csrf)}"><label>Amount ($) <input name=amount type=number min=0.01 step=0.01 required></label><button type=submit>Get quote</button></form>')
                body.append('</div>')
                return self._send(200,_page('Use parlay',''.join(body)),'text/html; charset=utf-8')
            finally:
                if own and conn:conn.close()

        def do_POST(self):
            if not self._authed():
                if password is None:
                    return self._send(403, "Open this dashboard at localhost.", "text/plain")
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="parlaybot"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            post_path=urlsplit(self.path).path
            bet_action=re.fullmatch(r"/parlays/([0-9]+)/bet/(quote|place)",post_path)
            if bet_action and not manual_connection_is_local(self.client_address[0]):
                return self._send(403,"Manual betting requires Tailscale or an SSH tunnel.","text/plain")
            generate=re.fullmatch(r"/strategies/([abc])/generate",post_path)
            if not generate and not bet_action:
                return self._send(404, 'not found', 'text/plain')
            try:
                length=int(self.headers.get('Content-Length','0'))
            except ValueError:
                return self._send(400, 'invalid request', 'text/plain')
            if length <= 0 or length > 4096 or self.headers.get_content_type() != 'application/x-www-form-urlencoded':
                return self._send(400, 'invalid request', 'text/plain')
            params=parse_qs(self.rfile.read(length).decode('utf-8',errors='replace'))
            supplied=params.get('csrf',[''])[0]
            if not hmac.compare_digest(supplied.encode(),csrf.encode()):
                return self._send(403, 'invalid CSRF token', 'text/plain')
            if bet_action:
                from .manual_betting import words
                pid=int(bet_action.group(1))
                try:
                    with manual_lock:
                        if bet_action.group(2)=='quote':
                            token,stake,payout=manual.quote(pid,params.get('amount',[''])[0])
                            return self._send_bet_page(pid,quote=(token,stake,payout,False))
                        result=manual.place(pid,params.get('token',[''])[0],params.get('amount',[''])[0],params.get('pin',[''])[0])
                        if result.get('confirm'):
                            return self._send_bet_page(pid,quote=(result['token'],result['stake'],result['payout'],True))
                        return self._send_bet_page(pid,result=result.get('result'))
                except Exception as exc:
                    return self._send_bet_page(pid,error=words(exc))
            try:
                button.press(generate.group(1).upper())
            except OSError:
                return self._send(503, 'Unable to make picks right now', 'text/plain')
            self.send_response(303)
            self.send_header('Location',f'/strategies/{generate.group(1)}#generate')
            self.send_header('Content-Length','0')
            self.end_headers()

        do_HEAD = do_GET

    return Handler


def local_name(host_header):
    """True when a request was addressed to this machine itself, by its usual names."""
    try:
        return urlsplit("//" + host_header).hostname in ("localhost", "127.0.0.1", "::1")
    except ValueError:
        return False


def serve(cfg: Config) -> int:
    user = os.environ.get("DASHBOARD_USER", "admin")
    password = os.environ.get("DASHBOARD_PASSWORD", "")
    host = os.environ.get("DASHBOARD_HOST", "0.0.0.0")
    if os.environ.get("DASHBOARD_LOGIN", "on").strip().lower() == "off":
        if host not in ("127.0.0.1", "localhost"):
            print("DASHBOARD_LOGIN=off needs DASHBOARD_HOST=127.0.0.1. Not starting.")
            return 2
        password = None
    elif len(password) < 12:
        print("DASHBOARD_PASSWORD must be set and at least 12 characters. Not starting.")
        return 2
    port = int(os.environ.get("DASHBOARD_PORT", "8095"))
    httpd = ThreadingHTTPServer((host, port), make_handler(cfg, user, password))
    print(f"dashboard on http://{host}:{port}/ (read-only)")
    httpd.serve_forever()
    return 0
