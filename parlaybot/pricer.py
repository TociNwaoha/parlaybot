"""Pricer: the "no trade" gate.

Inputs per parlay: the picker's joint probability, and each leg's live price.
  market_p_indep  = product of leg prices (what the parlay costs if legs were
                    independent; this is also our pre-RFQ estimate of the combo price)
  p_used          = SHRINK * p_model + (1 - SHRINK) * market_p_indep
                    LLM probabilities are not calibrated; until the logger proves
                    otherwise, half the weight goes to the market.
  fee(p)          = COMBO_FEE_RATE * p * (1 - p) per contract
                    ASSUMPTION: Polymarket US says combos use "a separate fee curve";
                    the exact formula was not available. Set COMBO_FEE_RATE from the
                    live fee schedule before trading size.
  limit_price     = highest price L where p_used - L - fee(L) >= MIN_EDGE

The executor will never pay more than limit_price, whatever the quote says.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class Priced:
    ok: bool
    reason: str
    market_p_indep: float | None = None
    p_used: float | None = None
    indicative_price: float | None = None
    limit_price: float | None = None
    fee_est: float | None = None
    edge_est: float | None = None
    qty: int = 0


def fee(rate: float, p: float) -> float:
    return rate * p * (1 - p)


def phase1_fee(rate: float, p: float, *, single: bool = False) -> float:
    """Conservative per-contract fee: published highest tier, rounded up per fill.

    Actual fees depend on the account's tier and execution splits; a manual exchange
    override can differ. Rounding each contract up protects the configured stake cap.
    """
    theta = max(rate, .095)
    raw = theta * p * (1 - p) if single else p * (theta * (1 - p) + .06 * (1 - p) ** 4)
    return math.ceil(raw * 100 - 1e-12) / 100


def max_price_for_edge(p_used: float, rate: float, min_edge: float, tick: float = 0.01, fee_func=fee) -> float | None:
    best = None
    steps = int(round(1 / tick))
    for i in range(1, steps):
        L = round(i * tick, 4)
        if p_used - L - fee_func(rate, L) >= min_edge - 1e-12:
            best = L
        else:
            break
    return best


def price(p_joint: float, leg_prices: list[float | None], *, shrink: float, fee_rate: float,
          min_edge: float, min_price: float, max_price: float, stake_usd: float,
          tick: float = 0.01, fee_func=fee) -> Priced:
    if any(p is None or not (0 < p < 1) for p in leg_prices):
        return Priced(False, "a leg has no live price")
    indep = math.prod(leg_prices)
    p_used = shrink * p_joint + (1 - shrink) * indep
    out = Priced(False, "", market_p_indep=round(indep, 4), p_used=round(p_used, 4),
                 indicative_price=round(indep, 4))

    if not (min_price <= indep <= max_price):
        out.reason = f"indicative price {indep:.3f} outside target {min_price:.2f}-{max_price:.2f}"
        return out

    limit = max_price_for_edge(p_used, fee_rate, min_edge, tick, fee_func)
    if limit is None:
        out.reason = f"no price gives {min_edge:.0%} edge at p_used {p_used:.3f}"
        return out
    out.limit_price = limit
    out.fee_est = round(fee_func(fee_rate, indep), 4)
    out.edge_est = round(p_used - indep - out.fee_est, 4)

    if limit < indep:
        out.reason = (f"limit {limit:.2f} is below indicative {indep:.3f}: "
                      f"edge at market price is {out.edge_est:+.3f}, need {min_edge:+.3f}")
        return out

    qty = int(stake_usd // limit)
    if qty < 1:
        out.reason = f"stake ${stake_usd} buys zero contracts at {limit}"
        return out
    out.qty = qty
    out.ok = True
    out.reason = "edge clears gate"
    return out


def watchlist_edge(pr, strategy, fee_rate, fee_func, prior_reasons):
    """Return hypothetical edge only if the edge gate alone blocked the pick."""
    if prior_reasons or pr.ok or pr.p_used is None or pr.indicative_price is None:
        return None
    if not strategy.min_combo_price <= pr.indicative_price <= strategy.max_combo_price:
        return None
    if not (pr.reason.startswith("limit ") or pr.reason.startswith("no price gives")):
        return None
    edge = pr.p_used - pr.indicative_price - fee_func(fee_rate,pr.indicative_price)
    return edge if 0 <= edge < strategy.min_edge else None
