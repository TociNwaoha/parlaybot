"""Read-only web dashboard: picks, legs, status, results, calibration.

  python -m parlaybot dashboard          (port DASHBOARD_PORT, default 8095)

* Opens the SQLite file READ-ONLY. There are no buttons: approving still
  happens only in Telegram, so a leaked dashboard password can't move money.
* HTTP Basic auth (DASHBOARD_USER / DASHBOARD_PASSWORD). Refuses to start
  without a password. Plain HTTP sends that password unencrypted, so use a
  unique password you don't use anywhere else.
* No dependencies beyond the standard library.
"""

from __future__ import annotations

import base64
import contextvars
import secrets
import subprocess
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
from .strategy_phase1 import strategies
from .picker import _extract_json
from .risk import et_day_start_utc
from .settle import report
from .dashboard_schedule import ScheduleCache, ScoreCache
from .dashboard_today import header, render_today, gather_parlays, render_parlays

ET = ZoneInfo("America/New_York")

_HEADER = contextvars.ContextVar("dashboard_header", default={})

STATUS_TONE = {
    "PENDING": "warn", "APPROVED": "warn", "EXECUTING": "warn",
    "FILLED": "info", "SETTLED": "ok", "UNKNOWN": "bad", "FAILED": "bad",
    "NO_FILL": "mute", "DECLINED": "mute", "EXPIRED": "mute", "PRICER_REJECTED": "mute", "WATCHLIST": "warn",
}

