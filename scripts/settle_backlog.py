"""Fetch final exchange settlements for logged legs that were never settled.

Public Polymarket US settlement endpoint only: no login, no orders, no ESPN, no model calls.
Results go to market_settlements; evaluated_legs (including its `hit` column) is not touched.
`settlement` is the raw YES value. Use side_value() for the value of a given side.

Exit codes: 0 finished, 2 finished with some lookups still failing (safe to re-run),
3 the exchange refused access, 4 validation below the required agreement.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from parlaybot.pm_client import PMError, PolymarketUS

REQUESTS_PER_SECOND = 8.0   # documented limit is 20/s per IP; the other bots share this IP
WORKERS = 4
REQUIRED_AGREEMENT = 0.99
SCHEMA = """CREATE TABLE IF NOT EXISTS market_settlements(
  market_slug TEXT PRIMARY KEY, settlement REAL, status TEXT NOT NULL, fetched_at TEXT NOT NULL)"""


class AccessRefused(RuntimeError):
    pass


def side_value(settlement, side):
    if settlement is None:
        return None
    if side == "SIDE_BUY":
        return settlement
    if side == "SIDE_SELL":
        return 1 - settlement
    raise ValueError(f"unknown side {side!r}")


class RateLimiter:
    def __init__(self, per_second, clock=time.monotonic, sleep=time.sleep):
        self.gap, self.clock, self.sleep = 1 / per_second, clock, sleep
        self.lock, self.next_slot = threading.Lock(), 0.0

    def wait(self):
        with self.lock:
            now = self.clock()
            slot = max(now, self.next_slot)
            self.next_slot = slot + self.gap
        if slot > now:
            self.sleep(slot - now)

    def pause(self, seconds):
        with self.lock:
            self.next_slot = max(self.next_slot, self.clock() + seconds)


def fetch_settlement(client, slug, limiter, max_attempts=6):
    """Return (status, value): settled, none, not_found or error."""
    for attempt in range(max_attempts):
        limiter.wait()
        try:
            reply = client._request("GET", f"/v1/markets/{slug}/settlement", retries=0)
        except PMError as exc:
            if exc.status in (401, 403):
                raise AccessRefused(str(exc)) from exc
            if exc.status == 404:
                return "not_found", None
            if exc.status == 429:
                limiter.pause(min(300, 15 * 2 ** attempt))
            elif exc.status is None or exc.status >= 500:
                limiter.pause(min(30, 2 ** attempt))
            else:
                return "error", None
            continue
        raw = reply.get("settlement") if isinstance(reply, dict) else None
        if raw is None:
            return "none", None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return "error", None
        return ("settled", value) if 0 <= value <= 1 else ("error", None)
    return "error", None


def reference_settlements(conn):
    """Values the exchange already gave the bot, by market. Conflicting markets are dropped."""
    seen = {}
    for slug, value in conn.execute(
            "SELECT market_slug,exchange_settlement FROM evaluated_legs WHERE exchange_settlement IS NOT NULL "
            "UNION SELECT market_slug,settlement FROM legs WHERE settlement IS NOT NULL"):
        seen.setdefault(slug, set()).add(value)
    conflicts = sum(len(v) > 1 for v in seen.values())
    return {slug: next(iter(v)) for slug, v in seen.items() if len(v) == 1}, conflicts


def agreement(reference, fetched):
    compared = [(value, fetched[slug]) for slug, value in reference.items() if fetched.get(slug) is not None]
    same = sum(abs(a - b) < 1e-6 for a, b in compared)
    return same, len(compared)


def fetch_all(conn, slugs, client_factory, limiter, label):
    done = {row[0] for row in conn.execute("SELECT market_slug FROM market_settlements")}
    todo = [slug for slug in slugs if slug not in done]
    print(f"{label}: {len(slugs)} markets, {len(todo)} still to fetch", flush=True)
    local, stop, errors, finished, streak = threading.local(), threading.Event(), 0, 0, 0

    def job(slug):
        if stop.is_set():
            return slug, "skipped", None
        if not hasattr(local, "client"):
            local.client = client_factory()
        try:
            return (slug, *fetch_settlement(local.client, slug, limiter))
        except AccessRefused:
            stop.set()
            raise

    with ThreadPoolExecutor(WORKERS) as pool:
        for start in range(0, len(todo), 200):
            rows = []
            try:
                for slug, status, value in pool.map(job, todo[start:start + 200]):
                    if status in ("error", "skipped"):
                        errors += 1
                        streak += 1
                    else:
                        streak = 0
                        rows.append((slug, value, status, datetime.now(timezone.utc).isoformat()))
            finally:
                conn.executemany("INSERT OR REPLACE INTO market_settlements VALUES(?,?,?,?)", rows)
                conn.commit()
            finished += len(rows)
            if (start // 200) % 5 == 0:
                print(f"{datetime.now(timezone.utc):%H:%M:%S} {label}: {finished}/{len(todo)} saved, {errors} errors", flush=True)
            if streak >= 200:
                raise AccessRefused("200 lookups in a row failed; stopping")
    print(f"{label}: done, {finished} saved, {errors} errors", flush=True)
    return errors


def run(db_path, client_factory, limiter=None):
    conn = sqlite3.connect(db_path, timeout=60)
    conn.execute(SCHEMA)
    conn.commit()
    limiter = limiter or RateLimiter(REQUESTS_PER_SECOND)
    try:
        reference, conflicts = reference_settlements(conn)
        errors = fetch_all(conn, sorted(reference), client_factory, limiter, "validation")
        fetched = dict(conn.execute("SELECT market_slug,settlement FROM market_settlements"))
        same, compared = agreement(reference, fetched)
        share = same / compared if compared else 0
        print(f"VALIDATION: {same}/{compared} agree ({share:.2%}); {len(reference) - compared} without a value now; "
              f"{conflicts} markets had conflicting stored values", flush=True)
        if share < REQUIRED_AGREEMENT:
            print("STOPPED: agreement below 99%", flush=True)
            return 4
        backlog = [r[0] for r in conn.execute(
            "SELECT DISTINCT market_slug FROM evaluated_legs WHERE settled_at IS NULL ORDER BY tip_time,market_slug")]
        errors += fetch_all(conn, backlog, client_factory, limiter, "backlog")
    except AccessRefused as exc:
        print(f"STOPPED: exchange refused access: {exc}", flush=True)
        return 3
    finally:
        conn.close()
    return 2 if errors else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=str(Path(__file__).resolve().parent.parent / "data" / "parlaybot.db"))
    args = parser.parse_args()
    sys.exit(run(args.db, PolymarketUS))
