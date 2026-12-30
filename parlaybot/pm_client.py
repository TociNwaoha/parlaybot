"""Polymarket US REST client.

Auth matches the official polymarket-us SDK: Ed25519 signature over
f"{timestamp_ms}{METHOD}{path}" (path only, no query string), sent as
X-PM-Access-Key / X-PM-Timestamp / X-PM-Signature. Authenticated calls go to
api.polymarket.us; public calls go to gateway.polymarket.us.

The official SDK has no methods for creating combos, RFQs, or accepting
quotes, so those are raw REST calls against the documented paths:
  POST /v1/combos                                  create/return combo instrument
  GET  /v1/combos?symbol=                          read combo (tickSize etc.)
  POST /v1/rfqs                                    create RFQ (qtyDecimal | cashOrderQty)
  GET  /v1/rfqs?userFilter=USER_FILTER_SELF        list own RFQs
  GET  /v1/rfqs/quotes?rfqId=                      quotes on an RFQ
  PUT  /v1/rfqs/{rfqId}/quotes/{quoteId}/accept    accept one side
  DELETE /v1/rfqs/{rfqId}                          close an RFQ

Non-idempotent calls (POST/PUT/DELETE) are never retried automatically.
"""

from __future__ import annotations

import base64
import time
from typing import Any

import requests
from nacl.signing import SigningKey


class PMError(Exception):
    def __init__(self, msg: str, status: int | None = None, body: Any = None,
                 outcome_unknown: bool = False):
        super().__init__(msg)
        self.status = status
        self.body = body
        # True when a write request may or may not have taken effect (timeout,
        # dropped connection). Callers must reconcile before retrying.
        self.outcome_unknown = outcome_unknown


def sign_headers(key_id: str, secret_key_b64: str, method: str, path: str,
                 timestamp_ms: int | None = None) -> dict[str, str]:
    ts = str(timestamp_ms if timestamp_ms is not None else int(time.time() * 1000))
    raw = base64.b64decode(secret_key_b64)
    if len(raw) == 64:
        raw = raw[:32]
    sig = SigningKey(raw).sign(f"{ts}{method}{path}".encode()).signature
    return {
        "X-PM-Access-Key": key_id,
        "X-PM-Timestamp": ts,
        "X-PM-Signature": base64.b64encode(sig).decode(),
    }


