import base64
from dataclasses import replace
from datetime import timedelta
from unittest import mock

import pytest
from nacl.signing import VerifyKey, SigningKey

from parlaybot import pricer
from parlaybot.db import leg_key
from parlaybot.executor import Executor
from parlaybot.markets import Candidate, Game, build_slate
from parlaybot.picker import build_prompt, parse_proposals
from parlaybot.pm_client import PMError, sign_headers
from parlaybot.risk import check
from parlaybot.settle import report, settle_all
from parlaybot.telegram import card, parse_callback

from .conftest import NOW, TIP, FakeClock, FakePM


# ------------------------------------------------------------------ auth
def test_signature_matches_official_sdk():
    from polymarket_us.auth import create_auth_headers
    seed = bytes(SigningKey.generate())
    secret = base64.b64encode(seed).decode()
    with mock.patch("time.time", return_value=1_700_000_000.123):
        sdk = create_auth_headers("kid", secret, "POST", "/v1/rfqs")
        ours = sign_headers("kid", secret, "POST", "/v1/rfqs")
    assert ours == sdk
    VerifyKey(bytes(SigningKey(seed).verify_key)).verify(
        f"{ours['X-PM-Timestamp']}POST/v1/rfqs".encode(), base64.b64decode(ours["X-PM-Signature"]))


def test_signature_accepts_64_byte_secret():
    seed = bytes(SigningKey.generate())
    sk64 = base64.b64encode(seed + bytes(SigningKey(seed).verify_key)).decode()
    sk32 = base64.b64encode(seed).decode()
    assert sign_headers("k", sk64, "GET", "/x", 1) == sign_headers("k", sk32, "GET", "/x", 1)


# ---------------------------------------------------------------- pricer
KW = dict(shrink=0.5, fee_rate=0.05, min_edge=0.04, min_price=0.40, max_price=0.60, stake_usd=5)


