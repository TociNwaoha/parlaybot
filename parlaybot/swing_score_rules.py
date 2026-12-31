"""Swing v2: buy a favorite that is really behind on the scoreboard, sell on the comeback. See docs/research/swing-v2-rules.md."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .swing_rules import STANDARD_FEE, fee, target_price

VERSION = "Swing v2"
FAVORITE, DEFICIT, MIN_DROP, MIN_ASK = (0.65, 0.90), (6, 14), 0.05, 0.45
TARGET, GIVE_UP, FIRST_MINUTES = 0.10, 20, 6
SCREEN_DAYS, DECISION_TRADES = 42, 100
# The feed writes breaks as "End Q1" with no clock. The break after the first quarter is inside the buy window; halftime is not.
QUARTERS = {"Q1": 1, "END Q1": 1, "Q2": 2, "END Q2": 2.5, "HT": 2.5, "Q3": 3, "END Q3": 3, "Q4": 4}


@dataclass(frozen=True)
class Tick:
    at: int                     # unix seconds
    period: str | None
    clock: str | None           # time left in the quarter
    lead: int | None            # favorite's score minus the other team's
    ask: float | None
    bid: float | None


def minutes_left(clock):
    match = re.fullmatch(r"(\d+):(\d\d)(?:\.\d+)?", clock or "")
    return int(match[1]) + int(match[2]) / 60 if match else None


def _quarter(tick):
    text = (tick.period or "").upper()
    return QUARTERS.get(text, 5 if text.startswith("OT") else None)


def _signal(tick, before):
    quarter, left = _quarter(tick), minutes_left(tick.clock)
    if (tick.period or "").upper() == "END Q1":
        left = 0
    if quarter not in (1, 2) or left is None or (quarter == 1 and left > 12 - FIRST_MINUTES):
        return False
    return (tick.lead is not None and tick.ask is not None and DEFICIT[0] <= -tick.lead <= DEFICIT[1]
            and tick.ask >= MIN_ASK - 1e-9 and before - tick.ask >= MIN_DROP - 1e-9)


def trade(ticks, tip: int, won, rate: float = STANDARD_FEE):
    """One trade per game, or None. `won` is 1 or 0 for the favorite, None if unknown."""
    early = [t for t in ticks if tip - 900 <= t.at <= tip and t.ask is not None]
    if not early or not FAVORITE[0] - 1e-9 <= early[-1].ask <= FAVORITE[1] + 1e-9:
        return None
    before, bought = early[-1].ask, None
    for i, tick in enumerate(ticks):
        if tick.at <= tip or not _signal(tick, before):
            continue
        later = next((j for j in range(i + 1, len(ticks)) if ticks[j].at >= tick.at + 50), None)
        if later is not None and ticks[later].at <= tick.at + 180 and _signal(ticks[later], before):
            bought = later
            break
    if bought is None:
        return None
    ask = ticks[bought].ask
    cost = ask + fee(ask, rate)
    goal, leaving, sold, how = target_price(cost, TARGET, rate), None, None, None
    for tick in ticks[bought + 1:]:
        if leaving and tick.bid is not None and tick.at >= leaving[0] + 50:
            sold, how = tick.bid, leaving[1]
            break
        if not leaving and goal is not None and tick.bid is not None and tick.bid >= goal - 1e-9:
            sold, how = goal, "target"
            break
        if not leaving and tick.lead is not None and -tick.lead >= GIVE_UP:
            leaving = (tick.at, "down 20")
        elif not leaving and (_quarter(tick) or 0) >= 4:
            leaving = (tick.at, "third quarter over")
    if sold is None:
        if won is None:
            return None
        proceeds, sold, how = won, won, "settled"
    else:
        proceeds = sold - fee(sold, rate)
    return {"before": before, "deficit": -ticks[bought].lead, "quarter": _quarter(ticks[bought]), "buy": ask, "cost": cost, "sell": sold,
            "how": how, "profit": proceeds - cost, "hold_profit": None if won is None else won - cost}
