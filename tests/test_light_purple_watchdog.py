import json
from datetime import datetime, timedelta, timezone

import pytest

from parlaybot import light_purple_test as paper, light_purple_watchdog as watchdog

NOW = datetime(2027, 1, 5, 22, 40, tzinfo=timezone.utc)      # 17:40 ET


@pytest.fixture
def setup(tmp_path):
    database, sent = tmp_path / "lp.db", []

    def build(players=525, status="ok"):
        conn = paper.connect(database)
        if players is not None:
            with conn:
                conn.execute("INSERT INTO light_purple_reports VALUES('2027-01-05','x',?)", (json.dumps([["P", "A", "C", None]] * players + [["Q", None, "C", None]] * 50),))
        if status:
            paper.log_run(conn, NOW - timedelta(days=1), "record", status)
        conn.close()

    return build, sent, lambda now=NOW, send=sent.append: watchdog.check(send, now, database, tmp_path / "memory.json")


@pytest.mark.parametrize("status", ["ok", "partial", "warming_up"])
def test_silent_when_all_is_well(setup, status):
    build, sent, check = setup
    build(status=status)
    assert check() == "all well" and sent == []


@pytest.mark.parametrize("players,status,words", [(None, "ok", "missing"), (0, "ok", "only 0"), (299, "ok", "only 299"), (525, "error", "crashed"),
                                                  (525, "market_error", "Polymarket"), (525, "rules_changed", "rule files"), (525, None, "did not run")])
def test_one_alert_per_problem_day(setup, players, status, words):
    build, sent, check = setup
    build(players, status)
    check()
    assert check() == "already alerted today"
    assert len(sent) == 1 and words in sent[0]


def test_two_problems_make_one_message(setup):
    build, sent, check = setup
    build(None, "error")
    check()
    assert len(sent) == 1 and "missing" in sent[0] and "crashed" in sent[0]


def test_alerts_again_the_next_day(setup):
    build, sent, check = setup
    build(None)
    check()
    check(NOW + timedelta(days=1))
    assert len(sent) == 2


def test_missing_database_alerts(setup):
    _, sent, check = setup
    check()
    assert "could not be read" in sent[0]


def test_failed_send_is_not_remembered(setup):
    build, sent, check = setup
    build(None)

    def broken(text):
        raise RuntimeError("down")
    with pytest.raises(RuntimeError):
        check(send=broken)
    check()
    assert len(sent) == 1


def test_first_day_does_not_expect_an_earlier_run(setup, tmp_path):
    build, _, _ = setup
    build(None, None)
    assert watchdog.problems(tmp_path / "lp.db", datetime(2026, 12, 30, 22, 40, tzinfo=timezone.utc)) == ["today's injury list is missing, so nothing will be entered tonight"]


def test_existing_telegram_channel_is_used(monkeypatch):
    import types
    from parlaybot import config, telegram
    calls = []
    monkeypatch.setattr(config, "load_config", lambda: types.SimpleNamespace(telegram_bot_token="t", telegram_chat_id="7", telegram_allowed_user_ids=("7",)))
    monkeypatch.setattr(telegram, "Telegram", lambda *a: types.SimpleNamespace(send=lambda text: calls.append((a[1], text))))
    watchdog.telegram_send("a < b")
    assert calls == [("7", "a &lt; b")]
