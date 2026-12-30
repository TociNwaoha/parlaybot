"""Hit count v1 on past props, using Polymarket's own ask history. `prices` collects, `results` scores. Read-only public API."""
import json
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from parlaybot.hit_count_rules import (BANDS, CHECK_TIMES, ET, LOWER_FEE, STANDARD_FEE, STATS, VERSION, History, main_spread, price_ok, rules_hash, score, spread_reason)
from parlaybot.pm_client import PMError, PolymarketUS

FOLDER = BASE / "data" / "hit-count-test"
SEEN, HOLDOUT = (date(2026, 11, 20), date(2026, 12, 2)), (date(2026, 12, 3), date(2026, 12, 29))
MAX_AGE = 600
SPREAD_MARKET = "basketball_team_full_game_spread"


class Fetcher:
    def __init__(self):
        self.pm, self.next_at, self.failed = PolymarketUS("", ""), 0.0, 0

    def get(self, path, **query):
        for attempt in range(6):
            time.sleep(max(0, self.next_at - time.monotonic()))
            self.next_at = time.monotonic() + 0.125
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

    def points(self, slug, start, end):
        reply = self.get("/v1/price-history", **{"symbol": slug, "timestamp.startTimestamp": start, "timestamp.endTimestamp": end, "fidelity": 1})
        return None if reply is None else reply.get("history") or []


def at_checks(points, checks):
    """The last point at or before each check, no more than ten minutes old."""
    out = []
    for check in checks:
        moment = int(check.timestamp())
        usable = [p for p in points if moment - MAX_AGE <= p["timestamp"] <= moment]
        last = max(usable, key=lambda p: p["timestamp"]) if usable else None
        out.append(None if last is None else (round(float(last.get("longPrice") or 0), 4) or None, round(float(last.get("shortPrice") or 0), 4) or None, last["timestamp"]))
    return out


def load():
    study = sqlite3.connect(f"file:{BASE / 'data/polymarket-study/study.db'}?mode=ro", uri=True)
    games = study.execute("SELECT slug,start_time,finished,away,home FROM games WHERE preseason=0").fetchall()
    props = study.execute("SELECT p.game_slug,p.player,p.team,p.stat,p.line,p.yes,p.market_slug FROM props p JOIN games g ON g.slug=p.game_slug WHERE g.preseason=0").fetchall()
    return History(games, [p[:6] for p in props]), props


def checks_for(tip):
    day = tip.astimezone(ET).date()
    return [c for c in (datetime.combine(day, t, ET) for t in CHECK_TIMES) if c < tip]


def candidates():
    """Every prop in both periods, with rules 3 and 4 applied. No result of the prop itself is read here."""
    history, props = load()
    reasons, chosen = Counter(), []
    for game, player, team, stat, line, yes, slug in props:
        tip = history.games[game][0]
        day = tip.astimezone(ET).date()
        period = "seen" if SEEN[0] <= day <= SEEN[1] else "holdout" if HOLDOUT[0] <= day <= HOLDOUT[1] else None
        if period is None or stat not in STATS:
            continue
        checks = checks_for(tip)
        if not checks:
            reasons[period, "tipped before the first check"] += 1
            continue
        reason, details = history.judge(player, team, stat, line, checks[0])
        reasons[period, reason] += 1
        if reason == "ok":
            chosen.append({"slug": slug, "game": game, "player": player, "team": team, "stat": stat, "line": line, "yes": yes, "tip": tip, "checks": checks, "period": period, **details})
    return reasons, chosen


def connect():
    conn = sqlite3.connect(FOLDER / "history.db", timeout=60)
    conn.executescript("""CREATE TABLE IF NOT EXISTS prices(market_slug TEXT PRIMARY KEY, checks TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS spreads(game_slug TEXT PRIMARY KEY, checks TEXT NOT NULL);""")
    return conn


