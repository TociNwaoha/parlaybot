"""parlaybot CLI.

  python -m parlaybot check         config + connectivity check (prints no secrets)
  python -m parlaybot discover      dump tonight's NBA events/markets as JSON (raw shapes)
  python -m parlaybot slate         run the picker for tonight and send cards
  python -m parlaybot bot           long-running Telegram/approval/settlement service
  python -m parlaybot settle        settle finished parlays now
  python -m parlaybot report        results + calibration
  python -m parlaybot reconcile ID PRICE QTY   record a fill you verified in the app
  python -m parlaybot chatid [--write] [--wait 120]   find your Telegram chat id
  python -m parlaybot probe                    dump live API shapes to data/probe.json
  python -m parlaybot dashboard                read-only web dashboard
"""

from __future__ import annotations

import argparse
import json
import os
import logging
import sys
import time
from datetime import datetime, timezone

from .config import load_config, missing_for
from .db import DB
from .pm_client import PMError, PolymarketUS


def _pm(cfg) -> PolymarketUS:
    return PolymarketUS(cfg.pm_key_id, cfg.pm_secret_key, cfg.pm_api_base, cfg.pm_gateway_base)


def _tg(cfg):
    from .telegram import Telegram
    return Telegram(cfg.telegram_bot_token, cfg.telegram_chat_id, cfg.telegram_allowed_user_ids)


def cmd_check(cfg, args) -> int:
    ok = True
    print(f"mode: {'LIVE' if cfg.live_trading else 'PAPER'}   db: {cfg.db_path}   kill: {cfg.killed}")
    miss = missing_for(cfg, need_pm_auth=cfg.live_trading, need_llm=True, need_tg=True)
    if miss:
        ok = False
        print("missing settings:", ", ".join(miss))
    pm = _pm(cfg)
    try:
        evs = pm.league_events(cfg.pm_nba_league_slug, limit=5)
        n = len(evs.get("events", evs) if isinstance(evs, dict) else evs)
        print(f"polymarket public: ok ({n} NBA events in first page)")
    except PMError as e:
        ok = False
        print(f"polymarket public: FAIL {e}")
    if cfg.pm_key_id and cfg.pm_secret_key:
        try:
            pm.balances()
            print("polymarket auth: ok")
        except PMError as e:
            ok = False
            print(f"polymarket auth: FAIL {e} (status {e.status})")
    else:
        print("polymarket auth: skipped (no key)")
    ok = _check_research(cfg) and ok
    ok = _check_llm(cfg) and ok
    if cfg.telegram_bot_token:
        try:
            _tg(cfg).send("parlaybot check: Telegram link works ✅")
            print("telegram: ok (test message sent)")
        except Exception as e:
            ok = False
            print(f"telegram: FAIL {e}")
    pw = os.environ.get("DASHBOARD_PASSWORD", "")
    print("dashboard password: ok" if len(pw) >= 12 else "dashboard password: NOT SET (12+ chars) — dashboard won't start")
    return 0 if ok else 1


def _check_research(cfg) -> bool:
    if cfg.research_source == "nba_api":
        try:
            from nba_api.stats.endpoints import scoreboardv3
            from .research import _HEADERS
            scoreboardv3.ScoreboardV3(game_date=datetime.now().strftime("%Y-%m-%d"),
                                      timeout=cfg.nba_timeout, headers=_HEADERS)
            print("research (nba_api): ok")
            return True
        except Exception as e:
            print(f"research (nba_api): FAIL {type(e).__name__} — stats.nba.com may block this server")
            return False
    from .research_espn import EspnResearch
    e = EspnResearch(timeout=cfg.nba_timeout)
    try:
        n = len(e.teams())
    except RuntimeError as ex:
        print(f"research (espn): FAIL {ex}")
        return False
    inj = e.injuries()
    print(f"research (espn): ok — {n} teams; injury report "
          + (f"ok ({len(inj)} players listed)" if e.injuries_ok else "UNAVAILABLE (props will be skipped)"))
    return n >= 30


