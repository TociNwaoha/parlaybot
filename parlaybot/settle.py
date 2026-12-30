"""Settlement + calibration report.

A combo contract pays the product of its legs' YES settlements (each in [0,1];
a 50/50-resolved leg makes the payout fractional). We settle a parlay as soon
as any leg settles at 0 (it's lost), or once every leg has a settlement.

Also settles PRICER_REJECTED / DECLINED / EXPIRED / NO_FILL parlays "on paper"
(outcome only, no PnL) so the calibration report can show whether the picker's
probabilities were any good, including on picks that were never traded.
"""

from __future__ import annotations

import math

from .db import DB, utcnow
from .pm_client import PMError, PolymarketUS

TRACK_ONLY = ("PRICER_REJECTED", "DECLINED", "EXPIRED", "NO_FILL", "WATCHLIST")


def _leg_settlement(pm: PolymarketUS, slug: str) -> float | None:
    try:
        r = pm.settlement(slug)
    except PMError:
        return None
    v = r.get("settlement") if isinstance(r, dict) else None
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def settle_all(db: DB, pm: PolymarketUS) -> list[str]:
    notes = []
    rows = db.by_status("FILLED", *TRACK_ONLY)
    for p in rows:
        if p["outcome"]:
            continue
        legs = db.legs(p["id"])
        vals = []
        for l in legs:
            v = l["settlement"]
            if v is None:
                v = _leg_settlement(pm, l["market_slug"])
                if v is not None:
                    db.set_leg_settlement(l["id"], v)
            # SIDE_SELL legs pay 1 - YES; settlement is raw YES, never pre-inverted
            vals.append(None if v is None else (v if l["side"] == "SIDE_BUY" else 1 - v))
        known = [v for v in vals if v is not None]
        if any(v == 0 for v in known):
            payout_per = 0.0
        elif len(known) == len(vals):
            payout_per = math.prod(known)
        else:
            continue
        outcome = "WON" if payout_per >= 0.999 else ("LOST" if payout_per <= 0.001 else "VOID")
        if p["status"] == "FILLED":
            payout = round((p["fill_qty"] or 0) * payout_per, 2)
            pnl = round(payout - (p["cost_usd"] or 0), 2)
            db.transition(p["id"], ["FILLED"], "SETTLED", outcome, outcome=outcome,
                          payout_usd=payout, pnl_usd=pnl, settled_at=utcnow())
            notes.append(f"#{p['id']} {outcome}: payout ${payout:.2f}, PnL {'+' if pnl >= 0 else '-'}${abs(pnl):.2f}")
        elif p["status"] == "WATCHLIST":
            pnl=round((p["hypo_qty"] or 0)*payout_per - (p["hypo_cost_usd"] or 0),2)
            db.update(p["id"], outcome=outcome, hypo_pnl_usd=pnl, settled_at=utcnow())
        else:
            db.update(p["id"], outcome=outcome)  # tracking only, status unchanged
    return notes


def report(db: DB) -> str:
    c = db.conn
    lines = ["== Traded =="]
    r = c.execute(
        "SELECT mode, COUNT(*), SUM(outcome='WON'), SUM(cost_usd), SUM(pnl_usd) FROM parlays "
        "WHERE status='SETTLED' GROUP BY mode").fetchall()
    if not r:
        lines.append("no settled trades yet")
    for mode, n, won, cost, pnl in r:
        roi = (pnl or 0) / cost if cost else 0
        lines.append(f"{mode}: {n} settled, {won or 0} won ({(won or 0) / n:.0%}), "
                     f"staked ${cost or 0:.2f}, PnL {'+' if (pnl or 0) >= 0 else '-'}${abs(pnl or 0):.2f} (ROI {roi:+.1%})")

    lines.append("\n== Calibration (all picks with a known outcome) ==")
    rows = c.execute(
        "SELECT model_p_joint, p_used, market_p_indep, outcome FROM parlays "
        "WHERE outcome IN ('WON','LOST') AND model_p_joint IS NOT NULL AND market_p_indep IS NOT NULL AND p_used IS NOT NULL").fetchall()
    if not rows:
        lines.append("no outcomes yet")
    else:
        n = len(rows)
        hit = sum(r["outcome"] == "WON" for r in rows) / n

        def brier(col):
            return sum((r[col] - (r["outcome"] == "WON")) ** 2 for r in rows) / n

        lines.append(f"n={n}  actual hit rate {hit:.0%}")
        lines.append(f"avg model p {sum(r['model_p_joint'] for r in rows) / n:.0%} · "
                     f"avg market p {sum(r['market_p_indep'] for r in rows) / n:.0%}")
        lines.append(f"Brier (lower is better): model {brier('model_p_joint'):.4f} · "
                     f"market {brier('market_p_indep'):.4f} · used {brier('p_used'):.4f}")
        lines.append("If the model's Brier isn't clearly below the market's over 100+ picks, "
                     "the picker has no demonstrated edge.")
        if n < 100:
            lines.append(f"⚠️ n={n}: far too small to distinguish skill from luck.")
    return "\n".join(lines)