CSS = '\n/* Layout: sticky app bar → scrollable game rail (broadcast-ticker feel) → KPI strip →\n   two columns: parlays (left, primary) + best-legs board (right). Stacks on phones. */\n:root{\n  --bg:#f3f5f8; --surface:#ffffff; --surface-2:#eef1f6; --line:#dde2ea;\n  --ink:#121826; --ink-2:#4a5568; --ink-3:#7a8597;\n  --accent:#2457e6; --accent-soft:#e6ecfd;\n  --premium:#7c3aed; --premium-soft:#f0e9fe;\n  --good:#0f8a5f; --good-soft:#e3f5ed;\n  --warn:#b7791f; --warn-soft:#fbf1df;\n  --bad:#c53030; --bad-soft:#fbe7e7;\n  --live:#d6336c;\n  --f-display:"Inter Tight","Inter",system-ui,sans-serif;\n  --f-body:"Inter",system-ui,-apple-system,"Segoe UI",sans-serif;\n  --f-data:"JetBrains Mono",ui-monospace,"SFMono-Regular",Menlo,monospace;\n  --r:12px;\n}\n@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){\n  --bg:#0d1117; --surface:#151b24; --surface-2:#1c2430; --line:#2a3443;\n  --ink:#e8ecf3; --ink-2:#a9b3c3; --ink-3:#7c8799;\n  --accent:#6e93ff; --accent-soft:#1c2a4d;\n  --premium:#a78bfa; --premium-soft:#2a2045;\n  --good:#3ccf8e; --good-soft:#123326;\n  --warn:#e6b450; --warn-soft:#3a2d12;\n  --bad:#f07474; --bad-soft:#3d1a1a;\n  --live:#ff6b9a; color-scheme:dark}}\n:root[data-theme="dark"]{\n  --bg:#0d1117; --surface:#151b24; --surface-2:#1c2430; --line:#2a3443;\n  --ink:#e8ecf3; --ink-2:#a9b3c3; --ink-3:#7c8799;\n  --accent:#6e93ff; --accent-soft:#1c2a4d;\n  --premium:#a78bfa; --premium-soft:#2a2045;\n  --good:#3ccf8e; --good-soft:#123326;\n  --warn:#e6b450; --warn-soft:#3a2d12;\n  --bad:#f07474; --bad-soft:#3d1a1a;\n  --live:#ff6b9a; color-scheme:dark}\n\n*{box-sizing:border-box}\nbody{background:var(--bg);color:var(--ink);font-family:var(--f-body);font-size:14px;line-height:1.45}\n.wrap{max-width:1240px;margin:0 auto;padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px))}\n.num{font-family:var(--f-data);font-variant-numeric:tabular-nums}\na{color:var(--accent);text-decoration:none}\na:hover{text-decoration:underline}\nbutton,.btn{font:inherit;cursor:pointer}\n:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:6px}\n\n/* App bar */\nbody::before{content:"";position:fixed;inset:0 0 auto;height:env(safe-area-inset-top,0px);z-index:10;background:var(--surface)}\n.bar{position:sticky;top:env(safe-area-inset-top,0px);z-index:5;background:var(--surface);border-bottom:1px solid var(--line)}\n.bar .wrap{display:flex;align-items:center;gap:20px;min-height:60px;flex-wrap:wrap;padding-block:8px}\n.brand{display:flex;align-items:center;gap:10px;font-family:var(--f-display);font-weight:800;font-size:18px;letter-spacing:-.01em;color:var(--ink)}\n.mark{width:28px;height:28px;border-radius:8px;background:var(--ink);display:grid;place-items:center}\n.mark svg{display:block}\nnav.tabs{display:flex;gap:2px;flex-wrap:wrap}\nnav.tabs a{padding:7px 12px;border-radius:8px;color:var(--ink-2);font-weight:500}\nnav.tabs a[aria-current="page"]{background:var(--surface-2);color:var(--ink)}\nnav.tabs a:hover{text-decoration:none;color:var(--ink)}\n.bar .spacer{flex:1}\n.status{display:flex;gap:8px;align-items:center;flex-wrap:wrap}\n.chip{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:12px;font-weight:600;border:1px solid var(--line);color:var(--ink-2);background:var(--surface)}\n.chip .dot{width:7px;height:7px;border-radius:50%}\n.chip.live{color:var(--live);border-color:color-mix(in srgb,var(--live) 35%,transparent)}\n.chip.live .dot{background:var(--live);box-shadow:0 0 0 3px color-mix(in srgb,var(--live) 22%,transparent)}\n.btn-primary{background:var(--accent);color:#fff;border:0;border-radius:8px;padding:8px 14px;font-weight:600}\n.btn-primary:hover{filter:brightness(1.08)}\n\n/* Section headers */\n.sec-h{display:flex;align-items:baseline;gap:12px;margin:28px 0 12px;flex-wrap:wrap}\n.sec-h h2{font-family:var(--f-display);font-size:18px;font-weight:700;margin:0;letter-spacing:-.01em;text-wrap:balance}\n.sec-h .sub{color:var(--ink-3);font-size:13px}\n.sec-h .right{margin-left:auto}\n\n/* Game rail */\n.days{display:flex;gap:6px;overflow-x:auto;padding-bottom:4px;scrollbar-width:thin}\n.day{flex:none;border:1px solid var(--line);background:var(--surface);color:var(--ink-2);border-radius:10px;padding:8px 12px;text-align:left;min-width:92px}\n.day b{display:block;color:var(--ink);font-size:13px}\n.day span{font-size:12px}\n.day[aria-current="page"]{border-color:var(--accent);background:var(--accent-soft)}\n.day[aria-current="page"] b{color:var(--accent)}\n.rail{display:flex;gap:10px;overflow-x:auto;padding:12px 0 6px;scroll-snap-type:x proximity;scrollbar-width:thin}\n.game{flex:none;width:248px;scroll-snap-align:start;background:var(--surface);border:1px solid var(--line);border-radius:var(--r);padding:12px 14px;text-align:left;color:var(--ink);display:grid;gap:8px}\n.game[aria-pressed="true"]{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}\n.game .meta{display:flex;justify-content:space-between;font-size:12px;color:var(--ink-3)}\n.team{display:grid;grid-template-columns:auto 1fr auto;align-items:center;gap:8px}\n.tdot{width:10px;height:10px;border-radius:3px}\n.tname{font-weight:600}\n.tname small{color:var(--ink-3);font-weight:500;margin-left:4px}\n.pct{font-family:var(--f-data);font-size:13px;color:var(--ink-2)}\n.pct.fav{color:var(--ink);font-weight:600}\n.game .foot{display:flex;justify-content:space-between;align-items:center;font-size:12px;color:var(--ink-3);border-top:1px solid var(--line);padding-top:8px}\n.props-ok{color:var(--good);font-weight:600}\n.props-wait{color:var(--ink-3)}\n.tag{font-size:11px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;padding:2px 7px;border-radius:5px;background:var(--surface-2);color:var(--ink-2)}\n.tag.clash{background:var(--accent-soft);color:var(--accent)}\n.tag.blow{background:var(--warn-soft);color:var(--warn)}\n\n/* KPI strip */\n.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-top:20px}\n.kpi{background:var(--surface);border:1px solid var(--line);border-radius:var(--r);padding:14px 16px}\n.kpi .k{font-size:12px;color:var(--ink-3);text-transform:uppercase;letter-spacing:.05em;font-weight:600}\n.kpi .v{font-family:var(--f-display);font-size:26px;font-weight:700;margin-top:4px;letter-spacing:-.02em}\n.kpi .n{font-size:12px;color:var(--ink-3);margin-top:2px}\n.pos{color:var(--good)} .neg{color:var(--bad)}\n\n/* Main grid */\n.main{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);gap:20px;align-items:start}\n.col{min-width:0}\n\n/* Filters */\n.filters{display:flex;gap:6px;flex-wrap:wrap}\n.fbtn{border:1px solid var(--line);background:var(--surface);color:var(--ink-2);border-radius:999px;padding:5px 11px;font-size:12px;font-weight:600}\n.fbtn[aria-pressed="true"]{background:var(--ink);color:var(--surface);border-color:var(--ink)}\n\n/* Parlay cards */\n.parlays{display:grid;gap:12px}\n.parlay{background:var(--surface);border:1px solid var(--line);border-radius:var(--r);overflow:hidden}\n.p-head{display:flex;gap:10px;align-items:flex-start;padding:14px 16px 10px;flex-wrap:wrap}\n.p-title{min-width:0;flex:1}\n.p-title .strat{font-size:12px;font-weight:700;color:var(--ink-3);text-transform:uppercase;letter-spacing:.05em}\n.p-title h3{margin:2px 0 0;font-size:15px;font-weight:600}\n.pill{font-size:12px;font-weight:700;padding:4px 10px;border-radius:999px;white-space:nowrap}\n.pill.await{background:var(--accent-soft);color:var(--accent)}\n.pill.watch{background:var(--warn-soft);color:var(--warn)}\n.pill.won{background:var(--good-soft);color:var(--good)}\n.pill.rej{background:var(--surface-2);color:var(--ink-3)}\n.p-odds{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1px;background:var(--line);border-block:1px solid var(--line)}\n.p-odds div{background:var(--surface-2);padding:10px 14px}\n.p-odds .k{font-size:11px;color:var(--ink-3);text-transform:uppercase;letter-spacing:.05em;font-weight:600}\n.p-odds .v{font-family:var(--f-data);font-size:16px;font-weight:600;margin-top:2px}\n.p-odds .v small{font-size:12px;color:var(--ink-3);font-weight:500}\n.legs{list-style:none;margin:0;padding:4px 0}\n.leg{display:grid;grid-template-columns:36px minmax(0,1fr) auto;gap:12px;align-items:center;padding:9px 16px}\n.leg + .leg{border-top:1px solid var(--line)}\n.av{width:36px;height:36px;border-radius:50%;display:grid;place-items:center;font-weight:700;font-size:12px;color:#fff;position:relative}\n.av.ml{border-radius:9px}\n.av .tier{position:absolute;right:-2px;bottom:-2px;width:12px;height:12px;border-radius:50%;border:2px solid var(--surface)}\n.leg .who{min-width:0}\n.leg .who b{display:block;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}\n.leg .who span{color:var(--ink-3);font-size:12px}\n.leg .line{text-align:right}\n.leg .line b{display:block;font-family:var(--f-data);font-size:14px}\n.leg .line span{font-family:var(--f-data);font-size:12px;color:var(--ink-3)}\n.margin{font-family:var(--f-data);font-size:12px;font-weight:600}\n.p-foot{display:flex;gap:14px;align-items:center;padding:10px 16px;border-top:1px solid var(--line);flex-wrap:wrap;font-size:13px}\n.p-foot .need{color:var(--ink-2)}\n.p-foot .need b{font-family:var(--f-data);color:var(--ink)}\n.p-foot .spacer{flex:1}\n.p-actions{display:flex;gap:8px}\n.btn-ghost{border:1px solid var(--line);background:var(--surface);color:var(--ink);border-radius:8px;padding:6px 12px;font-weight:600;font-size:13px}\n.btn-ok{border:0;background:var(--good);color:#fff;border-radius:8px;padding:6px 12px;font-weight:600;font-size:13px}\ndetails.why{border-top:1px solid var(--line)}\ndetails.why summary{padding:10px 16px;cursor:pointer;color:var(--ink-2);font-weight:600;font-size:13px;list-style:none}\ndetails.why summary::-webkit-details-marker{display:none}\ndetails.why summary::before{content:"▸ ";color:var(--ink-3)}\ndetails.why[open] summary::before{content:"▾ "}\n.council{display:grid;gap:8px;padding:0 16px 14px}\n.voice{display:grid;grid-template-columns:110px minmax(0,1fr);gap:10px;font-size:13px}\n.voice b{color:var(--ink-3);font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.04em;padding-top:1px}\n.voice.skeptic p{color:var(--ink)}\n.voice p{margin:0;color:var(--ink-2)}\n\n/* Leg board */\n.board{background:var(--surface);border:1px solid var(--line);border-radius:var(--r);overflow:hidden}\n.board-h{display:flex;gap:8px;align-items:center;padding:12px 14px;border-bottom:1px solid var(--line);flex-wrap:wrap}\n.legrow{display:grid;grid-template-columns:36px minmax(0,1fr) auto;gap:12px;align-items:center;padding:11px 14px}\n.legrow + .legrow{border-top:1px solid var(--line)}\n.legrow .who b{display:block;font-weight:600}\n.legrow .who .sub{color:var(--ink-3);font-size:12px}\n.legrow .stats{display:flex;gap:12px;align-items:center;margin-top:6px;flex-wrap:wrap;font-size:12px;color:var(--ink-3)}\n.legrow .stats .num{color:var(--ink-2)}\n.hits{display:inline-flex;gap:2px;vertical-align:middle}\n.hits i{width:5px;height:12px;border-radius:2px;background:var(--good)}\n.hits i.m{background:var(--line)}\n.price{text-align:right}\n.price b{display:block;font-family:var(--f-data);font-size:15px}\n.price .ln{display:inline-block;margin-top:3px;font-family:var(--f-data);font-size:12px;font-weight:600;padding:2px 7px;border-radius:6px;background:var(--surface-2);color:var(--ink)}\n.badge{font-size:10.5px;font-weight:700;letter-spacing:.05em;text-transform:uppercase;padding:2px 7px;border-radius:5px}\n.badge.prem{background:var(--premium-soft);color:var(--premium)}\n.badge.green{background:var(--good-soft);color:var(--good)}\n.badge.yellow{background:var(--warn-soft);color:var(--warn)}\n.reason{font-size:12px;color:var(--warn);margin-top:4px}\n.legend{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:var(--ink-3);padding:10px 14px;border-top:1px solid var(--line)}\n.legend span{display:inline-flex;align-items:center;gap:6px}\n.legend i{width:8px;height:8px;border-radius:50%}\n.empty{padding:28px 14px;text-align:center;color:var(--ink-3)}\n\n.sample{margin:28px 0 40px;padding:12px 14px;border:1px dashed var(--line);border-radius:var(--r);color:var(--ink-3);font-size:12.5px}\n\n@media (max-width:980px){.main{grid-template-columns:minmax(0,1fr)}}\n@media (max-width:640px){\n  .kpis{grid-template-columns:repeat(2,minmax(0,1fr))}\n  .bar .status .chip:not(.live){display:none}\n  .voice{grid-template-columns:minmax(0,1fr);gap:2px}\n  .p-odds .v{font-size:14px}\n}\n@media (prefers-reduced-motion:reduce){*{scroll-behavior:auto!important;transition:none!important}}\n\n:root{--panel:var(--surface);--dim:var(--ink-3);--ok:var(--good);--info:var(--accent);--mute:var(--ink-3)}\nbody{margin:0}.legacy{max-width:1240px;margin:0 auto;padding:20px 16px 60px}.card{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:14px;margin-bottom:10px}.row{display:flex;gap:8px 16px;flex-wrap:wrap}.dim{color:var(--dim)}.ok{color:var(--ok)}.bad{color:var(--bad)}.warn{color:var(--warn)}.info{color:var(--info)}.mute{color:var(--mute)}pre{background:var(--surface-2);border:1px solid var(--line);border-radius:10px;padding:12px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere}th,td{padding:9px 10px;text-align:left;vertical-align:top;border-bottom:1px solid var(--line)}.report-copy{white-space:pre-wrap;overflow-wrap:anywhere} .tiles{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:10px}.tile{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:12px}.tile b,.tile span{display:block}.tile b{font-size:20px}.tile span{color:var(--dim);font-size:12px}@media(max-width:850px){.tiles{grid-template-columns:repeat(2,minmax(0,1fr))}}button:disabled{opacity:.55;cursor:not-allowed}.tier-dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px}.parlay.started{opacity:.58;filter:grayscale(1)} [hidden]{display:none!important}\n'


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