def _check_llm(cfg) -> bool:
    """Validate key + model name via the provider's OpenAI-compatible /models list."""
    import requests
    name = cfg.llm_provider
    if not cfg.llm_base_url:
        print(f"llm: FAIL unknown LLM_PROVIDER '{name}' (use deepseek or openrouter)")
        return False
    if not cfg.llm_api_key:
        print(f"llm ({name}): FAIL {cfg.llm_key_name} is empty")
        return False
    try:
        r = requests.get(f"{cfg.llm_base_url}/models", timeout=20,
                         headers={"Authorization": f"Bearer {cfg.llm_api_key}"})
    except requests.RequestException as e:
        print(f"llm ({name}): FAIL {type(e).__name__}")
        return False
    if r.status_code in (401, 403):
        print(f"llm ({name}): FAIL key rejected (HTTP {r.status_code}) — check {cfg.llm_key_name}")
        return False
    if not r.ok:
        print(f"llm ({name}): WARN couldn't list models (HTTP {r.status_code}); key not verified")
        return True
    ids = {m.get("id") for m in (r.json().get("data") or [])}
    if cfg.picker_model in ids:
        print(f"llm ({name}): ok — key accepted, model {cfg.picker_model} available")
        return True
    print(f"llm ({name}): FAIL model '{cfg.picker_model}' not offered. Available: "
          + ", ".join(sorted(i for i in ids if i)[:12]))
    return False


def cmd_chatid(cfg, args) -> int:
    """Find the Telegram chat that messaged the bot; optionally write it to .env."""
    from .config import set_env_value
    from .telegram import Telegram
    if not cfg.telegram_bot_token:
        print("TELEGRAM_BOT_TOKEN is empty")
        return 2
    tg = Telegram(cfg.telegram_bot_token, "", frozenset())
    try:
        me = tg._call("getMe")
        tg._call("deleteWebhook")              # getUpdates doesn't work while a webhook is set
    except RuntimeError as e:
        print(f"telegram: FAIL {e} (token wrong or revoked?)")
        return 1
    print(f"bot: @{me.get('username')} — send it any message in Telegram now"
          + (f" (waiting up to {args.wait}s)" if args.wait else ""))
    updates, deadline = [], time.monotonic() + max(0, args.wait)
    while True:
        try:
            batch = tg._post("getUpdates", {"timeout": 20 if args.wait else 0}, 35)["result"]
        except RuntimeError as e:
            print(f"telegram: FAIL {e}")
            return 1
        updates += batch
        if any((u.get("message") or {}).get("chat", {}).get("type") == "private" for u in updates) \
                or time.monotonic() >= deadline:
            break
    chats = {}
    for u in updates:
        msg = u.get("message") or u.get("edited_message") or {}
        chat, user = msg.get("chat") or {}, msg.get("from") or {}
        if chat.get("type") == "private" and user.get("id"):
            chats[chat["id"]] = (user["id"], user.get("username") or user.get("first_name") or "?")
    if not chats:
        print("No private messages found. Open the bot in Telegram, send it 'hi', then run this again.")
        return 1
    for cid, (uid, name) in chats.items():
        print(f"chat_id={cid}  user_id={uid}  name={name}")
    if args.write:
        if len(chats) != 1:
            print("More than one person has messaged the bot; not writing. Set the IDs by hand.")
            return 1
        cid, (uid, _) = next(iter(chats.items()))
        env = cfg.base_dir / ".env"
        set_env_value(env, "TELEGRAM_CHAT_ID", str(cid))
        set_env_value(env, "TELEGRAM_ALLOWED_USER_IDS", str(uid))
        print(f"wrote TELEGRAM_CHAT_ID and TELEGRAM_ALLOWED_USER_IDS to {env}")
    return 0


def cmd_discover(cfg, args) -> int:
    from .markets import build_slate, fetch_nba_events
    pm = _pm(cfg)
    events = fetch_nba_events(pm, cfg.pm_nba_league_slug)
    if args.raw:
        json.dump(events, sys.stdout, indent=1, default=str)
        return 0
    games = build_slate(events, datetime.now(timezone.utc), cfg.min_minutes_before_tip)
    print(f"{len(events)} NBA events fetched; {len(games)} games in tonight's window")
    for g in games:
        print(f"\n{g.label}  tip {g.tip_time.isoformat()}  events={g.event_slugs}")
        for c in g.candidates[:60]:
            print(f"   {c.slug:60s} {c.title} | {c.outcome}")
    return 0


def cmd_slate(cfg, args) -> int:
    from .phase1_slate import run_phase1
    miss = missing_for(cfg, need_pm_auth=cfg.live_trading, need_llm=True, need_tg=not args.no_telegram)
    if miss:
        print("missing settings:", ", ".join(miss))
        return 2
    from .slate_report import schedule_report
    try:
        s = run_phase1(cfg, DB(cfg.db_path), _pm(cfg), None if args.no_telegram else _tg(cfg))
    except Exception as exc:
        schedule_report(cfg, {'failure': type(exc).__name__})
        raise
    schedule_report(cfg, s)
    print(json.dumps(s, indent=1, default=str))
    return 0


