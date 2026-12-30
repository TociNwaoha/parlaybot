"""Paper test of single purple props, with green as a separate comparison.

Records prices only: no login to Polymarket, no orders, no model calls, no ESPN.
  python -m parlaybot.purple_test lock | record | settle | status
"""
from __future__ import annotations

import html
import json
import os
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from random import Random
from zoneinfo import ZoneInfo

from .config import load_config
from .markets import attach_prices, build_slate, fetch_event_detail, fetch_nba_events
from .pm_client import PMError, PolymarketUS, amount
from .purple_rules import (History, RULES_VERSION, build_players, norm_name, rate, returning_players, rules_hash,
                           team_name, teammate_returns, teams_in_label)
from .stats_feed import SCHEMA as FEED_SCHEMA
from .stats_feed import StatsFeed, StatsUnavailable

ET = ZoneInfo("America/New_York")
TARGET, MIN_USD_AT_ASK, WARMUP_SNAPSHOTS = 200, 10, 3
RESAMPLES, SEED = 10_000, 20261229
# Polymarket US published API taker rate, with its published dates. Outside these dates the
# market's own feeCoefficient applies. The temporary 70% API rebate is not counted.
API_FEE_PERIODS = (("2026-11-21", "2026-12-31", 0.0695),)
STANDARD_FEE = 0.11
PASS_MARK = (
    "At 200 settled purple props: edge = hit rate - ask price - fee, using the fee rate in force on the entry date. "
    "PASS only if the 95% range from resampling whole games (10,000 times) is entirely above zero. "
    "The 200 are the first 200 by tip-off time that settle at exactly 0 or 1. Voids and fractional settlements are "
    "counted separately. The decision is made once and does not change.")
