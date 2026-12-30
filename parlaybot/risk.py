"""Risk gate. Runs twice: before a card is sent, and again at the moment you tap
Approve (state may have changed in between). Fails closed."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import Config
from .db import DB

ET = ZoneInfo("America/New_York")


@dataclass
class RiskResult:
    ok: bool
    reasons: list[str]


def et_day_start_utc(now_utc: datetime) -> str:
    et = now_utc.astimezone(ET).replace(hour=0, minute=0, second=0, microsecond=0)
    return et.astimezone(timezone.utc).isoformat(timespec="seconds")


def check(cfg: Config, db: DB, *, cost_usd: float, tip_time: datetime,
          now_utc: datetime | None = None, expires_at: datetime | None = None,
          buying_power: float | None = None, require_balance: bool = False,
          counting_self: bool = False, mode: str | None = None, strategy: str | None = None,
          enforce_tip: bool = True) -> RiskResult:
    now = now_utc or datetime.now(timezone.utc)
    reasons = []
    if cfg.killed:
        reasons.append(f"kill switch on ({cfg.kill_file})")
    day0 = et_day_start_utc(now)
    staked = db.stake_since(day0, mode, strategy)
    if counting_self:
        staked = max(0.0, staked - cost_usd)  # this parlay already counted once approved
    if staked + cost_usd > cfg.max_daily_stake_usd + 1e-9:
        reasons.append(f"daily stake ${staked:.2f} + ${cost_usd:.2f} > cap ${cfg.max_daily_stake_usd:.2f}")
    open_n = db.open_count(mode, strategy) - (1 if counting_self else 0)
    if open_n >= cfg.max_open_parlays:
        reasons.append(f"{open_n} open parlays >= cap {cfg.max_open_parlays}")
    pnl = db.realized_pnl_since(day0, mode, strategy)
    if pnl <= -cfg.daily_loss_stop_usd:
        reasons.append(f"daily loss stop hit (realized ${pnl:.2f})")
    if enforce_tip and tip_time - now < timedelta(minutes=cfg.min_minutes_before_tip):
        reasons.append(f"tip-off in under {cfg.min_minutes_before_tip} min")
    if expires_at is not None and now >= expires_at:
        reasons.append("approval window expired")
    if require_balance:
        if buying_power is None:
            reasons.append("could not read buying power")
        elif buying_power + 1e-9 < cost_usd:
            reasons.append(f"buying power ${buying_power:.2f} < ${cost_usd:.2f}")
    return RiskResult(not reasons, reasons)


def buying_power_from(balances: dict) -> float | None:
    """Defensive parse of /v1/account/balances. Returns None if no recognizable field."""
    def num(v):
        if isinstance(v, dict):
            v = v.get("value")
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    stack = [balances]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            for k, v in cur.items():
                if k.lower() in {"buyingpower", "buying_power", "availablebalance", "available"}:
                    n = num(v)
                    if n is not None:
                        return n
                if isinstance(v, (dict, list)):
                    stack.append(v)
        elif isinstance(cur, list):
            stack.extend(cur)
    return None
