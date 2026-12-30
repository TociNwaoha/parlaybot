"""Swing v1 on past NBA games. `collect` saves moneyline prices, `results` scores them. Read-only public Polymarket US API."""
import itertools
import json
import re
import sqlite3
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from parlaybot.markets import _parse_time, classify
from parlaybot.pm_client import PMError, PolymarketUS, amount
from parlaybot.swing_rules import LOWER_FEE, STANDARD_FEE, Quote, Rules, summary, trade

FOLDER = BASE / "data" / "swing-test"
FIRST, SPLIT, LAST = date(2026, 10, 20), date(2026, 12, 1), date(2026, 12, 29)
DROPS, TARGETS, STOPS, TIME_STOPS = ((.06, .12), (.10, .20), (.15, .30)), (.05, .10, .20), (.12, None), (75, 130)
MIN_SEARCH_TRADES = 40


class Fetcher:
    def __init__(self):
        self.pm, self.failed = PolymarketUS("", ""), 0

    def get(self, path, **query):
        for attempt in range(6):
            time.sleep(0.2)
            try:
                return self.pm._request("GET", path, query=query or None, retries=0)
            except PMError as exc:
                if exc.status in (401, 403):
                    sys.exit(f"STOPPED: refused access: {exc}")
                if exc.status == 404:
                    return {}
                time.sleep(min(60, (15 if exc.status == 429 else 1) * 2 ** attempt))
        self.failed += 1
        return None


def connect():
    FOLDER.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(FOLDER / "swing.db")
    conn.execute("""CREATE TABLE IF NOT EXISTS games(slug TEXT PRIMARY KEY, title TEXT, tip INTEGER, day TEXT, market TEXT,
                    long_team TEXT, long_settled REAL, points TEXT)""")
    return conn


def slugs(fetch):
    found, day = {}, FIRST
    while day <= LAST + timedelta(days=1):
        for offset in range(0, 1000, 50):
            reply = fetch.get("/v1/events", limit=50, offset=offset, tagSlug="nba", startTimeMin=f"{day}T00:00:00Z",
                              startTimeMax=f"{day + timedelta(days=1)}T00:00:00Z")
            if reply is None:
                sys.exit(f"STOPPED: could not list games on {day}")
            page = reply.get("events") or []
            found.update({e["slug"]: e.get("startTime") for e in page})
            if len(page) < 50:
                break
        day += timedelta(days=1)
    return sorted(s for s in found if re.fullmatch(r"nba-[a-z]+-[a-z]+-\d{4}-\d\d-\d\d", s) and "-lead-" not in s and s[-10:] <= LAST.isoformat())


def collect():
    conn, fetch = connect(), Fetcher()
    done, skipped = {r[0] for r in conn.execute("SELECT slug FROM games")}, Counter()
    games = slugs(fetch)
    print(len(games), "games listed,", len(done), "already saved", flush=True)
    for number, slug in enumerate(games):
        if slug in done:
            continue
        reply = fetch.get("/v1/events/slug/" + slug)
        event = (reply or {}).get("event", reply) or {}
        tip = _parse_time(event.get("startTime"))
        if tip is None or not event.get("ended"):
            skipped["not finished or unreadable"] += 1
            continue
        if any("preseason" in (t.get("slug") or "") for t in event.get("tags") or []):
            skipped["preseason"] += 1
            continue
        market = next((m for m in event.get("markets") or [] if classify(m) == ("moneyline", None)), None)
        long_side = next((s for s in (market or {}).get("marketSides") or [] if s.get("long")), None)
        if long_side is None:
            skipped["no moneyline"] += 1
            continue
        start = int(tip.timestamp())
        reply = fetch.get("/v1/price-history", **{"symbol": market["slug"], "timestamp.startTimestamp": start - 900,
                          "timestamp.endTimestamp": start + 4 * 3600, "fidelity": 1})
        if reply is None:
            skipped["price request failed"] += 1
            continue
        points = [(p["timestamp"], amount(p.get("longPrice")), amount(p.get("shortPrice"))) for p in reply.get("history") or []]
        with conn:
            conn.execute("INSERT OR REPLACE INTO games VALUES(?,?,?,?,?,?,?,?)", (slug, event.get("title"), start, slug[-10:], market["slug"],
                         (long_side.get("team") or {}).get("name"), amount(long_side.get("price")), json.dumps(sorted(points))))
        if number % 50 == 0:
            print(datetime.now(timezone.utc).strftime("%H:%M:%S"), number, slug, len(points), flush=True)
    print("DONE", conn.execute("SELECT COUNT(*), MIN(day), MAX(day) FROM games").fetchone(), dict(skipped), "failed", fetch.failed)


