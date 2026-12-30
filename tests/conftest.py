import base64
import os
from datetime import datetime, timedelta, timezone

import pytest
from nacl.signing import SigningKey

from parlaybot.config import load_config
from parlaybot.db import DB
from parlaybot.pm_client import PMError

NOW = datetime(2026, 11, 10, 18, 0, tzinfo=timezone.utc)   # 1pm ET
TIP = NOW + timedelta(hours=6)                             # 7pm ET


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("POLYMARKET", "TELEGRAM", "OPENROUTER", "LIVE_", "PARLAYBOT")):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PARLAYBOT_HOME", str(tmp_path))
    monkeypatch.setenv("PARLAYBOT_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "42")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "100")
    monkeypatch.setenv("QUOTE_WAIT_SECONDS", "3")
    monkeypatch.setenv("EXEC_WAIT_SECONDS", "3")
    return load_config(tmp_path / "none.env")


@pytest.fixture
def db(cfg):
    return DB(cfg.db_path)


def secret_b64():
    return base64.b64encode(bytes(SigningKey.generate())).decode()


class FakePM:
    """In-memory stand-in for Polymarket US. Records every write call."""

    def __init__(self, asks=None, quotes=None, final_status="QUOTE_STATUS_EXECUTED",
                 order=None, rfq_error=None, accept_error=None):
        self.asks = asks or {}
        self.quote_list = quotes if quotes is not None else [
            {"id": "q1", "status": "QUOTE_STATUS_ACTIVE", "buyPrice": "0.48"}]
        self.final_status = final_status
        self.order_resp = order if order is not None else {"order": {"cumQty": "10", "avgPx": {"value": "0.48"}}}
        self.rfq_error = rfq_error
        self.accept_error = accept_error
        self.calls = []
        self.accepted = False

    # public
    def bbo(self, slug):
        return {"marketData": {"bestAsk": {"value": str(self.asks[slug])}, "bestBid": None}}

    def settlement(self, slug):
        v = getattr(self, "settlements", {}).get(slug)
        if v is None:
            raise PMError("not settled", 404)
        return {"slug": slug, "settlement": v}

    def league_events(self, slug, **q):
        return {"events": getattr(self, "events", [])}

    def event_by_slug(self, slug):
        d = getattr(self, "details", {}).get(slug)
        if d is None:
            raise PMError("not found", 404)
        return {"event": d}

    # auth
    def balances(self):
        return {"balances": [{"buyingPower": {"value": "500"}}]}

    def create_combo(self, legs):
        self.calls.append(("create_combo", legs))
        return {"combo": {"symbol": "COMBO-1"}}

    def get_combo(self, symbol):
        return {"combo": {"symbol": symbol, "tickSize": 0.01}}

    def create_rfq(self, symbol, qty):
        self.calls.append(("create_rfq", symbol, qty))
        if self.rfq_error:
            raise self.rfq_error
        return {"id": "rfq-1"}

    def my_rfqs(self, **q):
        return {"rfqs": [{"id": "rfq-found", "symbol": q.get("symbol")}]}

    def quotes(self, rfq_id, **q):
        if "quoteId" in q:
            st = self.final_status if self.accepted else "QUOTE_STATUS_ACTIVE"
            return {"quotes": [{"id": q["quoteId"], "status": st, "rfqCreatorOrderId": "o-1"}]}
        return {"quotes": self.quote_list}

    def accept_quote(self, rfq_id, quote_id, side="SIDE_BUY"):
        self.calls.append(("accept", rfq_id, quote_id, side))
        if self.accept_error:
            raise self.accept_error
        self.accepted = True
        return {}

    def delete_rfq(self, rfq_id):
        self.calls.append(("delete_rfq", rfq_id))
        return {}

    def order(self, order_id):
        return self.order_resp


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


@pytest.fixture(autouse=True)
def _no_external_game_status(monkeypatch):
    from parlaybot.game_start import GameStartChecker
    def unavailable(day):
        raise OSError('offline test')
    monkeypatch.setattr(GameStartChecker, '_fetch', staticmethod(unavailable))


@pytest.fixture(autouse=True)
def block_live_deepseek_requests(monkeypatch):
    import requests
    original = requests.sessions.Session.request
    def guarded(self, method, url, *args, **kwargs):
        if 'api.deepseek.com' in str(url).lower():
            raise AssertionError('Live DeepSeek calls are forbidden in tests')
        return original(self, method, url, *args, **kwargs)
    monkeypatch.setattr(requests.sessions.Session, 'request', guarded)


@pytest.fixture(autouse=True)
def block_live_polymarket_requests(monkeypatch):
    import requests
    from urllib.parse import urlsplit
    original=requests.sessions.Session.request
    def guarded(self,method,url,*args,**kwargs):
        host=(urlsplit(str(url)).hostname or '').lower()
        if host=='polymarket.us' or host.endswith('.polymarket.us'):
            raise AssertionError('Live Polymarket calls are forbidden in tests')
        return original(self,method,url,*args,**kwargs)
    monkeypatch.setattr(requests.sessions.Session,'request',guarded)
