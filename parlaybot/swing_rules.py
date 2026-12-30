"""Swing v1: buy an early-trailing favorite, sell on the comeback. Pure functions; see docs/research/swing-v1-rules.md."""
from __future__ import annotations

import math
from dataclasses import dataclass
from random import Random

VERSION = "Swing v1"
STANDARD_FEE, LOWER_FEE = 0.11, 0.0695
RESAMPLES, SEED = 10_000, 20261230
MINUTE = 60


@dataclass(frozen=True)
class Rules:
    favorite: tuple = (0.65, 0.85)      # pre-game ask
    window: tuple = (10, 75)            # minutes after the listed tip-off
    drop: tuple = (0.10, 0.20)          # below the pre-game ask
    min_ask: float = 0.45
    target: float = 0.10                # net gain on money spent
    stop: float | None = 0.12           # below the buy price
    time_stop: int = 130                # minutes after the listed tip-off


@dataclass(frozen=True)
class Quote:
    at: int                             # unix seconds
    ask: float | None                   # to buy the favorite
    bid: float | None                   # to sell it


def fee(price: float, rate: float) -> float:
    return rate * price * (1 - price)


def pregame(quotes, tip: int, max_age: int = 600):
    """The last quote with an ask at or before tip-off, no more than ten minutes old."""
    usable = [q for q in quotes if tip - max_age <= q.at <= tip and q.ask is not None]
    return usable[-1].ask if usable else None


def target_price(cost: float, gain: float, rate: float):
    """Lowest whole-cent sale price whose proceeds after the fee reach cost x (1 + gain). None if 99 cents is not enough."""
    for cents in range(1, 100):
        price = cents / 100
        if price - fee(price, rate) >= cost * (1 + gain) - 1e-9:
            return price
    return None


def _between(value, low_high):
    return low_high[0] - 1e-9 <= value <= low_high[1] + 1e-9


def find_buy(quotes, tip: int, rules: Rules):
    """(index, ask) of the fill, one to three minutes after the first signal that can still be filled in range."""
    before = pregame(quotes, tip)
    if before is None or not _between(before, rules.favorite):
        return None
    def in_range(q):
        return q.ask is not None and q.ask >= rules.min_ask - 1e-9 and _between(before - q.ask, rules.drop)
    for i, q in enumerate(quotes):
        if not tip + rules.window[0] * MINUTE <= q.at <= tip + rules.window[1] * MINUTE or not in_range(q):
            continue
        later = next((j for j in range(i + 1, len(quotes)) if quotes[j].at >= q.at + MINUTE), None)
        if later is not None and quotes[later].at <= q.at + 3 * MINUTE and in_range(quotes[later]):
            return later, quotes[later].ask
    return None


def trade(quotes, tip: int, settlement, rules: Rules = Rules(), rate: float = STANDARD_FEE):
    """One finished trade as a dict, or None when nothing was bought or its result is unknown."""
    buy = find_buy(quotes, tip, rules)
    if buy is None:
        return None
    index, ask = buy
    cost = ask + fee(ask, rate)
    goal = target_price(cost, rules.target, rate)
    sold = how = when = None
    stopping = None                     # time the stop was hit
    for q in quotes[index + 1:]:
        if q.bid is None:
            continue
        if stopping is not None:
            if q.at >= stopping + MINUTE:
                sold, how, when = q.bid, "stop", q.at
                break
            continue
        if q.at >= tip + rules.time_stop * MINUTE:
            sold, how, when = q.bid, "time", q.at
            break
        if goal is not None and q.bid >= goal - 1e-9:
            sold, how, when = goal, "target", q.at          # a resting sale fills at its own price, never better
            break
        if rules.stop is not None and q.bid <= ask - rules.stop + 1e-9:
            stopping = q.at
    if sold is None:
        if settlement is None:
            return None
        sold, how, proceeds = settlement, "settled", settlement
    else:
        proceeds = sold - fee(sold, rate)
    return {"buy": ask, "cost": cost, "sell": sold, "how": how, "profit": proceeds - cost, "bought_at": quotes[index].at,
            "minutes": None if when is None else (when - quotes[index].at) / 60,
            "hold_profit": None if settlement is None else settlement - cost}


def summary(profits, resamples: int = RESAMPLES) -> dict:
    """Mean profit per contract and its 95% range. One trade per game, so resampling trades resamples games."""
    n = len(profits)
    if not n:
        return {"n": 0}
    out = {"n": n, "mean": sum(profits) / n, "wins": sum(p > 0 for p in profits) / n}
    if n > 1:
        rng = Random(SEED)
        draws = sorted(sum(rng.choices(profits, k=n)) / n for _ in range(resamples))
        out.update(low=draws[math.floor(.025 * resamples)], high=draws[math.ceil(.975 * resamples) - 1])
    return out