def collect():
    conn, fetch = connect(), Fetcher()
    _, chosen = candidates()
    done = {r[0] for r in conn.execute("SELECT market_slug FROM prices")}
    print(datetime.now(timezone.utc).strftime("%H:%M:%S"), len(chosen), "props pass the hit rules,", len(done), "prices already saved", flush=True)
    for number, prop in enumerate(chosen):
        if prop["slug"] in done:
            continue
        points = fetch.points(prop["slug"], int(prop["checks"][0].timestamp()) - MAX_AGE, int(prop["checks"][-1].timestamp()))
        if points is not None:
            with conn:
                conn.execute("INSERT OR REPLACE INTO prices VALUES(?,?)", (prop["slug"], json.dumps(at_checks(points, prop["checks"]))))
        if number % 500 == 0:
            print(datetime.now(timezone.utc).strftime("%H:%M:%S"), "prices", number, flush=True)
    saved = {s: json.loads(c) for s, c in conn.execute("SELECT * FROM prices")}
    needed = {}
    for prop in chosen:
        if prop["stat"] in ("PTS", "PRA") and any(p and price_ok(p[0]) for p in saved.get(prop["slug"], [])):
            needed[prop["game"]] = prop["checks"]
    done = {r[0] for r in conn.execute("SELECT game_slug FROM spreads")}
    print(len(needed), "games need a spread", flush=True)
    for number, (game, checks) in enumerate(sorted(needed.items())):
        if game in done:
            continue
        event = fetch.get("/v1/events/slug/" + game)
        event = (event or {}).get("event", event)
        if not event:
            fetch.failed += event is not None
            continue
        lines, complete = [[] for _ in checks], True
        for market in event.get("markets") or []:
            if market.get("sportsMarketType") != SPREAD_MARKET:
                continue
            for side in market.get("marketSides") or []:
                text = str(side.get("description") or "")
                if re.fullmatch(r"-\d+(\.\d+)?", text):
                    favorite = (side.get("team") or {}).get("name")
                    points = fetch.points(market["slug"], int(checks[0].timestamp()) - MAX_AGE, int(checks[-1].timestamp()))
                    if points is None:
                        complete = False
                        continue
                    for index, price in enumerate(at_checks(points, checks)):
                        if price:
                            lines[index].append((abs(float(text)), favorite, price[0], price[1]))
        if complete:
            with conn:
                conn.execute("INSERT OR REPLACE INTO spreads VALUES(?,?)", (game, json.dumps([main_spread(x) for x in lines])))
        if number % 25 == 0:
            print(datetime.now(timezone.utc).strftime("%H:%M:%S"), "spreads", number, flush=True)
    print("DONE failed", fetch.failed, flush=True)


def line_for(label, rows):
    main, low = score(rows, STANDARD_FEE), score(rows, LOWER_FEE)
    if not main["settled"]:
        return f"| {label} | 0 | | | | | | | {main['void_or_fractional']} |"
    span = lambda r: f"{r['edge'] * 100:+.1f} ({r['low'] * 100:+.1f} to {r['high'] * 100:+.1f})" if "low" in r else f"{r['edge'] * 100:+.1f}"
    return (f"| {label} | {main['settled']} | {main['games']} | {main['hit_rate'] * 100:.1f}% | {main['price'] * 100:.1f} | {main['fee'] * 100:.1f} | {span(main)} | {span(low)} | {main['void_or_fractional']} |")


def results():
    conn = connect()
    reasons, chosen = candidates()
    prices = {s: json.loads(c) for s, c in conn.execute("SELECT * FROM prices")}
    spreads = {s: json.loads(c) for s, c in conn.execute("SELECT * FROM spreads")}
    missing = [p["slug"] for p in chosen if p["slug"] not in prices]
    if missing:
        sys.exit(f"STOPPED: {len(missing)} prices were never collected; no results computed")
    entries, tally, late = defaultdict(list), defaultdict(Counter), 0
    for prop in chosen:
        seen_reasons = []
        for index, check in enumerate(prop["checks"]):
            price = prices[prop["slug"]][index]
            if price is None or price[0] is None:
                seen_reasons.append("no price at the check")
                continue
            if not price_ok(price[0]):
                seen_reasons.append("price outside 55-93 cents")
                continue
            if prop["stat"] in ("PTS", "PRA") and prop["game"] not in spreads:
                sys.exit(f"STOPPED: spread for {prop['game']} was never collected; no results computed")
            favorite, margin = spreads[prop["game"]][index] if prop["game"] in spreads else (None, None)
            reason = spread_reason(prop["stat"], prop["team"], favorite, margin)
            if reason:
                seen_reasons.append(reason)
                continue
            late += price[2] >= prop["tip"].timestamp()
            entries[prop["period"]].append({**prop, "ask": price[0], "check": index})
            break
        else:
            tally[prop["period"]][seen_reasons[-1]] += 1
    out = [f"# {VERSION}: historical test", "", f"Rules hash {rules_hash()}", f"Prices taken at or after tip-off: {late}", ""]
    for period, title in (("holdout", "Main holdout, Dec 3-29"), ("seen", "Already-seen data, Nov 20-Dec 2")):
        found = entries[period]
        row = lambda group: [(e["game"], e["ask"], e["yes"]) for e in group]
        out += [f"## {title}", "", "| Group | n | Games | Hit rate | Ask c | Fee c | Edge c, 0.11 fee (95%) | Edge c, 0.0695 fee (95%) | Void/fractional |", "|---|---|---|---|---|---|---|---|---|", line_for("All", row(found))]
        out += [line_for(stat, row([e for e in found if e["stat"] == stat])) for stat in STATS]
        out += [line_for(name + "c", row([e for e in found if low - 1e-6 <= e["ask"] < high - 1e-6])) for low, high, name in BANDS]
        out += [line_for(name + " ET entry", row([e for e in found if e["checks"][e["check"]].strftime("%H:%M") == name])) for name in ("12:15", "17:45")]
        out += ["", "All props: " + str({r: n for (p, r), n in reasons.most_common() if p == period}), "Passed the hit rules but not entered: " + str(dict(tally[period])), ""]
    text = "\n".join(out)
    (FOLDER / "historical-results.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    {"prices": collect, "results": results}[sys.argv[1]]()
