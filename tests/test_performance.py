import json
import urllib.error

import pytest

from parlaybot.performance import BalanceCache, gather_performance, render_performance
from .test_core import _insert
from .test_dashboard import _get, server


def _bet(db, cfg, *, mode="live", status="SETTLED", pnl=0, outcome="WON", cost=10,
         date="2026-11-18T02:00:00+00:00", edge=0.05, limit=0.5):
    pid = _insert(db, cfg, mode=mode, status=status)
    db.update(pid, cost_usd=cost, fill_price=0.5, payout_usd=cost+pnl,
              pnl_usd=pnl, outcome=outcome, settled_at=date, edge_est=edge, limit_price=limit)
    return pid


def test_performance_totals_roi_streak_and_excludes_test(cfg, db):
    for i, (pnl, outcome) in enumerate(((3, "WON"), (-2, "LOST"), (-1, "LOST"), (-4, "LOST"))):
        _bet(db, cfg, pnl=pnl, outcome=outcome, date=f"2026-11-{15+i:02}T02:00:00+00:00")
    _bet(db, cfg, status="FILLED", cost=5)
    _bet(db, cfg, mode="test", pnl=10000, cost=1)
    _bet(db, cfg, mode="paper", pnl=500, cost=1)
    d = gather_performance(db.conn, "live")
    assert d["pnl"] == -4 and d["staked"] == 45 and d["roi"] == pytest.approx(-4/45)
    assert d["win_rate"] == .25 and len(d["settled"]) == 4
    assert len(d["open"]) == 1 and d["at_risk"] == 5
    assert d["longest_loss"] == 3 and d["average_price"] == .5 and d["implied_payout"] == 2
    assert d["expected_profit"] == pytest.approx(4.0)
    assert d["cumulative"] == [3, 1, 0, -4]
    assert d["daily"][0][0] == "2026-11-14"  # UTC 02:00 belongs to prior ET day
    assert gather_performance(db.conn, "test")["pnl"] == -4
    assert gather_performance(db.conn, "paper")["pnl"] == 500


def test_balance_cache_failure_and_expiry(cfg, monkeypatch):
    import parlaybot.performance as performance
    calls, now = [], [10.0]
    class Client:
        def __init__(self, *args): pass
        def balances(self):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("unavailable")
            return {"balances": [{"currency": "USD", "currentBalance": 23.5}]}
    monkeypatch.setattr(performance, "PolymarketUS", Client)
    cache = BalanceCache(clock=lambda: now[0])
    assert cache.get(cfg) is None and cache.get(cfg) is None and len(calls) == 1
    now[0] += 60
    assert cache.get(cfg) == 23.5 and len(calls) == 2
    assert cache.get(cfg) == 23.5 and len(calls) == 2


def test_performance_escape_charts_and_empty_balance(cfg, db):
    pid = _bet(db, cfg, pnl=5)
    db.conn.execute("UPDATE legs SET title=? WHERE parlay_id=?", ("<script>alert(1)</script>", pid))
    d = gather_performance(db.conn, "live")
    page = render_performance(d, None)
    assert "balance unavailable" in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page and "<script>" not in page
    assert "<svg" in page and "Settled bet number" in page and "Settlement date (ET)" in page
    assert "Expected profit" in page and "Decision" in page
    assert "balance unavailable" not in render_performance(gather_performance(db.conn, "paper"), None)


def test_performance_route_auth_and_paper_does_not_call_balance(server, monkeypatch):
    import parlaybot.performance as performance
    calls = []
    monkeypatch.setattr(performance.BalanceCache, "get", lambda self, cfg: calls.append(1))
    with pytest.raises(urllib.error.HTTPError) as exc:
        _get(server + "/performance")
    assert exc.value.code == 401
    page = _get(server + "/performance?mode=paper", "admin", "correct-horse-battery").read().decode()
    assert ">Results</h1>" in page and "Paper" in page and not calls
    page = _get(server + "/performance?mode=live", "admin", "correct-horse-battery").read().decode()
    assert "balance unavailable" in page and len(calls) == 1
