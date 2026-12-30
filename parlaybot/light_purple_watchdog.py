"""Once a day at 17:40 ET: one Telegram alert if the Light purple paper test is not getting what it needs. Silent when all is well."""
from __future__ import annotations

import html
import json
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
FOLDER = Path(__file__).resolve().parent.parent / "data" / "light-purple"
MIN_PLAYERS, FIRST_RECORD_DAY = 300, date(2026, 12, 30)
FAILED = {"error": "crashed", "market_error": "could not read Polymarket", "rules_changed": "stopped because the rule files changed"}


def problems(database, now) -> list[str]:
    today = now.astimezone(ET).date()
    try:
        conn = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=30)
        try:
            report = conn.execute("SELECT players FROM light_purple_reports WHERE day=?", (today.isoformat(),)).fetchone()
            runs = conn.execute("SELECT started_at,status FROM light_purple_runs WHERE kind='record' ORDER BY id DESC LIMIT 20").fetchall()
        finally:
            conn.close()
        on_teams = sum(1 for player in json.loads(report[0]) if player[1]) if report else None
    except (sqlite3.Error, ValueError, TypeError, IndexError):
        return ["its database could not be read"]
    found = []
    if on_teams is None:
        found.append("today's injury list is missing, so nothing will be entered tonight")
    elif on_teams < MIN_PLAYERS:
        found.append(f"today's injury list has only {on_teams} NBA players on teams (usually about 525)")
    yesterday = today - timedelta(days=1)
    if yesterday >= FIRST_RECORD_DAY:
        status = next((s for at, s in runs if datetime.fromisoformat(at).astimezone(ET).date() == yesterday), None)
        if status is None:
            found.append("last evening's entry check did not run")
        elif status in FAILED:
            found.append("last evening's entry check " + FAILED[status])
    return found


def check(send, now, database=FOLDER / "light_purple.db", memory=FOLDER / "watchdog.json") -> str:
    today = now.astimezone(ET).date().isoformat()
    found = problems(database, now)
    if not found:
        return "all well"
    if memory.exists() and json.loads(memory.read_text() or "{}").get("alerted") == today:
        return "already alerted today"
    send("Light purple paper test: " + "; ".join(found) + ". No bets are affected.")
    memory.write_text(json.dumps({"alerted": today, "problems": found}))
    return "alert sent: " + "; ".join(found)


def telegram_send(text):
    from .config import load_config
    from .telegram import Telegram
    cfg = load_config()
    if not (cfg.telegram_bot_token and cfg.telegram_chat_id):
        raise RuntimeError("Telegram is not set up")
    Telegram(cfg.telegram_bot_token, cfg.telegram_chat_id, cfg.telegram_allowed_user_ids).send(html.escape(text))


def main() -> int:
    try:
        print(check(telegram_send, datetime.now(timezone.utc)))
        return 0
    except Exception as exc:
        print(f"alert not sent: {type(exc).__name__}")      # the message could contain the bot address, so only its type is logged
        return 1


if __name__ == "__main__":
    sys.exit(main())
