"""How likely a prop is, worked out from the player's earlier games, and what Polymarket charges. No price goes into `Estimator`.

Polymarket settles "at least N" questions, so an earlier game is known as a range (15 to 19 points) and not
an exact number. For each player and stat this keeps every plausible average, weighs each one by how well it
explains the past ranges, and reads off how often the player should reach tonight's line. Newer games count more.

The settings were chosen on games through November 30, 2026: see docs/research/pick-engine-v1.md.
"""
from __future__ import annotations

import math
from functools import lru_cache

STATS = ("PTS", "REB", "AST", "PRA")
SPREAD = {"PTS": 10.0, "REB": 30.0, "AST": 50.0, "PRA": 16.0}   # how much a player varies from game to game; lower is wilder
USUAL = {"PTS": 10.0, "REB": 4.0, "AST": 2.5, "PRA": 17.0}      # starting guess before any game is seen
USUAL_WIDTH = 0.8
HALF_LIFE = 25                                                  # a game this many games ago counts half as much
MIN_GAMES = 8
TOP = 90
FEE_RATE = .11          # accounts under $10,000 a month, https://docs.polymarket.us/fees read December 31, 2026
AVERAGES = tuple(0.25 * (240 ** (i / 71)) for i in range(72))   # 0.25 to 60


@lru_cache(maxsize=None)
def _reach(stat):
    """reach[average index][n] = chance of at least n, for n from 0 to TOP."""
    size, table = SPREAD[stat], []
    for mean in AVERAGES:
        chance, tail, row = (size / (size + mean)) ** size, 1.0, []
        for n in range(TOP + 1):
            row.append(max(tail, 0.0))
            tail -= chance
            chance *= (n + size) / (n + 1) * mean / (size + mean)
        table.append(row)
    return table


class Estimator:
    """One player's stat, from ranges newest first: [(low, high)]; high may be infinite."""

    def __init__(self, stat, spans):
        self.stat, self.table, self.games = stat, _reach(stat), 0
        scores = [-.5 * (math.log(mean / USUAL[stat]) / USUAL_WIDTH) ** 2 for mean in AVERAGES]
        for age, (low, high) in enumerate(spans):
            if low <= 0 and high == math.inf:
                continue
            self.games += 1
            weight, low, high = .5 ** (age / HALF_LIFE), min(int(low), TOP), None if high >= TOP else int(high) + 1
            for i, row in enumerate(self.table):
                scores[i] += weight * math.log(max(row[low] - (row[high] if high is not None else 0.0), 1e-9))
        best = max(scores)
        weights = [math.exp(s - best) for s in scores]
        total = sum(weights)
        self.weights = [w / total for w in weights]

    @property
    def average(self):
        return sum(w * mean for w, mean in zip(self.weights, AVERAGES))

    def at_least(self, line):
        n = math.ceil(line)
        if n <= 0:
            return 1.0
        return sum(w * row[n] for w, row in zip(self.weights, self.table)) if n <= TOP else 0.0


def odds(p):
    p = min(max(p, .005), .995)
    return math.log(p / (1 - p))


def from_odds(x):
    return 1 / (1 + math.exp(-x))


def fee(price, legs, rate=FEE_RATE):
    """What Polymarket US charges per $1 contract: one formula for a single, another for a parlay."""
    if legs == 1:
        return rate * price * (1 - price)
    return price * (rate * (1 - price) + .06 * (1 - price) ** 4) + .60 * price ** 9 * (1 - price)
