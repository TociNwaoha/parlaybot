"""Read-only /light-purple page."""
from __future__ import annotations

import html
import json
import sqlite3
from datetime import datetime
from pathlib import Path

from .dashboard_purple import _table, _when, cents
from .light_purple_rules import ET, TARGET, VERSION
from .light_purple_test import PASS_MARK

STATUS_WORDS = {"ok": "working", "partial": "working, with some errors", "source_down": "injury list could not be downloaded", "no_report": "no injury report today: nothing entered",
                "warming_up": "collecting injury reports first", "rules_changed": "STOPPED: rules changed", "market_error": "Polymarket error", "too_early": "too early",
                "error": "last run failed"}
JOBS = (("report", "Injury report"), ("collect", "Finished games"), ("record", "Entries"), ("settle", "Results"))
GROUPS = (("ENTRY", "Entries"), ("ENTRY_10USD", "Entries, $10+ at the ask"), ("BLOCKED", "Blocked by injury rules (not counted)"))


def _result_row(label, r):
    return (label, r.get("settled", 0), r.get("games", 0), cents(r.get("hit_rate")), cents(r.get("price")), cents(r.get("fee")), cents(r.get("edge"), True),
            f"{cents(r['low'], True)} to {cents(r['high'], True)}" if "low" in r else "-", r.get("void_or_fractional", 0), r.get("waiting", 0))


def render_light_purple(base_dir, now=None) -> str:
    path = Path(base_dir) / "data" / "light-purple" / "light_purple.db"
    if not path.exists():
        return "<p>The Light purple paper test has not been set up yet.</p>"
    now = (now or datetime.now(ET)).astimezone(ET)
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    try:
        state = {k: json.loads(v) for k, v in conn.execute("SELECT key,value FROM light_purple_state")}
        summary, decision = state.get("summary") or {}, state.get("decision")
        results = summary.get("results") or {}
        settled = results.get("ENTRY", {}).get("settled", 0)
        reports = [r[0] for r in conn.execute("SELECT day FROM light_purple_reports ORDER BY day DESC LIMIT 4")]
        runs = {kind: conn.execute("SELECT started_at,status,details FROM light_purple_runs WHERE kind=? ORDER BY id DESC LIMIT 1", (kind,)).fetchone() for kind, _ in JOBS}
        columns = "player,stat,line,game,tip_time,ask,usd_at_ask,settlement,kind,block_reason"
        recent = conn.execute(f"SELECT {columns} FROM light_purple_entries ORDER BY tip_time DESC,id DESC LIMIT 400").fetchall()
    finally:
        conn.close()
    outcome = lambda v: "waiting" if v is None else "hit" if v == 1 else "miss" if v == 0 else f"void/fractional ({v:g})"
    listing = lambda rows, extra=False: _table(("Player", "Stat", "Line", "Game", "Tip-off", "Ask c", "$ at ask", "Result") + (("Why blocked",) if extra else ()),
                                               [(r[0], r[1], f"{r[2]:g}+", r[3], _when(r[4]), cents(r[5]), f"{r[6]:,.0f}", outcome(r[7])) + ((r[9],) if extra else ()) for r in rows])
    today = [r for r in recent if datetime.fromisoformat(r[4]).astimezone(ET).date() == now.date()]
    out = [f"<p>{html.escape(VERSION)}. Paper only: no bets are placed. Player history comes from settled Polymarket lines, injuries from Sleeper.</p>",
           f"<h2>Progress: {settled} of {TARGET} settled entries</h2>", f"<progress max={TARGET} value={min(settled, TARGET)} style='width:100%'></progress>",
           "<p><b>" + (("PASS" if decision["passed"] else "FAIL") + f" at {TARGET} settled entries" if decision else "Interim numbers: not a decision") + "</b></p>",
           f"<p>{html.escape(PASS_MARK)}</p>", "<h2>Is it working?</h2>",
           _table(("Job", "Status", "Last run", "Note"), [(label, STATUS_WORDS.get(run[1], run[1]) if run else "no runs yet", _when(run[0]) if run else "-",
                                                         (json.loads(run[2]).get("reason") or "") if run else "") for kind, label in JOBS for run in (runs[kind],)]),
           f"<p>Injury reports saved: {html.escape(', '.join(reports) or 'none')}. Entries need today's and the 3 before it.</p>", "<h2>Results</h2>",
           _table(("Group", "Settled", "Games", "Hit %", "Price c", "Fee c", "Edge c", "95% range", "Void/fractional", "Waiting"),
                  [_result_row(label, results.get(key, {})) for key, label in GROUPS] + ([_result_row(f"Decision: first {TARGET}", decision["result"])] if decision else []))]
    entered, blocked = [r for r in today if r[8] == "ENTRY"], [r for r in today if r[8] == "BLOCKED"]
    done = [r for r in recent if r[8] == "ENTRY" and r[7] is not None][:50]
    out += ["<h2>Today's entries</h2>", listing(entered) if entered else "<p>None today.</p>", "<h2>Blocked today by injury rules</h2>",
            listing(blocked, True) if blocked else "<p>None today.</p>", "<h2>Latest results</h2>", listing(done) if done else "<p>None yet.</p>"]
    return "".join(out)
