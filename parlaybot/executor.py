"""Executor: runs only after you tap Approve.

Live flow on Polymarket US (requester side of the RFQ system):
  1. POST /v1/combos           -> combo symbol for the legs (exchange returns the
                                  existing combo if it already exists, so retry-safe)
  2. POST /v1/rfqs             -> market makers start quoting (v1 live A uses cashOrderQty,
                                  including fees; legacy uses qtyDecimal; restRemainder=false)
  3. GET  /v1/rfqs/quotes      -> collect quotes for QUOTE_WAIT_SECONDS, take the lowest buyPrice
  4. if best > max pay         -> DELETE the RFQ, NO_FILL. We never chase price.
  5. PUT .../accept SIDE_BUY   -> the maker gets a ~3 second last look to confirm or decline
  6. poll the quote            -> EXECUTED means orders were submitted, not that they filled;
                                  the fill is read from the requester's order
  Anything ambiguous (timeout on a write, unreadable fill) ends in UNKNOWN and a
  Telegram alert telling you to check the app. Nothing is retried blindly.

Paper flow: re-reads live leg prices and "fills" at the independence product if it is
at or under max pay. That is optimistic: real combo quotes on correlated legs are
usually higher than the product, so paper results overstate live fills.
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timezone

from .config import Config
from .db import DB, utcnow
from .pm_client import PMError, PolymarketUS, amount
from .pricer import fee, phase1_fee
from .strategy_phase1 import SPEC_VERSION
from .risk import buying_power_from, check
from .game_start import GameStartChecker


class ExecResult:
    def __init__(self, status: str, message: str):
        self.status = status
        self.message = message


def _find(obj, *keys):
    """First value for any of keys anywhere in a nested dict/list."""
    stack = [obj]
    want = {k.lower() for k in keys}
    while stack:
        cur = stack.pop(0)
        if isinstance(cur, dict):
            for k, v in cur.items():
                if k.lower() in want and v not in (None, ""):
                    return v
            stack.extend(v for v in cur.values() if isinstance(v, (dict, list)))
        elif isinstance(cur, list):
            stack.extend(cur)
    return None


def _quotes_list(resp) -> list[dict]:
    if isinstance(resp, dict):
        for k in ("quotes", "data", "items"):
            if isinstance(resp.get(k), list):
                return resp[k]
    return resp if isinstance(resp, list) else []


def _floor_tick(price: float, tick: float) -> float:
    return round(math.floor(price / tick + 1e-9) * tick, 6)


class Executor:
    def __init__(self, cfg: Config, db: DB, pm: PolymarketUS, sleep=time.sleep, clock=time.monotonic, game_status=None):
        self.cfg, self.db, self.pm = cfg, db, pm
        self.sleep, self.clock = sleep, clock
        self.game_status = game_status or GameStartChecker()

    def check_game_start(self, pid: int, *, force=True, now=None):
        p=self.db.get(pid)
        if p is None:
            return ExecResult("ERROR", f"#{pid} not found")
        if p["status"] == "EXPIRED" and p["status_reason"] == "game started":
            return ExecResult("EXPIRED", "Game started, pick expired.")
        if p["status"] != "PENDING":
            return None
        started=self.game_status.started(p,self.db.legs(pid),now=now or datetime.now(timezone.utc),force=force)
        if started is True:
            if self.db.transition(pid,["PENDING"],"EXPIRED","game started"):
                return ExecResult("EXPIRED", "Game started, pick expired.")
            current=self.db.get(pid)
            if current and current["status"] == "EXPIRED":
                return ExecResult("EXPIRED", "Game started, pick expired.")
            return ExecResult("ERROR", f"#{pid} state changed during approval")
        if started is None:
            return ExecResult("ERROR", "Game status unavailable; pick not approved.")
        return None

    # ------------------------------------------------------------- approve
    def approve(self, pid: int, user_id: int, *, force_status=True) -> ExecResult:
        p = self.db.get(pid)
        if p is None:
            return ExecResult("ERROR", f"#{pid} not found")
        now = datetime.now(timezone.utc)
        result = self.check_game_start(pid, force=force_status, now=now)
        if result is not None:
            return result
        if not self.db.transition(pid, ["PENDING"], "APPROVED", None,
                                  approved_by=user_id, approved_at=utcnow()):
            return ExecResult(p["status"], f"#{pid} already {p['status'].lower()}")

        p = self.db.get(pid)
        # B and C are paper-only in Phase 1, regardless of the global switch.
        if (p["strategy"] in ("B", "C") or p["variant"] == "council") and p["mode"] != "paper":
            self.db.transition(pid, ["APPROVED"], "FAILED", "paper-only strategy")
            return ExecResult("FAILED", f"#{pid}: strategy is paper-only. Nothing bought.")
        leg_count = len(self.db.legs(pid))
        fee_at = (lambda px: phase1_fee(self.cfg.combo_fee_rate, px, single=leg_count == 1)) if p["strategy"] else (lambda px: fee(self.cfg.combo_fee_rate, px))
        cost = p["qty"] * (p["limit_price"] + fee_at(p["limit_price"]))
        bp = None
        live = p["mode"] == "live"
        if live and p["strategy"] == "A":
            cost = self.cfg.stake_usd  # reserve the full exchange-enforced cash budget
        if live and self.db.phase1_guard_enabled() and (p["strategy"] != "A" or p["spec_version"] != SPEC_VERSION):
            self.db.transition(pid, ["APPROVED"], "FAILED", "not a current strategy A live pick")
            return ExecResult("FAILED", f"#{pid}: pre-v1 live pick blocked. Nothing bought.")
        if live and p["strategy"] == "A" and (self.cfg.stake_usd != 2 or self.cfg.max_daily_stake_usd != 16 or cost > 2 + 1e-9):
            self.db.transition(pid, ["APPROVED"], "FAILED", "strategy A live stake or cap exceeds v1 settings")
            return ExecResult("FAILED", f"#{pid}: strategy A stake/cap check failed. Nothing bought.")
        if live and not self.cfg.live_trading:
            # The global switch always wins: a card made while live can't trade after you turn it off.
            self.db.transition(pid, ["APPROVED"], "FAILED", "LIVE_TRADING is off")
            return ExecResult("FAILED", f"#{pid} is a live card but LIVE_TRADING is now off. Nothing bought.")
        if live:
            try:
                bp = buying_power_from(self.pm.balances())
            except PMError as e:
                self.db.audit(pid, "balance_error", str(e))
        rr = check(self.cfg, self.db, cost_usd=cost,
                   tip_time=datetime.fromisoformat(p["tip_time"]), now_utc=now,
                   buying_power=bp, require_balance=live, counting_self=True,
                   mode=p["mode"] if p["strategy"] else None,
                   strategy=p["strategy"] if p["strategy"] and not live else None,
                   enforce_tip=False)
        if not rr.ok:
            msg = "; ".join(rr.reasons)
            self.db.transition(pid, ["APPROVED"], "FAILED", f"risk at approve: {msg}")
            return ExecResult("FAILED", f"#{pid} blocked by risk: {msg}")

        if not self.db.transition(pid, ["APPROVED"], "EXECUTING"):
            return ExecResult("ERROR", f"#{pid} state changed during approval")
        try:
            return self._live(pid) if live else self._paper(pid)
        except Exception as e:  # never leave a row stuck in EXECUTING
            self.db.transition(pid, ["EXECUTING"], "UNKNOWN", f"crash: {type(e).__name__}: {e}")
            return ExecResult("UNKNOWN", f"#{pid} hit an error mid-execution ({type(e).__name__}). "
                                         "Check the Polymarket app for an open combo position.")

    def decline(self, pid: int) -> ExecResult:
        if self.db.transition(pid, ["PENDING"], "DECLINED", "declined in Telegram"):
            return ExecResult("DECLINED", f"#{pid} declined")
        p = self.db.get(pid)
        return ExecResult(p["status"] if p else "ERROR", f"#{pid} already {p['status'].lower() if p else 'missing'}")

    # --------------------------------------------------------------- paper
    def _paper(self, pid: int) -> ExecResult:
        p = self.db.get(pid)
        prices = []
        for leg in self.db.legs(pid):
            try:
                r = self.pm.bbo(leg["market_slug"])
                d = r.get("marketData", r) if isinstance(r, dict) else {}
                if leg["side"] == "SIDE_BUY":
                    prices.append(amount(d.get("bestAsk")))
                else:
                    bid = amount(d.get("bestBid"))
                    prices.append(None if bid is None else 1 - bid)
            except PMError:
                prices.append(None)
        if any(x is None for x in prices):
            self.db.transition(pid, ["EXECUTING"], "NO_FILL", "paper: a leg lost its price")
            return ExecResult("NO_FILL", f"#{pid} paper: a leg has no live price now")
        px = round(math.prod(prices), 4)
        if px > p["limit_price"] + self.cfg.max_slippage:
            self.db.transition(pid, ["EXECUTING"], "NO_FILL",
                               f"paper: price moved to {px:.3f} > max {p['limit_price']:.2f}")
            return ExecResult("NO_FILL", f"#{pid} paper: price now {px:.3f}, above max pay")
        qty = p["qty"]
        estimated_fee = phase1_fee(self.cfg.combo_fee_rate, px, single=len(prices) == 1) if p["strategy"] else fee(self.cfg.combo_fee_rate, px)
        cost = round(qty * (px + estimated_fee), 2)
        self.db.transition(pid, ["EXECUTING"], "FILLED", "paper fill at independence price (fee estimated)",
                           quoted_price=px, fill_price=px, fill_qty=qty, cost_usd=cost)
        return ExecResult("FILLED", f"#{pid} paper filled {qty} @ {px:.3f} (≈${cost:.2f})")

    # ---------------------------------------------------------------- live
    def _live(self, pid: int) -> ExecResult:
        p = self.db.get(pid)
        legs = [{"symbol": l["market_slug"], "side": l["side"]} for l in self.db.legs(pid)]
        limit = p["limit_price"] + self.cfg.max_slippage

        # 1. combo instrument
        combo = self.pm.create_combo(legs)
        symbol = _find(combo, "symbol", "comboSymbol")
        if not symbol:
            self.db.transition(pid, ["EXECUTING"], "FAILED", f"no combo symbol in response")
            self.db.audit(pid, "combo_response", combo)
            return ExecResult("FAILED", f"#{pid}: exchange did not return a combo symbol")
        self.db.update(pid, combo_symbol=symbol)
        tick = 0.01
        try:
            t = _find(self.pm.get_combo(symbol), "tickSize")
            tick = float(t) if t else tick
        except (PMError, ValueError, TypeError):
            pass
        limit = _floor_tick(limit, tick)

        # 2. RFQ (never retried blindly; reconcile on ambiguous outcome)
        try:
            cash_sized = p["strategy"] == "A" and p["spec_version"] == SPEC_VERSION
            rfq = self.pm.create_cash_rfq(symbol, self.cfg.stake_usd) if cash_sized else self.pm.create_rfq(symbol, p["qty"])
            rfq_id = _find(rfq, "id", "rfqId")
        except PMError as e:
            if not e.outcome_unknown:
                self.db.transition(pid, ["EXECUTING"], "FAILED", f"create RFQ rejected: {e} {e.body}")
                return ExecResult("FAILED", f"#{pid}: RFQ rejected ({e.status})")
            if p["strategy"] == "A" and p["spec_version"] == SPEC_VERSION:
                self.db.transition(pid, ["EXECUTING"], "UNKNOWN", "cash RFQ timed out; reconcile before retry")
                return ExecResult("UNKNOWN", f"#{pid}: cash RFQ timed out. Check the app.")
            rfq_id = self._find_open_rfq(symbol)
            if not rfq_id:
                self.db.transition(pid, ["EXECUTING"], "UNKNOWN", "create RFQ timed out; none found open")
                return ExecResult("UNKNOWN", f"#{pid}: RFQ request timed out. Check the app.")
        if not rfq_id:
            self.db.transition(pid, ["EXECUTING"], "FAILED", "no RFQ id in response")
            self.db.audit(pid, "rfq_response", rfq)
            return ExecResult("FAILED", f"#{pid}: exchange did not return an RFQ id")
        self.db.update(pid, rfq_id=rfq_id)

        # 3. collect quotes
        best = self._best_quote(rfq_id, cash_budget=self.cfg.stake_usd if p["strategy"] == "A" and p["spec_version"] == SPEC_VERSION else None)
        if best is None or best[1] > limit + 1e-9:
            self._close_rfq(pid, rfq_id)
            seen = "no quotes" if best is None else f"best {best[1]:.3f}"
            self.db.transition(pid, ["EXECUTING"], "NO_FILL", f"{seen} vs max {limit:.3f}",
                               quoted_price=None if best is None else best[1])
            return ExecResult("NO_FILL", f"#{pid}: {seen}, max pay {limit:.2f}. Nothing bought.")
        quote_id, qprice = best
        self.db.update(pid, quote_id=quote_id, quoted_price=qprice)

        # 4. accept
        try:
            self.pm.accept_quote(rfq_id, quote_id, "SIDE_BUY")
        except PMError as e:
            if not e.outcome_unknown:
                self._close_rfq(pid, rfq_id)
                self.db.transition(pid, ["EXECUTING"], "NO_FILL", f"accept rejected: {e} {e.body}")
                return ExecResult("NO_FILL", f"#{pid}: accept rejected ({e.status}). Nothing bought.")
            # ambiguous: fall through and read the quote's state

        # 5. wait for last look + execution
        return self._await_execution(pid, rfq_id, quote_id, qprice)

    def _best_quote(self, rfq_id: str, cash_budget: float | None = None) -> tuple[str, float] | None:
        deadline = self.clock() + self.cfg.quote_wait_seconds
        best = None
        while self.clock() < deadline:
            try:
                for q in _quotes_list(self.pm.quotes(rfq_id)):
                    if q.get("status") not in (None, "QUOTE_STATUS_ACTIVE"):
                        continue
                    px = amount(q.get("buyPrice"))
                    if px is None or not 0 < px < 1:
                        continue
                    if cash_budget is not None:
                        qty = amount(q.get("buyQtyDecimal"))
                        if qty is None or qty <= 0 or qty * px > cash_budget + 1e-9:
                            continue
                    if best is None or px < best[1]:
                        best = (q.get("id"), px)
            except PMError:
                pass
            self.sleep(1.1)  # GetQuotes is 10/s per firm; stay far below
        return best

    def _await_execution(self, pid, rfq_id, quote_id, qprice) -> ExecResult:
        deadline = self.clock() + self.cfg.exec_wait_seconds
        status, q = None, None
        while self.clock() < deadline:
            try:
                qs = _quotes_list(self.pm.quotes(rfq_id, quoteId=quote_id))
                q = next((x for x in qs if x.get("id") == quote_id), None)
                status = q.get("status") if q else None
            except PMError:
                status = None
            if status in ("QUOTE_STATUS_EXECUTED", "QUOTE_STATUS_DELETED"):
                break
            self.sleep(1.0)

        if status == "QUOTE_STATUS_DELETED":
            self.db.transition(pid, ["EXECUTING"], "NO_FILL", "maker declined at last look")
            return ExecResult("NO_FILL", f"#{pid}: market maker declined at last look. Nothing bought.")
        if status != "QUOTE_STATUS_EXECUTED":
            self.db.transition(pid, ["EXECUTING"], "UNKNOWN", f"quote status {status} after wait")
            return ExecResult("UNKNOWN", f"#{pid}: quote state {status or 'unreadable'}. Check the app.")

        order_id = (q or {}).get("rfqCreatorOrderId")
        fill_qty, fill_px = None, None
        if order_id:
            try:
                o = self.pm.order(order_id)
                fq = _find(o, "cumQty", "filledQty", "filledQuantity", "cumQuantity", "executedQty")
                fp = _find(o, "avgPx", "avgPrice", "averagePrice", "avgFillPrice")
                fill_qty = float(fq) if fq is not None else None
                fill_px = amount(fp)
                self.db.audit(pid, "order", o)
            except (PMError, ValueError, TypeError) as e:
                self.db.audit(pid, "order_error", str(e))
        if not fill_qty:
            self.db.transition(pid, ["EXECUTING"], "UNKNOWN",
                               f"executed but fill not confirmed (order {order_id})")
            return ExecResult("UNKNOWN", f"#{pid}: executed, but I couldn't confirm the fill. "
                                         f"Check the app, then run: parlaybot reconcile {pid} <price> <qty>")
        px = fill_px or qprice
        p = self.db.get(pid)
        estimated_fee = phase1_fee(self.cfg.combo_fee_rate, px, single=len(self.db.legs(pid)) == 1) if p["strategy"] else fee(self.cfg.combo_fee_rate, px)
        cost = round(fill_qty * (px + estimated_fee), 2)
        self.db.transition(pid, ["EXECUTING"], "FILLED", "live fill (fee conservatively estimated)" if p["strategy"] else "live fill", fill_price=px,
                           fill_qty=fill_qty, cost_usd=cost)
        return ExecResult("FILLED", f"#{pid} LIVE filled {fill_qty:g} @ {px:.3f} (≈${cost:.2f})")

    def _find_open_rfq(self, symbol: str) -> str | None:
        try:
            resp = self.pm.my_rfqs(symbol=symbol, status="RFQ_STATUS_OPEN")
            items = resp.get("rfqs") if isinstance(resp, dict) else resp
            for r in items or []:
                if r.get("symbol") == symbol:
                    return r.get("id")
        except PMError:
            pass
        return None

    def _close_rfq(self, pid: int, rfq_id: str) -> None:
        try:
            self.pm.delete_rfq(rfq_id)
        except PMError as e:
            self.db.audit(pid, "delete_rfq_error", str(e))
