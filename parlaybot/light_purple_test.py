"""Paper test of Light purple v1. Records prices only.

This file can only read public web pages: it has no login, no keys and no way to send an order.
  python -m parlaybot.light_purple_test seed | report | collect | record [--dry] | settle | status
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from .hit_count_rules import STAT_TYPES, main_spread, price_ok
from .light_purple_rules import (CHECK_TIME, ET, MIN_USD, REPORT_MAX_AGE, REPORTS_NEEDED, TARGET, VERSION, History, Roster, fee_rate,
                                 injury_block, rules_hash, score)

BASE = Path(__file__).resolve().parent.parent
FOLDER = BASE / "data" / "light-purple"
POLYMARKET, SLEEPER = "https://gateway.polymarket.us", "https://api.sleeper.app/v1/players/nba"
GAME_SLUG = re.compile(r"nba-(?!lead-)[a-z]+-[a-z]+-\d{4}-\d\d-\d\d")
RESOLVED, OPEN = "MARKET_STATUS_RESOLVED", "MARKET_STATUS_OPEN"
MIN_REPORT_PLAYERS = 400
PASS_MARK = ("First 200 settled entries by tip-off time. PASS only if the 95% range of edge (hit rate minus ask minus the fee in force, resampling "
             "whole games 10,000 times) is entirely above zero. Voids and fractional results are counted separately. Decided once.")
SCHEMA = """
CREATE TABLE IF NOT EXISTS light_purple_games(slug TEXT PRIMARY KEY, title TEXT, start_time TEXT NOT NULL, finished TEXT, away TEXT, home TEXT, final INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS light_purple_props(market_slug TEXT PRIMARY KEY, game_slug TEXT NOT NULL, player TEXT, team TEXT, stat TEXT, line REAL, yes REAL);
CREATE INDEX IF NOT EXISTS light_purple_props_game ON light_purple_props(game_slug);
CREATE TABLE IF NOT EXISTS light_purple_reports(day TEXT PRIMARY KEY, fetched_at TEXT NOT NULL, players TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS light_purple_entries(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('ENTRY','BLOCKED')), block_reason TEXT, market_slug TEXT NOT NULL UNIQUE, game_slug TEXT NOT NULL,
  game TEXT, player TEXT NOT NULL, team TEXT, stat TEXT NOT NULL, line REAL NOT NULL, recorded_at TEXT NOT NULL, tip_time TEXT NOT NULL, ask REAL NOT NULL,
  ask_size REAL NOT NULL, usd_at_ask REAL NOT NULL, fee_rate REAL NOT NULL, injury_status TEXT, rules_hash TEXT NOT NULL, inputs TEXT NOT NULL,
  settlement REAL, settled_at TEXT);
CREATE TABLE IF NOT EXISTS light_purple_runs(id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL, details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS light_purple_state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class SourceError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class PublicReader:
    """GET requests to two public sources. Nothing else."""

    def __init__(self, session=None, gap=0.2, sleep=time.sleep):
        self.http, self.gap, self.sleep = session or requests.Session(), gap, sleep

    def get(self, url, params=None, attempts=4, timeout=20):
        problem, status = "no attempt made", None
        for attempt in range(attempts):
            self.sleep(self.gap if attempt == 0 else min(60, (10 if status == 429 else 1) * 2 ** attempt))
            try:
                reply = self.http.get(url, params=params, timeout=timeout, headers={"User-Agent": "parlaybot/1.0", "Accept": "application/json"})
            except requests.RequestException as exc:
                problem, status = type(exc).__name__, None
                continue
            status = reply.status_code
            if status == 200:
                try:
                    return reply.json()
                except ValueError:
                    problem = "reply was not JSON"
                    continue
            problem = f"HTTP {status}"
            if status < 500 and status != 429:
                break
        raise SourceError(f"{url.split('?')[0]}: {problem}", status)

    def polymarket(self, path, **params):
        return self.get(POLYMARKET + path, params or None)

    def event(self, slug):
        reply = self.polymarket("/v1/events/slug/" + slug)
        return reply.get("event", reply)

    def sleeper(self):
        return self.get(SLEEPER, timeout=60)


def number(value):
    if isinstance(value, dict):
        value = value.get("value")
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def moment(text) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def connect(path=FOLDER / "light_purple.db"):
    conn = sqlite3.connect(path, timeout=60)
    conn.executescript(SCHEMA)
    return conn


def get_state(conn, key):
    row = conn.execute("SELECT value FROM light_purple_state WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def set_state(conn, key, value):
    with conn:
        conn.execute("INSERT OR REPLACE INTO light_purple_state VALUES(?,?)", (key, json.dumps(value)))


def log_run(conn, now, kind, status, **details):
    with conn:
        conn.execute("INSERT INTO light_purple_runs(started_at,kind,status,details) VALUES(?,?,?,?)", (now.isoformat(timespec="seconds"), kind, status, json.dumps(details)))
    return {"status": status, **details}


# ---------------------------------------------------------------- injury report
def sleeper_players(raw) -> list:
    teams = {key: f"{p['first_name']} {p['last_name']}" for key, p in raw.items() if p.get("position") == "DEF"}
    return [[p.get("full_name") or f"{p.get('first_name')} {p.get('last_name')}", teams.get(p.get("team")), p.get("position"), p.get("injury_status")]
            for p in raw.values() if p.get("position") != "DEF" and (p.get("active") or p.get("team"))]


def save_report(conn, raw, fetched_at):
    players = sleeper_players(raw)
    on_teams = sum(p[1] is not None for p in players)
    injured = sum(bool(p[3]) for p in players if p[1])
    if on_teams < MIN_REPORT_PLAYERS or not injured:
        raise SourceError(f"report looks incomplete: {on_teams} players on teams, {injured} with an injury status")
    with conn:
        conn.execute("INSERT INTO light_purple_reports VALUES(?,?,?)", (fetched_at.astimezone(ET).date().isoformat(), fetched_at.isoformat(timespec="seconds"), json.dumps(players)))
    return {"players_on_teams": on_teams, "with_injury_status": injured}


def report(conn, reader, now):
    """Sleeper asks for at most one download a day, so a saved report is never fetched again."""
    if conn.execute("SELECT 1 FROM light_purple_reports WHERE day=?", (now.astimezone(ET).date().isoformat(),)).fetchone():
        return log_run(conn, now, "report", "ok", note="today's report is already saved")
    try:
        return log_run(conn, now, "report", "ok", **save_report(conn, reader.sleeper(), now))
    except (SourceError, KeyError, AttributeError, TypeError) as exc:
        return log_run(conn, now, "report", "source_down", reason=str(exc) or type(exc).__name__)


def reports_for(conn, today):
    """Today's report and the three before it, or None where a rule is not met."""
    row = conn.execute("SELECT players FROM light_purple_reports WHERE day=?", (today.isoformat(),)).fetchone()
    earlier = conn.execute("SELECT day,players FROM light_purple_reports WHERE day<? AND day>=? ORDER BY day DESC LIMIT ?",
                           (today.isoformat(), (today - REPORT_MAX_AGE).isoformat(), REPORTS_NEEDED)).fetchall()
    return Roster(json.loads(row[0])) if row else None, [Roster(json.loads(r[1])) for r in earlier], [r[0] for r in earlier]


# ------------------------------------------------------------- finished games
def list_games(reader, start, end):
    found = {}
    for offset in range(0, 1000, 50):
        page = reader.polymarket("/v1/events", limit=50, offset=offset, tagSlug="nba", startTimeMin=start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                 startTimeMax=end.strftime("%Y-%m-%dT%H:%M:%SZ")).get("events") or []
        found.update({e["slug"]: e for e in page if GAME_SLUG.fullmatch(e.get("slug") or "") and e.get("startTime")})
        if len(page) < 50:
            break
    return found


def prop_rows(event):
    """(market, stat, line, player, team, yes side) for each points, rebounds, assists and PRA line."""
    for market in event.get("markets") or []:
        stat, line = STAT_TYPES.get(market.get("sportsMarketType")), number(market.get("line"))
        text = f"{market.get('title')} {market.get('question')}"
        side = next((s for s in market.get("marketSides") or [] if s.get("long")), None)
        player = (market.get("metadata") or {}).get("playerName")
        if stat and line is not None and side and player and re.search(r"at least|\d\s*\+", text, re.I):
            yield market, stat, line, player, (side.get("team") or {}).get("name"), side


def collect(conn, reader, now, days=4):
    """Save every newly finished game. A game stays unsaved until all its lines are settled, for up to two days."""
    listed = list_games(reader, now - timedelta(days=days), now + timedelta(days=1))
    with conn:
        for slug, event in listed.items():
            names = [t.get("name") for t in event.get("teams") or []] + [None, None]
            conn.execute("INSERT INTO light_purple_games(slug,title,start_time,away,home) VALUES(?,?,?,?,?) ON CONFLICT(slug) DO UPDATE SET start_time=excluded.start_time "
                         "WHERE final=0", (slug, event.get("title"), event["startTime"], names[0], names[1]))
    saved, waiting, errors = 0, [], []
    for slug, start in conn.execute("SELECT slug,start_time FROM light_purple_games WHERE final=0 AND start_time<? AND start_time>?",
                                    ((now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ"), (now - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ"))).fetchall():
        try:
            event = reader.event(slug)
            rows = list(prop_rows(event))
            settled = all(m.get("status") == RESOLVED for m, *_ in rows)
            if not event.get("ended") or not event.get("closed") or not event.get("finishedTimestamp") or not (settled or now - moment(start) > timedelta(days=2)):
                waiting.append(slug)
                continue
            with conn:
                conn.executemany("INSERT OR REPLACE INTO light_purple_props VALUES(?,?,?,?,?,?,?)",
                                 [(m["slug"], slug, player, team, stat, line, number(side.get("price")) if m.get("status") == RESOLVED else None)
                                  for m, stat, line, player, team, side in rows])
                conn.execute("UPDATE light_purple_games SET final=1,finished=?,start_time=? WHERE slug=?", (event["finishedTimestamp"], event["startTime"], slug))
            saved += 1
        except (SourceError, KeyError, TypeError, AttributeError) as exc:
            errors.append(f"{slug}: {exc}")
    return log_run(conn, now, "collect", "partial" if errors else "ok", saved=saved, waiting=waiting, errors=errors[:10]), listed


def load_history(conn):
    return History(conn.execute("SELECT slug,start_time,finished,away,home FROM light_purple_games WHERE final=1").fetchall(),
                   conn.execute("SELECT game_slug,player,team,stat,line,yes FROM light_purple_props").fetchall())


# ---------------------------------------------------------------- entries
def best_ask(reader, slug):
    book = reader.polymarket(f"/v1/markets/{slug}/book")
    book = book.get("marketData", book)
    levels = [(number(o.get("px")), number(o.get("qty"))) for o in book.get("offers") or []]
    levels = [(price, size) for price, size in levels if price and size and 0 < price < 1]
    if not levels:
        return None
    price = min(p for p, _ in levels)
    return price, sum(size for p, size in levels if p == price)


def spread_now(event):
    lines = []
    for market in event.get("markets") or []:
        if market.get("sportsMarketType") != "basketball_team_full_game_spread" or market.get("closed") or market.get("active") is False:
            continue
        sides = market.get("marketSides") or []
        quotes = [number(s.get("quote")) for s in sides]
        for side in sides if len(sides) == 2 else ():
            text = str(side.get("description") or "")
            if re.fullmatch(r"-\d+(\.\d+)?", text):
                lines.append((abs(float(text)), (side.get("team") or {}).get("name"), quotes[0], quotes[1]))
    return main_spread(lines)


def locked_hash():
    text = (FOLDER / "RULES.sha256").read_text()
    return re.search(r"^([0-9a-f]{64}) combined$", text, re.M)[1]


def record(conn, reader, now, clock=lambda: datetime.now(timezone.utc), dry=False, locked=None):
    """dry: ignores missing injury reports, writes no entry, and returns what it would have saved."""
    today, current = now.astimezone(ET).date(), rules_hash()
    if current != (locked or locked_hash()):
        return log_run(conn, now, "record", "rules_changed", reason="rule files differ from the locked version")
    if not dry and now.astimezone(ET).time() < CHECK_TIME:
        return log_run(conn, now, "record", "too_early", reason="entries are only checked from 17:45 ET")
    todays, earlier, earlier_days = reports_for(conn, today)
    if not dry and todays is None:
        return log_run(conn, now, "record", "no_report", reason="no injury report saved today")
    if not dry and len(earlier) < REPORTS_NEEDED:
        return log_run(conn, now, "record", "warming_up", reason=f"{len(earlier)} of {REPORTS_NEEDED} earlier injury reports saved")
    try:
        _, listed = collect(conn, reader, now)
    except SourceError as exc:
        return log_run(conn, now, "record", "market_error", reason=str(exc))
    history = load_history(conn)
    late = set()        # teams whose previous game is not saved yet: their counts would be out of date
    for start, away, home in conn.execute("SELECT start_time,away,home FROM light_purple_games WHERE final=0"):
        if today - timedelta(days=3) <= moment(start).astimezone(ET).date() < today:
            late |= {away, home}
    known = {r[0] for r in conn.execute("SELECT market_slug FROM light_purple_entries")}
    counts, skipped, unmatched, errors, found = Counter(), {}, set(), [], []
    for slug, listing in sorted(listed.items()):
        tip = moment(listing["startTime"])
        if tip.astimezone(ET).date() != today or tip <= clock() or listing.get("closed") or listing.get("ended"):
            continue
        names = {t.get("name") for t in listing.get("teams") or []}
        if names & late:
            skipped[slug] = "an earlier game is not settled yet"
            continue
        counts["games"] += 1
        try:
            event = reader.event(slug)
            tip = moment(event["startTime"])
            favorite, margin = spread_now(event)
            rows = list(prop_rows(event))
        except (SourceError, KeyError, TypeError, AttributeError) as exc:
            errors.append(f"{slug}: {exc}")
            continue
        for market, stat, line, player, team, side in rows:
            try:
                if market["slug"] in known or market.get("closed") or market.get("active") is False or market.get("status") != OPEN or side.get("tradable") is False:
                    continue
                person = todays.find(player, team) if todays else None
                if person is None:
                    unmatched.add(player)
                    counts["not in Sleeper's list"] += 1
                    continue
                reason, details = history.judge_light(player, team, stat, line, now, person["group"], favorite, margin)
                if reason != "ok":
                    counts[reason] += 1
                    continue
                top = best_ask(reader, market["slug"])
                if top is None or not price_ok(top[0]):
                    counts["no ask" if top is None else "price outside 55-93 cents"] += 1
                    continue
                block = injury_block(history, person, team, stat, now, todays, earlier)
                seen_at = clock()
                if seen_at >= tip:
                    counts["tipped off"] += 1
                    continue
                kind = "BLOCKED" if block else "ENTRY"
                inputs = {**details, "spread_favorite": favorite, "spread_margin": margin, "earlier_reports": earlier_days}
                row = (kind, block, market["slug"], slug, event.get("title"), player, team, stat, line, seen_at.isoformat(timespec="seconds"), tip.isoformat(), top[0], top[1],
                       round(top[0] * top[1], 2), fee_rate(seen_at, number(market.get("feeCoefficient"))), person["status"], current, json.dumps(inputs))
                found.append(row)
                if not dry:
                    with conn:
                        conn.execute("INSERT INTO light_purple_entries(kind,block_reason,market_slug,game_slug,game,player,team,stat,line,recorded_at,tip_time,ask,ask_size,usd_at_ask,"
                                     "fee_rate,injury_status,rules_hash,inputs) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
                known.add(market["slug"])
                counts["entered" if kind == "ENTRY" else "blocked by injury rules"] += 1
            except (SourceError, KeyError, TypeError, ValueError, AttributeError, sqlite3.IntegrityError) as exc:
                errors.append(f"{market.get('slug')}: {type(exc).__name__} {exc}")
    result = log_run(conn, now, "dry run" if dry else "record", "partial" if errors else "ok", counts=dict(counts), skipped_games=skipped, unmatched_players=sorted(unmatched),
                     errors=errors[:20], error_count=len(errors))
    return {**result, "rows": found} if dry else result


# ---------------------------------------------------------------- results
def settle(conn, reader, now):
    settled, waiting, problem = 0, 0, None
    for entry_id, slug in conn.execute("SELECT id,market_slug FROM light_purple_entries WHERE settlement IS NULL AND tip_time<? ORDER BY tip_time",
                                       ((now - timedelta(hours=2)).isoformat(),)).fetchall():
        try:
            value = number((reader.polymarket(f"/v1/markets/{slug}/settlement") or {}).get("settlement"))
        except SourceError as exc:
            if exc.status == 404:
                waiting += 1
                continue
            problem = str(exc)
            break
        if value is None or not 0 <= value <= 1:
            waiting += 1
            continue
        with conn:
            conn.execute("UPDATE light_purple_entries SET settlement=?,settled_at=? WHERE id=?", (value, now.isoformat(timespec="seconds"), entry_id))
        settled += 1
    return log_run(conn, now, "settle", "market_error" if problem else "ok", settled=settled, waiting=waiting, **({"reason": problem} if problem else {}))


def summarise(conn, now):
    """Refresh saved results. The pass or fail decision is written once, at the 200th settled entry."""
    results = {}
    for kind in ("ENTRY", "BLOCKED"):
        rows = conn.execute("SELECT game_slug,ask,settlement,fee_rate,usd_at_ask FROM light_purple_entries WHERE kind=? ORDER BY tip_time,id", (kind,)).fetchall()
        results[kind] = score([r[:4] for r in rows])
        if kind == "BLOCKED":
            continue
        results["ENTRY_10USD"] = score([r[:4] for r in rows if r[4] >= MIN_USD])
        if get_state(conn, "decision"):
            continue
        first, taken = [], 0
        for row in rows:
            if row[2] is None:
                break
            first.append(row)
            taken += row[2] in (0, 1)
            if taken == TARGET:
                final = score([r[:4] for r in first])
                set_state(conn, "decision", {"passed": final.get("low", -1) > 0, "at": now.isoformat(timespec="seconds"), "result": final,
                                             "at_least_10_usd": score([r[:4] for r in first if r[4] >= MIN_USD])})
                break
    summary = {"at": now.isoformat(timespec="seconds"), "results": results, "decision": get_state(conn, "decision")}
    set_state(conn, "summary", summary)
    return summary


def seed(conn, now):
    """One time: copy the season so far from the study file, and today's already downloaded injury list."""
    study = sqlite3.connect(f"file:{BASE / 'data/polymarket-study/study.db'}?mode=ro", uri=True)
    games = study.execute("SELECT slug,title,start_time,finished,away,home,1 FROM games WHERE preseason=0").fetchall()
    props = study.execute("SELECT p.market_slug,p.game_slug,p.player,p.team,p.stat,p.line,p.yes FROM props p JOIN games g ON g.slug=p.game_slug WHERE g.preseason=0").fetchall()
    with conn:
        conn.executemany("INSERT OR IGNORE INTO light_purple_games(slug,title,start_time,finished,away,home,final) VALUES(?,?,?,?,?,?,?)", games)
        conn.executemany("INSERT OR IGNORE INTO light_purple_props VALUES(?,?,?,?,?,?,?)", props)
    first = FOLDER / "sleeper-2026-12-30-first-check.json"
    fetched = datetime.fromtimestamp(first.stat().st_mtime, timezone.utc)
    if not conn.execute("SELECT 1 FROM light_purple_reports WHERE day=?", (fetched.astimezone(ET).date().isoformat(),)).fetchone():
        save_report(conn, json.loads(first.read_text()), fetched)
    return log_run(conn, now, "seed", "ok", games=len(games), props=len(props))


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    command = argv[0] if argv else "status"
    now, reader = datetime.now(timezone.utc), PublicReader()
    conn = connect()
    try:
        jobs = {"seed": lambda: seed(conn, now), "report": lambda: report(conn, reader, now), "collect": lambda: collect(conn, reader, now)[0],
                "record": lambda: record(conn, reader, now, dry="--dry" in argv), "settle": lambda: settle(conn, reader, now), "status": lambda: {"status": "ok"}}
        if command not in jobs:
            print("use: " + " | ".join(jobs))
            return 2
        try:
            result = jobs[command]()
        except Exception as exc:      # one bad run is logged and must not stop later runs
            result = log_run(conn, now, command, "error", reason=f"{type(exc).__name__}: {exc}"[:300])
        summary = summarise(conn, now)
        print(json.dumps(result if command != "status" else summary, default=str))
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