def _page(title, body, refresh=False):
    fonts = "<link rel='preconnect' href='https://fonts.googleapis.com'><link rel='stylesheet' href='https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Inter+Tight:wght@600;700;800&family=JetBrains+Mono:wght@500;600&display=swap'>"
    return ("<!doctype html><html lang=en><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>" + ("<meta http-equiv=refresh content=5>" if refresh else "") + fonts +
            f"<title>{html.escape(title)}</title><style>{CSS}</style></head><body>" +
            header(_HEADER.get(), title) + f"<main class=legacy><h1>{html.escape(title)}</h1>" + body + "</main></body></html>")


def _json(value, default):
    try:
        return json.loads(value) if value else default
    except (TypeError, ValueError):
        return default


def render_runs(conn):
    e = html.escape
    if conn is None:
        return _page("Runs", "<p>No database yet.</p>")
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
        out.append(f"<div class=card><a href='/run/{int(r['id'])}'>Run #{int(r['id'])}</a> · "
                   f"Strategy {e(str(strategy or 'legacy'))} · {e(str(r['variant'] or 'single') if 'variant' in r.keys() else 'single')} · "
                   f"{e(_et(r['created_at']))} ET · {e(str(r['notes'] or 'Games not recorded'))} · "
                   f"{count} proposals · {int(r['sent'] or 0)} sent · {e(usage_label)}</div>")
    table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='prop_availability'").fetchone()
    out.append("<h2>Player prop availability</h2><p>First observed by the hourly logger; actual publication may have been earlier. Times are Eastern.</p>")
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
    return _page("Runs", "".join(out))