def quotes(points, long_is_favorite):
    """The favorite's ask, and its bid as one minus the other side's ask."""
    ok = lambda v: v is not None and 0 < v < 1
    out = []
    for at, long, short in points:
        ask, other = (long, short) if long_is_favorite else (short, long)
        out.append(Quote(at, ask if ok(ask) else None, round(1 - other, 4) if ok(other) else None))
    return out


def load():
    """Both sides of every game; only a side priced 65-85 cents before tip can be the favorite, so at most one trades."""
    rows = []
    for slug, tip, day, settled, points in connect().execute("SELECT slug,tip,day,long_settled,points FROM games ORDER BY day,slug"):
        points = json.loads(points)
        for is_long in (True, False):
            final = None if settled not in (0, 1) else settled if is_long else 1 - settled
            rows.append((slug, day, tip, final, quotes(points, is_long)))
    return rows


def run(rows, rules=Rules(), rate=STANDARD_FEE):
    out = []
    for slug, day, tip, final, q in rows:
        t = trade(q, tip, final, rules, rate)
        if t:
            out.append({"game": slug, "day": day, "won": final, **t})
    return out


def cents(profits):
    s = summary(profits)
    if not s["n"]:
        return "no trades"
    span = f" ({s['low'] * 100:+.1f} to {s['high'] * 100:+.1f})" if "low" in s else ""
    return f"{s['mean'] * 100:+.1f}{span}"


def table(rows, rules):
    out = ["| Games | Trades | Made money | Avg buy | Target / stop / time / settled | Avg win | Avg loss | Profit per contract, 0.11 fee (95%) | 0.0695 fee | No fee | Held to the end, 0.11 fee |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, keep in (("Early", lambda d: d < SPLIT.isoformat()), ("Later", lambda d: d >= SPLIT.isoformat()), ("All", lambda d: True)):
        part = [r for r in rows if keep(r[1])]
        done = run(part, rules)
        if not done:
            out.append(f"| {name} | 0 | | | | | | | | | |")
            continue
        profit, how = [t["profit"] for t in done], Counter(t["how"] for t in done)
        mean = lambda v: f"{sum(v) / len(v) * 100:+.1f}" if v else "-"
        out.append(f"| {name} | {len(done)} | {sum(p > 0 for p in profit) / len(done) * 100:.0f}% | {sum(t['buy'] for t in done) / len(done) * 100:.1f} | "
                   f"{how['target']} / {how['stop']} / {how['time']} / {how['settled']} | {mean([p for p in profit if p > 0])} | {mean([p for p in profit if p <= 0])} | "
                   f"{cents(profit)} | {cents([t['profit'] for t in run(part, rules, LOWER_FEE)])} | {cents([t['profit'] for t in run(part, rules, 0)])} | "
                   f"{cents([t['hold_profit'] for t in done if t['hold_profit'] is not None])} |")
    return out


def results():
    rows = load()
    early = [r for r in rows if r[1] < SPLIT.isoformat()]
    tried = []
    for drop, target, stop, time_stop in itertools.product(DROPS, TARGETS, STOPS, TIME_STOPS):
        rules = Rules(drop=drop, target=target, stop=stop, time_stop=time_stop)
        profit = [t["profit"] for t in run(early, rules)]
        if profit:
            tried.append((sum(profit) / len(profit), len(profit), rules))
    out = ["# Swing v1: past games", "", f"{len(rows) // 2} games. Profit in cents per contract.", "", "## Main rules", "", *table(rows, Rules())]
    allowed = sorted((t for t in tried if t[1] >= MIN_SEARCH_TRADES), key=lambda t: -t[0])
    out += ["", f"## Search on early games: {len(tried)} versions, {sum(t[0] > 0 for t in tried)} above zero", ""]
    if allowed:
        out += [f"Best early version: {allowed[0][2]}", "", *table(rows, allowed[0][2]), "", "| Early profit c | Trades | Version |", "|---|---|---|"]
        out += [f"| {m * 100:+.1f} | {n} | drop {r.drop}, target {r.target}, stop {r.stop}, time {r.time_stop} |" for m, n, r in allowed]
    text = "\n".join(out)
    (FOLDER / "results.md").write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    {"collect": collect, "results": results}[sys.argv[1]]()