SCHEMA = """
CREATE TABLE IF NOT EXISTS purple_test_entries(
  id INTEGER PRIMARY KEY, tier TEXT NOT NULL CHECK(tier IN ('PURPLE','GREEN')), market_slug TEXT NOT NULL, event_slug TEXT,
  game_key TEXT NOT NULL, game TEXT NOT NULL, player TEXT, team TEXT, stat TEXT, line REAL, side TEXT NOT NULL, title TEXT,
  recorded_at TEXT NOT NULL, tip_time TEXT NOT NULL, ask REAL NOT NULL, ask_size REAL NOT NULL, usd_at_ask REAL NOT NULL,
  fee_rate REAL NOT NULL, rules_version TEXT NOT NULL, rules_hash TEXT NOT NULL, inputs TEXT NOT NULL,
  settlement REAL, settled_at TEXT, UNIQUE(tier, market_slug));
CREATE TABLE IF NOT EXISTS purple_test_runs(
  id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL, details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS purple_test_state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def connect(path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=60)
    conn.executescript(FEED_SCHEMA + SCHEMA)
    return conn


def get_state(conn, key):
    row = conn.execute("SELECT value FROM purple_test_state WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def set_state(conn, key, value):
    with conn:
        conn.execute("INSERT OR REPLACE INTO purple_test_state VALUES(?,?)", (key, json.dumps(value)))


def log_run(conn, now, kind, status, **details):
    with conn:
        conn.execute("INSERT INTO purple_test_runs(started_at,kind,status,details) VALUES(?,?,?,?)",
                     (now.isoformat(timespec="seconds"), kind, status, json.dumps(details)))
    return {"status": status, **details}


def fee_rate(now: datetime, market_rate) -> float:
    day = now.astimezone(ET).date().isoformat()
    published = next((rate for start, end, rate in API_FEE_PERIODS if start <= day <= end), None)
    return published if published is not None else float(market_rate or STANDARD_FEE)


def send_telegram(cfg, text: str) -> None:
    from .telegram import Telegram
    if cfg.telegram_bot_token and cfg.telegram_chat_id:
        Telegram(cfg.telegram_bot_token, cfg.telegram_chat_id, cfg.telegram_allowed_user_ids).send(html.escape(text))


def lock(conn, now) -> str:
    """Freeze the rules. Needs a passing parity check made with exactly these rules."""
    current, parity, locked = rules_hash(), get_state(conn, "parity"), get_state(conn, "locked")
    if locked:
        return "already locked" if locked["hash"] == current else "REFUSED: rules differ from the locked rules"
    if not parity or not parity["passed"] or parity["hash"] != current:
        return "REFUSED: the tier parity check has not passed with these rules"
    set_state(conn, "locked", {"hash": current, "version": RULES_VERSION, "at": now.isoformat(timespec="seconds")})
    return "locked"


def best_ask(pm, slug):
    """Price and number of contracts at the best ask."""
    book = pm._request("GET", f"/v1/markets/{slug}/book")
    book = book.get("marketData", book)
    levels = [(amount(o.get("px")), amount(o.get("qty"))) for o in book.get("offers") or []]
    levels = [(price, size) for price, size in levels if price and size and 0 < price < 1]
    if not levels:
        return None
    price = min(level[0] for level in levels)
    return price, sum(size for level, size in levels if level == price)


def record(cfg, conn, pm, feed_factory, now=None, alert=send_telegram, clock=None):
    now = now or datetime.now(timezone.utc)
    clock = clock or (lambda: datetime.now(timezone.utc))
    today = now.astimezone(ET).date()
    if cfg.killed:
        return log_run(conn, now, "record", "skipped", reason="kill switch on")
    locked, current = get_state(conn, "locked"), rules_hash()
    if not locked:
        return log_run(conn, now, "record", "not_started", reason="rules are not locked; parity check first")
    if locked["hash"] != current:
        result = log_run(conn, now, "record", "rules_changed", reason="rule code or settings differ from the locked version")
        if get_state(conn, "alerted") != current:
            try:
                alert(cfg, "Purple paper test STOPPED: the rule code or settings changed since they were locked. Nothing is being recorded.")
                set_state(conn, "alerted", current)
            except RuntimeError as exc:
                print(f"alert not sent: {exc}", file=sys.stderr)
        return result
    try:
        feed = feed_factory(conn)
        synced = feed.sync(today)
        roster = feed.roster()
        injuries = feed.injuries(today)
        previous = feed.previous_injuries(today)
    except StatsUnavailable as exc:
        return log_run(conn, now, "record", "feed_down", reason=str(exc))
    if len(previous) < WARMUP_SNAPSHOTS:
        return log_run(conn, now, "record", "warming_up", reason=f"{len(previous)} of {WARMUP_SNAPSHOTS} earlier injury reports saved", **synced)
    for report in [injuries, *previous]:
        for item in report:
            item["team"] = team_name(item["team"]) or item["team"]
    returning = returning_players(previous, injuries)
    history = History(conn)
    players, stars = build_players(roster, history, today.isoformat())
    incomplete = {history.team_names.get(team_id) for team_id in feed.incomplete_teams(today)}
    try:
        market_fees = {}

        def detail(slug):
            event = fetch_event_detail(pm, slug)
            market_fees.update({m.get("slug"): m.get("feeCoefficient") for m in (event or {}).get("markets") or []})
            return event

        games = build_slate(fetch_nba_events(pm, cfg.pm_nba_league_slug), now, 10, detail=detail, allow_noncombo=True)
        attach_prices(pm, games, per_game_cap=max((len(g.candidates) for g in games), default=0))
    except PMError as exc:
        return log_run(conn, now, "record", "market_error", reason=str(exc), **synced)
    known = set(conn.execute("SELECT tier,market_slug FROM purple_test_entries"))
    counts, skipped, unmatched, errors = Counter(), {}, set(), []
    for game in games:
        teams = teams_in_label(game.label)
        if len(teams) != 2:
            skipped[game.label] = "teams not recognised"
            continue
        if incomplete & set(teams):
            skipped[game.label] = "stats feed is missing an earlier box score"
            continue
        on_teams = [p for p in players if p.team in teams]
        by_name = {norm_name(p.name): p for p in on_teams}
        status = {norm_name(i["player"]): i["status"] for i in injuries if i["team"] in teams or not i["team"]}
        for candidate in game.candidates:
            if candidate.kind != "prop":
                continue
            name = norm_name(candidate.player or "")
            player = by_name.get(name)
            if player is None:
                unmatched.add(candidate.player or "?")
                continue

            def tier_now(moment):
                return rate(candidate, player, stars, injury_status=status.get(name), tip=game.tip_time, now=moment,
                            returning=teammate_returns(player, candidate.stat, on_teams, returning),
                            spread_favorite=game.spread_favorite, spread_margin=game.spread_margin)
            try:
                tier = tier_now(clock())["color"]
                counts[tier] += 1
                if tier not in ("PURPLE", "GREEN") or (tier, candidate.slug) in known or ("PURPLE", candidate.slug) in known:
                    continue
                top = best_ask(pm, candidate.slug)
                if top is None:
                    counts["no_ask"] += 1
                    continue
                candidate.yes_ask = top[0]       # the price that is recorded must be the price that is rated
                moment = clock()
                report = tier_now(moment)
                tier = report["color"]
                if tier not in ("PURPLE", "GREEN") or (tier, candidate.slug) in known or moment >= game.tip_time:
                    counts["changed_at_book"] += 1
                    continue
                inputs = {"checks": report["checks"], "measurements": report["measurements"], "position": player.position,
                          "game_logs": player.game_logs[:15], "injury_status": status.get(name), "combo_enabled": candidate.combo_enabled,
                          "line_inclusive": candidate.line_inclusive, "spread_favorite": game.spread_favorite, "spread_margin": game.spread_margin}
                with conn:
                    conn.execute(
                        "INSERT INTO purple_test_entries(tier,market_slug,event_slug,game_key,game,player,team,stat,line,side,title,recorded_at,"
                        "tip_time,ask,ask_size,usd_at_ask,fee_rate,rules_version,rules_hash,inputs) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (tier, candidate.slug, candidate.event_slug, str(game.game_key or candidate.event_slug), game.label, candidate.player,
                         player.team, candidate.stat, candidate.line, candidate.side, candidate.title, moment.isoformat(timespec="seconds"),
                         game.tip_time.isoformat(), top[0], top[1], round(top[0] * top[1], 2), fee_rate(moment, market_fees.get(candidate.slug)),
                         RULES_VERSION, current, json.dumps(inputs)))
                known.add((tier, candidate.slug))
                counts["recorded_" + tier.lower()] += 1
            except (PMError, KeyError, TypeError, ValueError, sqlite3.IntegrityError) as exc:
                errors.append(f"{candidate.slug}: {type(exc).__name__}")
    return log_run(conn, now, "record", "ok", games=len(games), counts=dict(counts), skipped_games=skipped,
                   unmatched_players=sorted(unmatched), errors=errors[:20], error_count=len(errors), **synced)


def settle(conn, pm, now=None):
    """Exchange settlements only."""
    now = now or datetime.now(timezone.utc)
    due = conn.execute("SELECT id,market_slug,side FROM purple_test_entries WHERE settlement IS NULL AND tip_time<? ORDER BY tip_time",
                       ((now - timedelta(hours=2)).isoformat(),)).fetchall()
    settled, waiting, problem = 0, 0, None
    for entry_id, slug, side in due:
        try:
            value = amount((pm.settlement(slug) or {}).get("settlement"))
        except PMError as exc:
            if exc.status == 404:
                waiting += 1
                continue
            problem = str(exc)
            break
        if value is None or not 0 <= value <= 1:
            waiting += 1
            continue
        with conn:
            conn.execute("UPDATE purple_test_entries SET settlement=?,settled_at=? WHERE id=?",
                         (value if side == "SIDE_BUY" else 1 - value, now.isoformat(timespec="seconds"), entry_id))
        settled += 1
    return log_run(conn, now, "settle", "exchange_error" if problem else "ok", settled=settled, waiting=waiting,
                   **({"reason": problem} if problem else {}))


def score(rows, resamples=RESAMPLES) -> dict:
    """rows: (game_key, ask, fee_rate, settlement)."""
    final = [r for r in rows if r[3] in (0, 1)]
    result = {"recorded": len(rows), "waiting": sum(r[3] is None for r in rows),
              "void_or_fractional": sum(r[3] is not None and r[3] not in (0, 1) for r in rows), "settled": len(final)}
    if not final:
        return result
    games = defaultdict(lambda: [0, 0.0])
    for game, ask, rate_, value in final:
        games[game][0] += 1
        games[game][1] += value - ask - rate_ * ask * (1 - ask)
    n = len(final)
    result.update(games=len(games), hit_rate=sum(r[3] for r in final) / n, price=sum(r[1] for r in final) / n,
                  fee=sum(r[2] * r[1] * (1 - r[1]) for r in final) / n, edge=sum(g[1] for g in games.values()) / n)
    if len(games) > 1:
        groups, rng, draws = list(games.values()), Random(SEED), []
        for _ in range(resamples):
            picked = rng.choices(groups, k=len(groups))
            draws.append(sum(g[1] for g in picked) / sum(g[0] for g in picked))
        draws.sort()
        result.update(low=draws[int(.025 * resamples)], high=draws[int(.975 * resamples) - 1])
    return result


def summarise(conn, now=None) -> dict:
    """Refresh saved results. The pass/fail decision is written once, at the 200th settled purple prop."""
    now = now or datetime.now(timezone.utc)
    results = {}
    for tier in ("PURPLE", "GREEN"):
        rows = conn.execute("SELECT game_key,ask,fee_rate,settlement,usd_at_ask FROM purple_test_entries WHERE tier=? ORDER BY tip_time,id", (tier,)).fetchall()
        results[tier] = score([r[:4] for r in rows])
        results[tier + "_10USD"] = score([r[:4] for r in rows if r[4] >= MIN_USD_AT_ASK])
        if tier == "PURPLE" and not get_state(conn, "decision"):
            first, taken = [], 0
            for row in rows:
                if row[3] is None:
                    break
                first.append(row)
                taken += row[3] in (0, 1)
                if taken == TARGET:
                    final = score([r[:4] for r in first])
                    set_state(conn, "decision", {"passed": final.get("low", -1) > 0, "at": now.isoformat(timespec="seconds"), "result": final,
                                                 "at_least_10_usd": score([r[:4] for r in first if r[4] >= MIN_USD_AT_ASK])})
                    break
    summary = {"at": now.isoformat(timespec="seconds"), "results": results, "decision": get_state(conn, "decision")}
    set_state(conn, "summary", summary)
    return summary


def cents(value, sign=False) -> str:
    return "-" if value is None else f"{value * 100:{'+' if sign else ''}.1f}"


ROWS = (("PURPLE", "Purple"), ("PURPLE_10USD", "Purple, $10+ at the ask"), ("GREEN", "Green (comparison)"), ("GREEN_10USD", "Green, $10+ at the ask"))


def report_text(conn, summary) -> str:
    locked, parity, decision = get_state(conn, "locked"), get_state(conn, "parity"), summary["decision"]
    lines = ["# Purple paper test", "", "## Pass mark (fixed Dec 29, 2026)", "", PASS_MARK, "", "## Status", "",
             f"- Rules: {locked['version'] + ', ' + locked['hash'][:12] + ', locked ' + locked['at'] if locked else 'not locked yet'}",
             f"- Tier parity check: {'not run' if not parity else 'passed' if parity['passed'] else 'NOT passed'}",
             f"- Settled purple props: {summary['results']['PURPLE']['settled']} of {TARGET}",
             "- Decision: " + ("**" + ("PASS" if decision["passed"] else "FAIL") + f"** on {decision['at']}" if decision else "none yet. The numbers below are interim: **not a decision**."),
             "", "## Results", "", "| Group | Recorded | Settled | Games | Hit % | Price c | Fee c | Edge c | 95% range | Void/fractional | Waiting |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for key, label in ROWS + ((("DECISION", "Decision: first 200 purple"),) if decision else ()):
        r = decision["result"] if key == "DECISION" else summary["results"][key]
        span = f"{cents(r['low'], True)} to {cents(r['high'], True)}" if "low" in r else "-"
        lines.append(f"| {label} | {r['recorded']} | {r['settled']} | {r.get('games', 0)} | {cents(r.get('hit_rate'))} | {cents(r.get('price'))} | "
                     f"{cents(r.get('fee'))} | {cents(r.get('edge'), True)} | {span} | {r['void_or_fractional']} | {r['waiting']} |")
    return "\n".join(lines + ["", f"Updated {summary['at']}", ""])


def write_report(cfg, conn, now=None) -> None:
    folder = cfg.base_dir / "data" / "purple-test"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "report.md").write_text(report_text(conn, summarise(conn, now)), encoding="utf-8")


def main(argv=None) -> int:
    command = (argv or sys.argv[1:] or ["status"])[0]
    cfg = load_config()
    conn = connect(cfg.db_path)
    now = datetime.now(timezone.utc)
    try:
        if command == "lock":
            outcome = lock(conn, now)
            print(outcome)
            return 1 if outcome.startswith("REFUSED") else 0
        if command in ("record", "settle"):
            pm = PolymarketUS("", "", cfg.pm_api_base, cfg.pm_gateway_base)
            try:
                result = (record(cfg, conn, pm, lambda c: StatsFeed(os.environ.get("BALLDONTLIE_API_KEY", ""), c))
                          if command == "record" else settle(conn, pm))
            except Exception as exc:      # one bad run is logged and must not stop later runs
                result = log_run(conn, now, command, "error", reason=type(exc).__name__)
            write_report(cfg, conn)
            print(json.dumps(result))
            return 0
        if command == "status":
            write_report(cfg, conn)
            print(report_text(conn, get_state(conn, "summary")))
            return 0
        print("use: lock | record | settle | status")
        return 2
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