def cmd_bot(cfg, args) -> int:
    from .bot import run_bot
    miss = missing_for(cfg, need_pm_auth=cfg.live_trading, need_tg=True)
    if miss:
        print("missing settings:", ", ".join(miss))
        return 2
    run_bot(cfg, DB(cfg.db_path), _pm(cfg), _tg(cfg))
    return 0


def cmd_settle(cfg, args) -> int:
    from .settle import settle_all
    for n in settle_all(DB(cfg.db_path), _pm(cfg)):
        print(n)
    return 0


def cmd_report(cfg, args) -> int:
    from .settle import report
    print(report(DB(cfg.db_path)))
    return 0


def cmd_reconcile(cfg, args) -> int:
    from .pricer import fee
    db = DB(cfg.db_path)
    p = db.get(args.id)
    if not p:
        print("not found")
        return 1
    if args.qty <= 0:
        ok = db.transition(args.id, ["UNKNOWN"], "NO_FILL", "reconciled: no fill")
    else:
        cost = round(args.qty * (args.price + fee(cfg.combo_fee_rate, args.price)), 2)
        ok = db.transition(args.id, ["UNKNOWN"], "FILLED", "reconciled by hand",
                           fill_price=args.price, fill_qty=args.qty, cost_usd=cost)
    print("updated" if ok else f"not updated: parlay is {p['status']}, only UNKNOWN can be reconciled")
    return 0 if ok else 1


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="parlaybot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("filters", help="read-only date-specific market and research diagnostics")
    f.add_argument("--date", required=True, help="NBA game date in Eastern Time (YYYY-MM-DD)")
    f.add_argument("--save-board", action="store_true", help="save evaluated legs to the dashboard board")
    sub.add_parser("propwatch", help="record public NBA player-stat market availability")
    sub.add_parser("check")
    d = sub.add_parser("discover")
    d.add_argument("--raw", action="store_true", help="dump raw event JSON")
    s = sub.add_parser("slate")
    s.add_argument("--no-telegram", action="store_true", help="run without sending cards")
    sub.add_parser("bot")
    sub.add_parser("settle")
    sub.add_parser("report")
    r = sub.add_parser("reconcile")
    r.add_argument("id", type=int)
    r.add_argument("price", type=float)
    r.add_argument("qty", type=float)
    sub.add_parser("dashboard")
    ci = sub.add_parser("chatid", help="find your Telegram chat id after messaging the bot")
    ci.add_argument("--write", action="store_true", help="save it to .env")
    ci.add_argument("--wait", type=int, default=0, help="seconds to wait for your message")
    sub.add_parser("probe", help="dump live data shapes to data/probe.json for debugging")
    args = ap.parse_args(argv)
    cfg = load_config()
    return {"propwatch": cmd_propwatch, "filters": cmd_filters, "check": cmd_check, "discover": cmd_discover, "slate": cmd_slate, "bot": cmd_bot,
            "settle": cmd_settle, "report": cmd_report, "reconcile": cmd_reconcile,
            "dashboard": cmd_dashboard, "chatid": cmd_chatid, "probe": cmd_probe}[args.cmd](cfg, args)


def cmd_propwatch(cfg, args) -> int:
    from .propwatch import run
    result = run(cfg)
    print(json.dumps(result))
    return 1 if result["detail_failures"] else 0


def cmd_filters(cfg, args) -> int:
    from .filters import run_filters
    try:
        result = run_filters(cfg, args.date)
    except ValueError as exc:
        print(f"filters: {exc}", file=sys.stderr)
        return 2
    tracking = DB(cfg.db_path)
    tracking.save_evaluated_legs(None, result['passed'] + result['failed'])
    tracking.conn.close()
    if args.save_board:
        board = []
        for item in result['passed'] + result['failed']:
            report = {'color':item['color'], 'color_reason':item['color_reason'], 'checks':item['checks'],
                      'measurements':item['measurements'], 'reasons':item['reasons'],
                      'passed':item['color'] != 'RED', 'candidate':item}
            board.append({'event_slug':item['event_slug'], 'market_slug':item['market_slug'], 'side':item['side'], 'report':report})
        DB(cfg.db_path).save_board_rows(result['date_et'], board)
    print(json.dumps(result, indent=1, default=str))
    return 0


def cmd_dashboard(cfg, args) -> int:
    from .dashboard import serve
    return serve(cfg)



def cmd_probe(cfg, args) -> int:
    from .probe import run_probe
    return run_probe(cfg)


if __name__ == "__main__":
    sys.exit(main())
