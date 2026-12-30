"""Long-running service: Telegram buttons/commands, approval expiry, settlement."""

from __future__ import annotations

import html
import logging
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .config import Config
from .db import DB
from .executor import Executor
from .pm_client import PolymarketUS
from .settle import report, settle_all
from .telegram import Telegram, parse_callback
from .backups import backup_database

log = logging.getLogger("parlaybot")

HELP = ("/status – open positions and today's stake\n"
        "/report – results and calibration\n"
        "/rule <text> – add a trader rule\n"
        "/rules – list active trader rules\n"
        "/unrule <id> – deactivate a rule\n"
        "/kill – stop all new approvals and slates\n"
        "/resume – remove the kill switch")


def expire_pending(db: DB, tg: Telegram, checker=None) -> None:
    from .game_start import GameStartChecker
    checker = checker or GameStartChecker()
    for p in db.by_status("PENDING"):
        if checker.started(p,db.legs(p["id"])) is True:
            if db.transition(p["id"], ["PENDING"], "EXPIRED", "game started") and p["tg_message_id"]:
                tg.edit(p["tg_message_id"], f"⌛ Parlay #{p['id']}: Game started, pick expired.")


def status_text(cfg: Config, db: DB) -> str:
    rows = db.by_status("PENDING", "APPROVED", "EXECUTING", "FILLED", "UNKNOWN")
    lines = [f"Mode: {'🔴 LIVE' if cfg.live_trading else '📝 PAPER'} · "
             f"kill switch {'ON' if cfg.killed else 'off'}"]
    for p in rows:
        lines.append(f"#{p['id']} {p['status']} · {html.escape(p['game_label'] or '')} · "
                     f"{p['fill_qty'] or p['qty']} @ {p['fill_price'] or p['limit_price']}")
    if len(lines) == 1:
        lines.append("Nothing open.")
    return "\n".join(lines)


def handle(update: dict, cfg: Config, db: DB, tg: Telegram, ex: Executor) -> None:
    if not tg.is_authorized(update):
        cq = update.get("callback_query")
        if cq:
            tg.answer(cq["id"], "Not authorized.")
        log.warning("ignored update from unauthorized user/chat")
        return

    cq = update.get("callback_query")
    if cq:
        parsed = parse_callback(cq.get("data", ""))
        if not parsed:
            tg.answer(cq["id"], "Unknown action")
            return
        action, pid = parsed
        msg_id = (cq.get("message") or {}).get("message_id")
        if action == "decline":
            res = ex.decline(pid)
            tg.answer(cq["id"], res.message)
            if msg_id:
                tg.edit(msg_id, f"❌ {html.escape(res.message)}")
            return
        if cfg.killed:
            tg.answer(cq["id"], "Kill switch is on. /resume first.")
            return
        before=ex.check_game_start(pid,force=True)
        if before is not None:
            tg.answer(cq["id"],before.message)
            if msg_id and before.status == "EXPIRED":
                tg.edit(msg_id, "⌛ Game started, pick expired.")
            return
        tg.answer(cq["id"], "Working… getting a live quote")
        if msg_id:
            tg.edit(msg_id, f"⏳ Parlay #{pid}: approved, requesting quote…")
        res = ex.approve(pid, (cq.get("from") or {}).get("id"), force_status=False)
        icon = {"FILLED": "✅", "NO_FILL": "↩️", "UNKNOWN": "⚠️"}.get(res.status, "⛔")
        if msg_id:
            tg.edit(msg_id, f"{icon} {html.escape(res.message)}")
        if res.status == "UNKNOWN":
            tg.send(f"⚠️ Needs your attention: {html.escape(res.message)}")
        return

    message = ((update.get("message") or {}).get("text") or "").strip()
    command, _, argument = message.partition(" ")
    text = command.split("@", 1)[0]
    argument = argument.strip()
    if text == "/status":
        tg.send(status_text(cfg, db))
    elif text == "/report":
        tg.send(f"<pre>{html.escape(report(db))}</pre>")
    elif text == "/rule":
        if not argument or len(argument) > 1000:
            tg.send("Usage: /rule <text> (1–1000 characters)")
        else:
            rid = db.add_rule(argument)
            tg.send(f"Rule #{rid} added: {html.escape(argument)}")
    elif text == "/rules":
        rules = db.active_rules()
        if not rules:
            tg.send("No active rules.")
        else:
            for rule in rules:
                tg.send(f"#{rule['id']}: {html.escape(rule['text'])}")
    elif text == "/unrule":
        if not argument.isdecimal():
            tg.send("Usage: /unrule <id>")
        elif db.deactivate_rule(int(argument)):
            tg.send(f"Rule #{int(argument)} deactivated.")
        else:
            tg.send("No active rule with that ID.")
    elif text == "/kill":
        cfg.kill_file.parent.mkdir(parents=True, exist_ok=True)
        cfg.kill_file.write_text(datetime.now(timezone.utc).isoformat())
        tg.send("🛑 Kill switch ON. No slates run and no approvals execute until /resume.")
    elif text == "/resume":
        cfg.kill_file.unlink(missing_ok=True)
        tg.send("▶️ Kill switch off.")
    elif text in ("/help", "/start"):
        tg.send(HELP)


def run_bot(cfg: Config, db: DB, pm: PolymarketUS, tg: Telegram,
            settle_every: float = 600, expire_every: float = 60) -> None:
    ex = Executor(cfg, db, pm)
    last_settle = last_expire = 0.0
    backup_day = None
    log.info("bot started (%s)", "LIVE" if cfg.live_trading else "PAPER")
    while True:
        try:
            for u in tg.poll(timeout=25):
                try:
                    handle(u, cfg, db, tg, ex)
                except Exception:
                    log.exception("handler error")
        except Exception:
            log.exception("poll error")
            time.sleep(5)
        now = time.monotonic()
        et = datetime.now(ZoneInfo("America/New_York"))
        if et.hour >= 2 and backup_day != et.date():
            try:
                backup_database(cfg.db_path, et.date())
                backup_day = et.date()
            except Exception:
                log.exception("nightly database backup failed")
        if now - last_expire > expire_every:
            expire_pending(db, tg, ex.game_status)
            last_expire = now
        if now - last_settle > settle_every:
            try:
                for n in settle_all(db, pm):
                    tg.send(f"🏁 {html.escape(n)}")
            except Exception:
                log.exception("settle error")
            last_settle = now