def render_leg_board(conn, today=None):
    e = lambda value: html.escape(str(value if value is not None else "—"))
    if conn is None:
        return _page("Leg board", "<p>No database yet.</p>")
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
    out = ["<p>Latest Strategy A evaluations for today. Red legs are hidden; yellow legs need a written reason.</p>",
           "<table><thead><tr><th>Color / reason</th><th>Game</th><th>Player</th><th>Team</th><th>Stat</th><th>Line</th><th>Price</th><th>L10</th><th>L15 / available</th><th>Median</th><th>Cushion</th><th>Minutes</th><th>Position</th><th>CV</th><th>Top two stats</th></tr></thead><tbody>"]
    for tier, c, m, reason in entries:
        cushion = m.get('cushion')
        cushion = f"{cushion:.1%}" if isinstance(cushion, (int,float)) else None
        vals = [('PURPLE','GREEN','YELLOW')[tier], reason, c.get('game'), c.get('player'), c.get('team'), c.get('stat'), c.get('line'), c.get('price'), m.get('hits_l10'), f"{m.get('hits_l15', '—')}/{m.get('games_l15', '—')}", m.get('median'), cushion, m.get('median_minutes_l5'), c.get('position'), m.get('cv'), ', '.join(m.get('top_two') or [])]
        badge=('prem','green','yellow')[tier];color=('var(--premium)','var(--good)','var(--warn)')[tier]
        out.append('<tr><td><span class="badge '+badge+'"><span class="tier-dot" style="background:'+color+'"></span>'+e(vals[0])+'</span> · '+e(vals[1])+'</td>' + ''.join('<td>' + e(v) + '</td>' for v in vals[2:]) + '</tr>')
    out.append('</tbody></table>')
    if not entries:
        out.append('<p>No green or yellow legs recorded for today.</p>')
    out.append("<h2>Role-player unders</h2>")
    has_filters=conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='strategy_leg_filters'").fetchone()
    under=conn.execute("SELECT details FROM strategy_leg_filters WHERE strategy='D' AND run_id=(SELECT MAX(f.run_id) FROM strategy_leg_filters f JOIN runs r ON r.id=f.run_id WHERE f.strategy='D' AND r.slate_date=?) ORDER BY id",(today,)).fetchall() if has_filters else []
    if not under:
        out.append("<p>No Strategy D under-filter results recorded for today.</p>")
    else:
        out.append("<table><thead><tr><th>Player</th><th>Under L10/L15</th><th>L10 max</th><th>Line</th><th>Price</th><th>Minutes median</th><th>Result</th></tr></thead><tbody>")
        for row in under:
            report=_json(row["details"],{});c=report.get("candidate") or {};m=report.get("measurements") or {}
            failures=", ".join(k for k,v in (report.get("checks") or {}).items() if not v)
            vals=(c.get("player"),str(m.get("under_l10","—"))+"/10 · "+str(m.get("under_l15","—"))+"/15",
                  m.get("l10_max"),m.get("line"),m.get("price"),m.get("minutes_median"),"PASS" if report.get("passed") else failures)
            out.append("<tr>"+"".join("<td>"+e(v)+"</td>" for v in vals)+"</tr>")
        out.append("</tbody></table>")
    return _page("Leg board", ''.join(out))