class PolymarketUS:
    def __init__(self, key_id: str = "", secret_key: str = "",
                 api_base: str = "https://api.polymarket.us",
                 gateway_base: str = "https://gateway.polymarket.us",
                 timeout: float = 15.0, session: requests.Session | None = None):
        self.key_id = key_id
        self.secret_key = secret_key
        self.api_base = api_base.rstrip("/")
        self.gateway_base = gateway_base.rstrip("/")
        self.timeout = timeout
        self.http = session or requests.Session()
        self.http.headers.update({"User-Agent": "parlaybot/1.0", "Content-Type": "application/json"})

    # ------------------------------------------------------------------ core
    def _request(self, method: str, path: str, *, query: dict | None = None,
                 body: dict | None = None, auth: bool = False, retries: int = 2) -> Any:
        base = self.api_base if auth else self.gateway_base
        url = f"{base}{path}"
        idempotent = method == "GET"
        params = _params(query) if query else None
        attempt = 0
        while True:
            headers = {}
            if auth:
                if not (self.key_id and self.secret_key):
                    raise PMError("Polymarket US API key not configured")
                headers = sign_headers(self.key_id, self.secret_key, method, path)
            try:
                r = self.http.request(method, url, params=params, json=body,
                                      headers=headers, timeout=self.timeout)
            except (requests.Timeout, requests.ConnectionError) as e:
                if idempotent and attempt < retries:
                    attempt += 1
                    time.sleep(0.5 * 2 ** attempt)
                    continue
                raise PMError(f"{method} {path}: {type(e).__name__}", outcome_unknown=not idempotent) from e

            if r.status_code == 429 or r.status_code >= 500:
                if idempotent and attempt < retries:
                    attempt += 1
                    time.sleep(float(r.headers.get("Retry-After", 0.5 * 2 ** attempt)))
                    continue
                # A 5xx on a write is ambiguous; a 429 was rejected before acting.
                raise PMError(f"{method} {path}: HTTP {r.status_code}", r.status_code, _safe_json(r),
                              outcome_unknown=(not idempotent and r.status_code >= 500))
            if not r.ok:
                raise PMError(f"{method} {path}: HTTP {r.status_code}", r.status_code, _safe_json(r))
            return _safe_json(r) if r.text else {}

    # ------------------------------------------------------------ public data
    def league_events(self, league_slug: str, **query) -> dict:
        return self._request("GET", f"/v2/leagues/{league_slug}/events", query=query or None)

    def events(self, **query) -> dict:
        return self._request("GET", "/v1/events", query=query or None)

    def event_by_slug(self, slug: str) -> dict:
        return self._request("GET", f"/v1/events/slug/{slug}")

    def markets(self, **query) -> dict:
        return self._request("GET", "/v1/markets", query=query or None)

    def market_by_slug(self, slug: str) -> dict:
        return self._request("GET", f"/v1/market/slug/{slug}")

    def bbo(self, slug: str) -> dict:
        return self._request("GET", f"/v1/markets/{slug}/bbo")

    def settlement(self, slug: str) -> dict:
        return self._request("GET", f"/v1/markets/{slug}/settlement")

    # ----------------------------------------------------------- account data
    def balances(self) -> dict:
        return self._request("GET", "/v1/account/balances", auth=True)

    def positions(self, **query) -> dict:
        return self._request("GET", "/v1/portfolio/positions", query=query or None, auth=True)

    def order(self, order_id: str) -> dict:
        return self._request("GET", f"/v1/order/{order_id}", auth=True)

    # ---------------------------------------------------------- combos / RFQ
    def create_combo(self, legs: list[dict]) -> dict:
        """legs: [{"symbol": market_slug, "side": "SIDE_BUY"|"SIDE_SELL"}]. Idempotent
        on the exchange side (returns the existing canonical combo), so a retry is safe."""
        return self._request("POST", "/v1/combos", body={"legs": legs}, auth=True)

    def get_combo(self, symbol: str) -> dict:
        return self._request("GET", "/v1/combos", query={"symbol": symbol}, auth=True)

    def create_rfq(self, symbol: str, qty: int) -> dict:
        return self._request(
            "POST", "/v1/rfqs",
            body={"symbol": symbol, "qtyDecimal": str(int(qty)), "restRemainder": False},
            auth=True,
        )

    def create_cash_rfq(self, symbol: str, cash_usd: float) -> dict:
        """Request a cash-sized combo quote; exchange sizes quantity including fees."""
        if not 0 < cash_usd <= 2:
            raise ValueError("Phase 1 live cash RFQ must not exceed $2")
        return self._request("POST", "/v1/rfqs", body={"symbol": symbol,
            "cashOrderQty": f"{cash_usd:.2f}", "restRemainder": False}, auth=True)

    def create_manual_cash_rfq(self, symbol: str, cash_usd) -> dict:
        """Manual cash RFQ; caller must enforce manual limits before calling."""
        from decimal import Decimal
        value=Decimal(str(cash_usd))
        if not value.is_finite() or value <= 0 or value > Decimal("1000000"):
            raise ValueError("Invalid manual RFQ amount")
        return self._request("POST", "/v1/rfqs", body={"symbol":symbol,
            "cashOrderQty":f"{value:.2f}","restRemainder":False}, auth=True)

    def my_rfqs(self, **query) -> dict:
        q = {"userFilter": "USER_FILTER_SELF", **query}
        return self._request("GET", "/v1/rfqs", query=q, auth=True)

    def quotes(self, rfq_id: str, **query) -> dict:
        return self._request("GET", "/v1/rfqs/quotes", query={"rfqId": rfq_id, **query}, auth=True)

    def quotes_once(self, rfq_id: str) -> dict:
        """One quote read, allowing the caller to enforce its deadline."""
        return self._request("GET", "/v1/rfqs/quotes", query={"rfqId":rfq_id}, auth=True, retries=0)

    def accept_quote(self, rfq_id: str, quote_id: str, side: str = "SIDE_BUY") -> dict:
        return self._request("PUT", f"/v1/rfqs/{rfq_id}/quotes/{quote_id}/accept",
                             body={"acceptedSide": side}, auth=True)

    def delete_rfq(self, rfq_id: str) -> dict:
        return self._request("DELETE", f"/v1/rfqs/{rfq_id}", auth=True)


def _params(query: dict) -> list[tuple[str, str]]:
    out = []
    for k, v in query.items():
        if v is None:
            continue
        if isinstance(v, (list, tuple)):
            out.extend((k, str(i)) for i in v)
        elif isinstance(v, bool):
            out.append((k, str(v).lower()))
        else:
            out.append((k, str(v)))
    return out


def _safe_json(r: requests.Response) -> Any:
    try:
        return r.json()
    except ValueError:
        return {"text": r.text[:500]}


def amount(v: Any) -> float | None:
    """Polymarket US prices arrive as {"value": "0.55", "currency": "USD"} or plain strings."""
    if v is None:
        return None
    if isinstance(v, dict):
        v = v.get("value")
    try:
        return float(v)
    except (TypeError, ValueError):
        return None
