"""Leg-edge report from exchange settlements. Definitions were set in writing before this report was run;
partial results for 3,284 earlier-settled rows had already been seen during the audit.

Unit      one market + side, using the first observation with observed_at < tip-off (its price and tier)
Hit       exchange settlement for that side equal to 1; 0 is a miss
Excluded  fractional settlements (0 < value < 1: voids and pushes) and markets with no settlement, counted apart
Fee       0.0695 * p * (1 - p) per contract, single-leg taker rate
Edge      hit rate - average price - average fee
Range     95% percentile interval, 10,000 bootstrap resamples of whole games, seed 20261229
Date      Eastern date of tip-off
"""
from __future__ import annotations

import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from random import Random
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from settle_backlog import side_value

FEE_RATE, RESAMPLES, SEED = 0.0695, 10_000, 20261229
BANDS = [(0, .5, "under .50"), (.5, .6, ".50-.60"), (.6, .7, ".60-.70"), (.7, .8, ".70-.80"),
         (.8, .9, ".80-.90"), (.9, .95, ".90-.95"), (.95, 1.01, ".95+")]
PERIODS = [("All", "2026-11-20", "2026-12-02"), ("Nov 20-26", "2026-11-20", "2026-11-26"),
           ("Nov 27-Dec 2", "2026-11-27", "2026-12-02")]
ET = ZoneInfo("America/New_York")


def moment(text):
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def band(price):
    return next(name for low, high, name in BANDS if low <= price < high)


def load(conn):
    first, late_rows, all_keys, bad_price = {}, 0, set(), 0
    for slug, side, event, tip, seen, price, tier, stat in conn.execute(
            "SELECT market_slug,side,event_slug,tip_time,observed_at,price,tier,stat FROM evaluated_legs ORDER BY observed_at,id"):
        key = (slug, side)
        all_keys.add(key)
        if moment(seen) >= moment(tip):
            late_rows += 1
            continue
        if price is None or not 0 < price < 1:
            bad_price += 1
            continue
        first.setdefault(key, dict(event=event, date=moment(tip).astimezone(ET).date().isoformat(),
                                   price=price, tier=tier, stat=stat))
    settled = {slug: (value, status) for slug, value, status in
               conn.execute("SELECT market_slug,settlement,status FROM market_settlements")}
    for (slug, side), leg in first.items():
        value, status = settled.get(slug, (None, "not fetched"))
        leg["value"], leg["status"] = side_value(value, side), status
    return list(first.values()), dict(late_rows=late_rows, bad_price=bad_price, total=len(all_keys),
                                      late_only=len(all_keys) - len(first))


def summarise(legs, resamples=RESAMPLES):
    games = defaultdict(lambda: [0, 0.0])
    n = hits = 0
    price = fee = 0.0
    for leg in legs:
        if leg["value"] not in (0, 1):
            continue
        cost = FEE_RATE * leg["price"] * (1 - leg["price"])
        n += 1
        hits += leg["value"]
        price += leg["price"]
        fee += cost
        games[leg["event"]][0] += 1
        games[leg["event"]][1] += leg["value"] - leg["price"] - cost
    if not n:
        return None
    result = dict(n=n, games=len(games), hit=hits / n, price=price / n, fee=fee / n, edge=(hits - price - fee) / n, low=None, high=None)
    if len(games) > 1:
        groups, rng, draws = list(games.values()), Random(SEED), []
        for _ in range(resamples):
            picked = rng.choices(groups, k=len(groups))
            draws.append(sum(g[1] for g in picked) / sum(g[0] for g in picked))
        draws.sort()
        result["low"], result["high"] = draws[int(.025 * resamples)], draws[int(.975 * resamples) - 1]
    return result


def table(rows):
    out = ["| Group | n | Games | Hit rate | Avg price | Avg fee | Hit - price - fee | 95% range | Fractional | No settlement |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for name, legs in rows:
        s = summarise(legs)
        fractional = sum(l["value"] is not None and l["value"] not in (0, 1) for l in legs)
        missing = sum(l["value"] is None for l in legs)
        if s is None:
            out.append(f"| {name} | 0 | 0 | - | - | - | - | - | {fractional} | {missing} |")
            continue
        span = "-" if s["low"] is None else f"{s['low']:+.4f} to {s['high']:+.4f}"
        out.append(f"| {name} | {s['n']} | {s['games']} | {s['hit']:.4f} | {s['price']:.4f} | {s['fee']:.4f} | {s['edge']:+.4f} | {span} | {fractional} | {missing} |")
    return "\n".join(out)


def build(conn):
    legs, info = load(conn)
    statuses = defaultdict(int)
    for leg in legs:
        statuses[leg["status"]] += 1
    parts = ["# Leg edge report", f"Generated {datetime.now(ET):%Y-%m-%d %H:%M} ET", "```\n" + __doc__.strip() + "\n```",
             "## Data", f"- Distinct market + side: {info['total']}",
             f"- Rows excluded because the price was recorded at or after tip-off: {info['late_rows']}",
             f"- Rows excluded for a missing or impossible price: {info['bad_price']}",
             f"- Legs with no usable pre-tip price: {info['late_only']}",
             f"- Legs analysed: {len(legs)}; settlement status: " + ", ".join(f"{k} {v}" for k, v in sorted(statuses.items())),
             f"- Legs outside Nov 20-Dec 2: {sum(not '2026-11-20' <= l['date'] <= '2026-12-02' for l in legs)}"]
    for name, start, end in PERIODS:
        chosen = [l for l in legs if start <= l["date"] <= end]
        good = [l for l in chosen if l["tier"] in ("PURPLE", "GREEN")]
        pick = lambda key, value, rows=chosen: [l for l in rows if l[key] == value]
        parts += [f"## {name}", "### Main test and tiers", table(
            [("**Purple + green**", good)] + [(t.title(), pick("tier", t)) for t in ("PURPLE", "GREEN", "YELLOW", "RED")] + [("All legs", chosen)]),
            "### Purple + green by stat", table([(s, pick("stat", s, good)) for s in ("PTS", "REB", "AST", "PRA", "3PM")]),
            "### All tiers by stat", table([(s, pick("stat", s)) for s in ("PTS", "REB", "AST", "PRA", "3PM")]),
            "### All tiers by price band", table([(b[2], [l for l in chosen if band(l["price"]) == b[2]]) for b in BANDS]),
            "### Purple + green by price band", table([(b[2], [l for l in good if band(l["price"]) == b[2]]) for b in BANDS])]
    return "\n\n".join(parts) + "\n"


if __name__ == "__main__":
    base = Path(__file__).resolve().parent.parent
    connection = sqlite3.connect(f"file:{base / 'data' / 'parlaybot.db'}?mode=ro", uri=True)
    target = base / "data" / "reports" / "leg-edge.md"
    target.write_text(build(connection), encoding="utf-8")
    print(f"wrote {target}")
