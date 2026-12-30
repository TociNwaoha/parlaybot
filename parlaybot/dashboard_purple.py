"""Read-only /purple-test page."""
from __future__ import annotations

import html
import json
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

from .purple_test import PASS_MARK, ROWS, TARGET, cents

ET = ZoneInfo("America/New_York")
STATUS_WORDS = {"ok": "working", "feed_down": "DOWN: nothing recorded", "warming_up": "working, collecting injury reports first",
                "rules_changed": "STOPPED: rules changed", "not_started": "waiting for setup", "market_error": "Polymarket error: nothing recorded",
                "error": "last run failed", "skipped": "skipped"}


def _when(text) -> str:
    try:
        return datetime.fromisoformat(text).astimezone(ET).strftime("%b %-d, %-I:%M %p ET")
    except (TypeError, ValueError):
        return "-"


def _table(headings, rows) -> str:
    cell = lambda value: f"<td>{html.escape(str(value), quote=True)}</td>"
    return ("<div style='overflow-x:auto'><table><thead><tr>" + "".join(f"<th>{html.escape(h)}</th>" for h in headings) + "</tr></thead><tbody>"
            + "".join("<tr>" + "".join(map(cell, row)) + "</tr>" for row in rows) + "</tbody></table></div>")


def _state(conn, key):
    row = conn.execute("SELECT value FROM purple_test_state WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def render_purple_test(conn: sqlite3.Connection | None, now=None) -> str:
    if conn is None or not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='purple_test_entries'").fetchone():
        return "<p>The purple paper test has not been set up yet.</p>"
    now = now or datetime.now(ET)
    summary, decision = _state(conn, "summary"), _state(conn, "decision")
    results = (summary or {}).get("results") or {}
    settled = results.get("PURPLE", {}).get("settled", 0)
    run = conn.execute("SELECT started_at,status,details FROM purple_test_runs WHERE kind='record' ORDER BY id DESC LIMIT 1").fetchone()
    parity = _state(conn, "parity")
    out = ["<p>Paper only. No bets are placed.</p>", f"<h2>Progress: {settled} of {TARGET} settled purple props</h2>",
           f"<progress max={TARGET} value={min(settled, TARGET)} style='width:100%'></progress>",
           "<p><b>" + (("PASS" if decision["passed"] else "FAIL") + " at 200 settled props" if decision else "Interim numbers: not a decision") + "</b></p>",
           f"<p>{html.escape(PASS_MARK)}</p>", "<h2>Stats feed</h2>"]
    if run:
        reason = json.loads(run[2]).get("reason")
        out.append(f"<p>{html.escape(STATUS_WORDS.get(run[1], run[1]))} · last run {_when(run[0])}" + (f" · {html.escape(str(reason))}" if reason else "") + "</p>")
    else:
        out.append("<p>No runs yet.</p>")
    out.append("<p>Tier check against saved props: " + ("not run yet" if not parity else "passed" if parity["passed"] else "not passed") + "</p>")
    today = [r for r in conn.execute("SELECT player,stat,line,game,tip_time,ask,usd_at_ask,settlement FROM purple_test_entries WHERE tier='PURPLE' ORDER BY tip_time DESC,id DESC LIMIT 200")
             if datetime.fromisoformat(r[4]).astimezone(ET).date() == now.astimezone(ET).date()]
    outcome = lambda value: "waiting" if value is None else "hit" if value == 1 else "miss" if value == 0 else f"void/fractional ({value:g})"
    listing = lambda rows: _table(("Player", "Stat", "Line", "Game", "Tip-off", "Ask c", "$ at ask", "Result"),
                                  [(r[0], r[1], f"{r[2]:g}" if r[2] is not None else "-", r[3], _when(r[4]), cents(r[5]), f"{r[6]:,.0f}", outcome(r[7])) for r in rows])
    out += ["<h2>Today's purple props</h2>", listing(today) if today else "<p>None recorded today.</p>", "<h2>Results</h2>"]
    out.append(_table(("Group", "Settled", "Games", "Hit %", "Price c", "Fee c", "Edge c", "95% range", "Void/fractional", "Waiting"),
                      [(label, r.get("settled", 0), r.get("games", 0), cents(r.get("hit_rate")), cents(r.get("price")), cents(r.get("fee")), cents(r.get("edge"), True),
                        f"{cents(r['low'], True)} to {cents(r['high'], True)}" if "low" in r else "-", r.get("void_or_fractional", 0), r.get("waiting", 0))
                       for r, label in ((results.get(key, {}), label) for key, label in ROWS)]))
    done = conn.execute("SELECT player,stat,line,game,tip_time,ask,usd_at_ask,settlement FROM purple_test_entries WHERE tier='PURPLE' AND settlement IS NOT NULL ORDER BY tip_time DESC,id DESC LIMIT 50").fetchall()
    out += ["<h2>Latest settled purple props</h2>", listing(done) if done else "<p>None yet.</p>"]
    return "".join(out)