def test_pricer_accepts_real_edge():
    r = pricer.price(0.65, [0.80, 0.62], **KW)      # indep 0.496, p_used 0.573
    assert r.ok, r.reason
    assert r.limit_price >= r.indicative_price
    assert r.p_used - r.limit_price - pricer.fee(0.05, r.limit_price) >= 0.04 - 1e-9
    assert r.qty == int(5 // r.limit_price)


def test_pricer_rejects_model_that_merely_agrees_with_market():
    r = pricer.price(0.50, [0.80, 0.625], **KW)      # model == market -> no edge
    assert not r.ok and "below indicative" in r.reason


def test_pricer_rejects_outside_target_payout():
    r = pricer.price(0.9, [0.95, 0.95], **KW)
    assert not r.ok and "outside target" in r.reason


def test_pricer_rejects_missing_leg_price():
    assert not pricer.price(0.6, [0.8, None], **KW).ok


# ---------------------------------------------------------------- picker
def _games():
    g = Game("Warriors vs Jazz", TIP, ["ev"], [
        Candidate("gsw-win", "Warriors vs Jazz", "Warriors", 0.80, 0.78),
        Candidate("curry-20", "Stephen Curry 20+ points", "Yes", 0.62, 0.60),
        Candidate("jazz-win", "Warriors vs Jazz", "Jazz", 0.22, 0.20),
    ])
    return [g]


def test_picker_validates_ids_and_joint():
    _, idx = build_prompt(_games(), {0: "r"}, 3, 2, 3)
    text = ('{"parlays": ['
            '{"legs":[{"id":"g0m0","p":0.82},{"id":"g0m1","p":0.7}],"p_joint":0.6,"rationale":"ok"},'
            '{"legs":[{"id":"g0m0","p":0.82},{"id":"g9m9","p":0.7}],"p_joint":0.5},'
            '{"legs":[{"id":"g0m0","p":0.82},{"id":"g0m1","p":0.7}],"p_joint":0.75},'
            '{"legs":[{"id":"g0m0","p":0.82}],"p_joint":0.8},'
            '{"legs":[{"id":"g0m0","p":0.82},{"id":"g0m0","p":0.82}],"p_joint":0.6}]}')
    props, problems = parse_proposals(text, idx, 2, 3)
    assert len(props) == 1
    assert props[0].legs[0]["market_slug"] == "gsw-win"
    assert props[0].legs[1]["market_price"] == 0.62
    joined = " ".join(problems)
    assert "unknown candidate" in joined and "p_joint" in joined
    assert "outside 2-3" in joined and "same market" in joined


def test_picker_garbage_output_is_no_trade():
    _, idx = build_prompt(_games(), {0: "r"}, 3, 2, 3)
    props, problems = parse_proposals("sorry, I can't", idx, 2, 3)
    assert props == [] and problems


# --------------------------------------------------------------- markets
def test_build_slate_groups_prop_events_into_game():
    events = [
        {"slug": "gsw-uta", "title": "Warriors vs Jazz", "startTime": TIP.isoformat(),
         "markets": [{"slug": "gsw-win", "title": "Warriors vs Jazz", "outcome": "Warriors"},
                     {"slug": "spread", "title": "Spread -8.5", "outcome": "Warriors"}]},
        {"slug": "gsw-uta-props", "title": "Warriors vs Jazz player props", "startTime": TIP.isoformat(),
         "markets": [{"slug": "curry-20", "title": "Stephen Curry points 20+", "outcome": "Yes"}]},
        {"slug": "old", "title": "Lakers vs Suns", "startTime": (NOW - timedelta(hours=3)).isoformat(),
         "markets": [{"slug": "lal-win", "title": "Lakers win", "outcome": "Lakers"}]},
        {"slug": "closed", "title": "Bulls vs Heat", "closed": True, "startTime": TIP.isoformat(),
         "markets": [{"slug": "chi", "title": "Bulls win", "outcome": "Bulls"}]},
    ]
    from parlaybot.markets import is_strategy_market
    assert is_strategy_market("Warriors vs Jazz", "Warriors")
    assert is_strategy_market("Stephen Curry points 20+", "Yes")
    assert not is_strategy_market("Warriors vs Jazz spread -8.5", "Warriors")
    assert not is_strategy_market("Warriors vs Jazz total points", "Over 228.5")
    assert not is_strategy_market("Warriors vs Jazz 1st half winner", "Warriors")
    games = build_slate(events, NOW, 10)
    assert len(games) == 1
    assert {c.slug for c in games[0].candidates} == {"gsw-win", "curry-20"}  # spread filtered out


# ------------------------------------------------------------- db + risk
def _insert(db, cfg, status="PENDING", mode="paper", qty=10, limit=0.50, expires=None, tip=TIP):
    run = db.new_run("2026-11-10", mode)
    return db.insert_parlay(run, dict(
        mode=mode, game_label="Warriors vs Jazz", tip_time=tip.isoformat(), model_p_joint=0.65,
        market_p_indep=0.496, p_used=0.573, indicative_price=0.496, limit_price=limit,
        fee_est=0.0125, edge_est=0.06, rationale="r", status=status, stake_usd=5, qty=qty,
        expires_at=(expires or TIP).isoformat()),
        [{"market_slug": "gsw-win", "side": "SIDE_BUY", "title": "Warriors", "model_p": 0.82, "market_price": 0.80},
         {"market_slug": "curry-20", "side": "SIDE_BUY", "title": "Curry 20+", "model_p": 0.7, "market_price": 0.62}])


def test_transition_is_compare_and_set(db, cfg):
    pid = _insert(db, cfg)
    assert db.transition(pid, ["PENDING"], "APPROVED")
    assert not db.transition(pid, ["PENDING"], "APPROVED")   # second tap does nothing


def test_risk_caps(db, cfg):
    assert check(cfg, db, cost_usd=5, tip_time=TIP, now_utc=NOW).ok
    assert not check(cfg, db, cost_usd=26, tip_time=TIP, now_utc=NOW).ok         # daily cap 25
    assert not check(cfg, db, cost_usd=5, tip_time=NOW + timedelta(minutes=5), now_utc=NOW).ok
    cfg.kill_file.write_text("x")
    r = check(cfg, db, cost_usd=5, tip_time=TIP, now_utc=NOW)
    assert not r.ok and "kill" in r.reasons[0]


def test_duplicate_detection(db, cfg):
    _insert(db, cfg)
    key = leg_key([{"market_slug": "curry-20", "side": "SIDE_BUY"}, {"market_slug": "gsw-win", "side": "SIDE_BUY"}])
    assert db.duplicate_exists(key, "2000-01-01")


# -------------------------------------------------------------- executor
def _ex(cfg, db, pm, live=True):
    clock = FakeClock()
    c = replace(cfg, live_trading=live)
    return Executor(c, db, pm, sleep=clock.sleep, clock=clock)


@pytest.fixture(autouse=True)
def _freeze_now(monkeypatch):
    import parlaybot.executor as ex_mod

    class _DT(ex_mod.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW
    monkeypatch.setattr(ex_mod, "datetime", _DT)


def test_live_happy_path(db, cfg):
    pid = _insert(db, cfg, mode="live")
    pm = FakePM()
    res = _ex(cfg, db, pm).approve(pid, 42)
    assert res.status == "FILLED", res.message
    p = db.get(pid)
    assert p["fill_qty"] == 10 and p["fill_price"] == 0.48 and p["rfq_id"] == "rfq-1"
    names = [c[0] for c in pm.calls]
    assert names == ["create_combo", "create_rfq", "accept"]
    assert pm.calls[1] == ("create_rfq", "COMBO-1", 10)
    assert pm.calls[2][3] == "SIDE_BUY"


def test_live_quote_above_limit_buys_nothing(db, cfg):
    pid = _insert(db, cfg, mode="live", limit=0.45)
    pm = FakePM(quotes=[{"id": "q1", "status": "QUOTE_STATUS_ACTIVE", "buyPrice": "0.52"}])
    res = _ex(cfg, db, pm).approve(pid, 42)
    assert res.status == "NO_FILL"
    assert ("delete_rfq", "rfq-1") in pm.calls
    assert not any(c[0] == "accept" for c in pm.calls)


def test_live_takes_cheapest_quote(db, cfg):
    pid = _insert(db, cfg, mode="live")
    pm = FakePM(quotes=[{"id": "q1", "status": "QUOTE_STATUS_ACTIVE", "buyPrice": "0.49"},
                        {"id": "q2", "status": "QUOTE_STATUS_ACTIVE", "buyPrice": "0.47"},
                        {"id": "q3", "status": "QUOTE_STATUS_DELETED", "buyPrice": "0.30"}])
    _ex(cfg, db, pm).approve(pid, 42)
    assert ("accept", "rfq-1", "q2", "SIDE_BUY") in pm.calls


def test_live_no_quotes(db, cfg):
    pid = _insert(db, cfg, mode="live")
    res = _ex(cfg, db, FakePM(quotes=[])).approve(pid, 42)
    assert res.status == "NO_FILL" and "no quotes" in res.message


def test_live_maker_declines_last_look(db, cfg):
    pid = _insert(db, cfg, mode="live")
    res = _ex(cfg, db, FakePM(final_status="QUOTE_STATUS_DELETED")).approve(pid, 42)
    assert res.status == "NO_FILL" and "last look" in res.message


def test_live_rfq_timeout_reconciles_not_retries(db, cfg):
    pid = _insert(db, cfg, mode="live")
    pm = FakePM(rfq_error=PMError("timeout", outcome_unknown=True))
    _ex(cfg, db, pm).approve(pid, 42)
    assert [c[0] for c in pm.calls].count("create_rfq") == 1
    assert db.get(pid)["rfq_id"] == "rfq-found"


def test_live_unconfirmed_fill_is_unknown_not_filled(db, cfg):
    pid = _insert(db, cfg, mode="live")
    res = _ex(cfg, db, FakePM(order={"order": {}})).approve(pid, 42)
    assert res.status == "UNKNOWN" and "reconcile" in res.message


def test_double_approve_executes_once(db, cfg):
    pid = _insert(db, cfg, mode="live")
    pm = FakePM()
    ex = _ex(cfg, db, pm)
    ex.approve(pid, 42)
    second = ex.approve(pid, 42)
    assert "already" in second.message
    assert [c[0] for c in pm.calls].count("accept") == 1


def test_expired_card_cannot_execute(db, cfg):
    pid = _insert(db, cfg, mode="live", tip=NOW - timedelta(minutes=16))
    pm = FakePM()
    assert _ex(cfg, db, pm).approve(pid, 42).status == "EXPIRED"
    assert pm.calls == []


def test_risk_blocks_at_approve_time(db, cfg):
    pid = _insert(db, cfg, mode="live")
    cfg.kill_file.write_text("x")
    pm = FakePM()
    res = _ex(cfg, db, pm).approve(pid, 42)
    assert res.status == "FAILED" and pm.calls == []


def test_live_card_blocked_when_live_switch_turned_off(db, cfg):
    pid = _insert(db, cfg, mode="live")
    pm = FakePM()
    res = _ex(cfg, db, pm, live=False).approve(pid, 42)
    assert res.status == "FAILED" and pm.calls == []


def test_paper_fill_and_price_move(db, cfg):
    pid = _insert(db, cfg)
    res = _ex(cfg, db, FakePM(asks={"gsw-win": 0.80, "curry-20": 0.62}), live=False).approve(pid, 42)
    assert res.status == "FILLED"
    pid2 = _insert(db, cfg)
    db.conn.execute("DELETE FROM legs WHERE parlay_id=? AND idx=1", (pid2,))
    db.conn.execute("UPDATE legs SET market_slug='other' WHERE parlay_id=?", (pid2,))
    res2 = _ex(cfg, db, FakePM(asks={"other": 0.90}), live=False).approve(pid2, 42)
    assert res2.status == "NO_FILL"


# ---------------------------------------------------------------- settle
def test_settlement_payout_and_early_loss(db, cfg):
    won = _insert(db, cfg, status="FILLED")
    db.update(won, fill_qty=10, fill_price=0.5, cost_usd=5.12)
    lost = _insert(db, cfg, status="FILLED")
    db.update(lost, fill_qty=10, fill_price=0.5, cost_usd=5.12)
    pm = FakePM()
    # first leg settles YES for both; second leg unknown for `won`, but `lost` gets a 0 on leg 1
    pm.settlements = {"gsw-win": 1.0}
    assert settle_all(db, pm) == []                       # nothing decidable yet
    pm.settlements = {"gsw-win": 1.0, "curry-20": 1.0}
    db.conn.execute("UPDATE legs SET market_slug='gsw-loss', settlement=NULL WHERE parlay_id=? AND idx=0",
                    (lost,))
    pm.settlements["gsw-loss"] = 0.0
    settle_all(db, pm)
    assert db.get(won)["outcome"] == "WON" and db.get(won)["pnl_usd"] == pytest.approx(4.88)
    assert db.get(lost)["outcome"] == "LOST" and db.get(lost)["pnl_usd"] == pytest.approx(-5.12)
    assert "Brier" in report(db)


# -------------------------------------------------------------- telegram
def test_callback_parsing_and_card(db, cfg):
    assert parse_callback("a:7") == ("approve", 7)
    assert parse_callback("d:7") == ("decline", 7)
    assert parse_callback("x:7") is None and parse_callback("a:zz") is None
    pid = _insert(db, cfg)
    text = card(db.get(pid), db.legs(pid), mode="paper")
    assert "max pay 0.50" in text and "Injury reports lag" in text and "PAPER" in text


def test_unauthorized_user_cannot_approve(db, cfg):
    from parlaybot.bot import handle
    from parlaybot.telegram import Telegram
    tg = Telegram("t", "100", frozenset({42}))
    tg.answer = mock.Mock()
    tg.edit = mock.Mock()
    ex = mock.Mock()
    upd = {"callback_query": {"id": "c", "data": "a:1", "from": {"id": 999},
                              "message": {"message_id": 5, "chat": {"id": 100}}}}
    handle(upd, cfg, db, tg, ex)
    ex.approve.assert_not_called()
    upd["callback_query"]["from"]["id"] = 42
    upd["callback_query"]["message"]["chat"]["id"] = 555            # right user, wrong chat
    handle(upd, cfg, db, tg, ex)
    ex.approve.assert_not_called()