def render_agents(base):
    import hashlib
    from pathlib import Path
    out=[]
    for name in ('PLAYBOOK','stats_scout','lineup_scout','matchup_scout','offense_scout','parlay_builder','skeptic','judge'):
        try:
            content=(Path(base)/'agents'/(name+'.md')).read_bytes()
            body=content.decode('utf-8')
            digest=hashlib.sha256(content).hexdigest()
            out.append('<h2>'+html.escape(name)+'</h2><p>SHA-256 '+digest+'</p><pre>'+html.escape(body)+'</pre>')
        except (OSError,UnicodeDecodeError):
            out.append('<h2>'+html.escape(name)+'</h2><p>Unavailable</p>')
    return _page('Agents',''.join(out))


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
        evaluated = {(row['market_slug'],row['side']):dict(row) for row in conn.execute(
            "SELECT e.market_slug,e.side,e.actual,e.margin FROM evaluated_legs e "
            "WHERE e.settled_at IS NOT NULL AND EXISTS (SELECT 1 FROM strategy_leg_filters f "
            "WHERE f.run_id=? AND f.event_slug=e.event_slug AND f.market_slug=e.market_slug AND f.side=e.side) ORDER BY e.id",(run_id,))}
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


def make_handler(cfg: Config, user: str, password: str):
    expected = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
    balances = BalanceCache()
    schedule = ScheduleCache(cache_path=cfg.base_dir / "data" / "dashboard-schedule-cache.json")
    scores = ScoreCache()
    csrf = secrets.token_urlsafe(32)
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
            got = self.headers.get("Authorization", "")
            return hmac.compare_digest(got.encode(), expected.encode())

        def _send(self, code: int, body: str, ctype: str):
            b = body.encode()
            self.send_response(code)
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
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="parlaybot"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            _HEADER.set({"mode": "LIVE" if cfg.live_trading else "PAPER", "stake": cfg.stake_usd, "csrf": csrf})
            request_url = urlsplit(self.path)
            path = request_url.path
            run_match = re.fullmatch(r"/run/([0-9]+)", path)
            bet_match = re.fullmatch(r"/parlays/([0-9]+)/bet", path)
            if bet_match and not manual_connection_is_local(self.client_address[0]):
                return self._send(403,"Manual betting requires Tailscale or an SSH tunnel.","text/plain")
            if path == "/lines":
                from .lines_page import lines_body
                return self._send(200, _page("Lines", lines_body(cfg, parse_qs(request_url.query))), "text/html; charset=utf-8")
            if path == "/light-purple":
                from .light_purple_page import render_light_purple
                return self._send(200, _page("Light purple", render_light_purple(cfg.base_dir)), "text/html; charset=utf-8")
            if path not in ("/", "/api/parlays", "/healthz", "/runs", "/performance", "/strategies", "/leg-board", "/agents", "/parlays", "/purple-test") and not run_match and not bet_match:
                return self._send(404, "not found", "text/plain")
            if path == "/healthz":
                return self._send(200, "ok", "text/plain")
            conn = _ro_connect(cfg.db_path)
            try:
                if bet_match:
                    return self._send_bet_page(int(bet_match.group(1)),conn)
                if path == "/parlays":
                    params=parse_qs(request_url.query)
                    strategy=params.get('strategy',[''])[0];strategy=strategy if strategy in ('A','B','C') else ''
                    variant=params.get('variant',[''])[0];variant=variant if variant in ('single','council') else ''
                    status=params.get('status',[''])[0];status=status if status in ('proposed','watchlist','placed','settled','pending','won','lost','expired') else ''
                    picks=gather_parlays(conn,strategy,variant,status)
                    score_days=_score_dates(picks);score_data=scores.get(score_days)
                    body=_page('Parlays',render_parlays(picks,strategy,variant,status,score_data),refresh=any(day not in score_data for day in score_days))
                elif path == "/purple-test":
                    from .dashboard_purple import render_purple_test
                    body = _page("Purple test", render_purple_test(conn))
                elif path == "/runs":
                    body = render_runs(conn)
                elif path == "/agents":
                    body = render_agents(cfg.base_dir)
                elif path == "/leg-board":
                    body = render_leg_board(conn)
                elif path == "/strategies":
                    from dataclasses import asdict
                    body = _page("Strategies", "".join(f"<h2>Strategy {html.escape(s.code)} · {html.escape(s.mode.upper())}</h2><pre>{html.escape(json.dumps(asdict(s), indent=2))}</pre>" for s in strategies(cfg.live_trading)))
                elif run_match:
                    body = render_run(conn, int(run_match.group(1)))
                elif path == "/performance":
                    requested = parse_qs(request_url.query).get("mode", ["live"])[0]
                    mode = requested if requested in ("live", "paper") else "live"
                    params = parse_qs(request_url.query)
                    strat = params.get("strategy", [""])[0]
                    strat = strat if strat in ("A", "B", "C") else None
                    version = params.get("version", [""])[0]
                    version = int(version) if version.isdecimal() else None
                    variant = params.get("variant", [""])[0]
                    variant = variant if variant in ("single", "council") else None
                    span=params.get('range',['all'])[0];span=span if span in ('7d','30d','all') else 'all'
                    performance = gather_performance(conn, mode, strat, version, variant)
                    performance['range']=span
                    balance = balances.get(cfg) if mode == "live" else None
                    score_days=_score_dates(performance['settled']);score_data=scores.get(score_days)
                    body = _page("Performance", render_performance(performance, balance, score_data),refresh=any(day not in score_data for day in score_days))
                else:
                    d = gather(cfg, conn)
                    if path == "/":
                        d['schedule'] = schedule.get(gateway=cfg.pm_gateway_base)
                        days=__import__('parlaybot.dashboard_schedule',fromlist=['dates']).dates()
                        selected=parse_qs(request_url.query).get('date',[days[0]])[0]
                        d['selected_date']=selected if selected in days else days[0]
                        d['scores']=scores.get(_score_dates(d.get('today_parlays',[])))
            except sqlite3.Error as ex:
                return self._send(500, f"database error: {type(ex).__name__}", "text/plain")
            finally:
                if conn:
                    conn.close()
            if path in ("/runs", "/performance", "/strategies", "/leg-board", "/agents", "/parlays", "/purple-test") or run_match:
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
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="parlaybot"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            post_path=urlsplit(self.path).path
            bet_action=re.fullmatch(r"/parlays/([0-9]+)/bet/(quote|place)",post_path)
            if bet_action and not manual_connection_is_local(self.client_address[0]):
                return self._send(403,"Manual betting requires Tailscale or an SSH tunnel.","text/plain")
            if post_path != '/run' and not bet_action:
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
                subprocess.run(['systemctl','start','--no-block','parlaybot-slate.service'],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            except (OSError,subprocess.CalledProcessError):
                return self._send(503, 'Unable to start the slate', 'text/plain')
            self.send_response(303)
            self.send_header('Location','/')
            self.send_header('Content-Length','0')
            self.end_headers()

        do_HEAD = do_GET

    return Handler


def serve(cfg: Config) -> int:
    user = os.environ.get("DASHBOARD_USER", "admin")
    password = os.environ.get("DASHBOARD_PASSWORD", "")
    if len(password) < 12:
        print("DASHBOARD_PASSWORD must be set and at least 12 characters. Not starting.")
        return 2
    host = os.environ.get("DASHBOARD_HOST", "0.0.0.0")
    port = int(os.environ.get("DASHBOARD_PORT", "8095"))
    httpd = ThreadingHTTPServer((host, port), make_handler(cfg, user, password))
    print(f"dashboard on http://{host}:{port}/ (read-only)")
    httpd.serve_forever()
    return 0
