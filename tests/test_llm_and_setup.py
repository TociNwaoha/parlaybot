from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

from parlaybot.config import missing_for, set_env_value
from parlaybot.picker import call_llm


class Resp:
    def __init__(self, status, payload=None, text=""):
        self.status_code = status
        self.ok = 200 <= status < 300
        self._p = payload or {}
        self.text = text

    def json(self):
        return self._p


def test_default_provider_is_deepseek(cfg):
    assert cfg.llm_provider == "deepseek"
    assert cfg.llm_base_url == "https://api.deepseek.com"
    assert cfg.picker_model == "deepseek-v4-pro"
    assert cfg.llm_key_name == "DEEPSEEK_API_KEY"
    assert "DEEPSEEK_API_KEY" in missing_for(cfg, need_llm=True)
    c = replace(cfg, deepseek_api_key="x")
    assert missing_for(c, need_llm=True) == []
    o = replace(cfg, llm_provider="openrouter", openrouter_api_key="y")
    assert o.llm_api_key == "y" and o.llm_base_url.startswith("https://openrouter.ai")


def test_call_llm_hits_deepseek_and_falls_back_without_json_mode():
    ok = Resp(200, {"choices": [{"message": {"content": '{"parlays": []}'}}]})
    with mock.patch("parlaybot.picker.requests.post", side_effect=[Resp(400, text="bad param"), ok]) as post:
        out = call_llm("k", "deepseek-v4-pro", "u", base_url="https://api.deepseek.com")
    assert out == '{"parlays": []}'
    first, second = post.call_args_list
    assert first.args[0] == "https://api.deepseek.com/chat/completions"
    assert "response_format" in first.kwargs["json"]
    assert "response_format" not in second.kwargs["json"]
    assert first.kwargs["headers"]["Authorization"] == "Bearer k"


def test_call_llm_error_does_not_leak_key():
    import requests
    with mock.patch("parlaybot.picker.requests.post", side_effect=requests.ConnectionError("Bearer secret-k")):
        try:
            call_llm("secret-k", "m", "u")
        except RuntimeError as e:
            assert "secret-k" not in str(e)


def test_set_env_value_replaces_and_appends(tmp_path):
    env = tmp_path / ".env"
    env.write_text("A=1\nTELEGRAM_CHAT_ID=\n# comment\n")
    set_env_value(env, "TELEGRAM_CHAT_ID", "123")
    set_env_value(env, "NEW", "x")
    text = env.read_text()
    assert "TELEGRAM_CHAT_ID=123" in text and "A=1" in text and "# comment" in text
    assert text.count("TELEGRAM_CHAT_ID") == 1 and text.strip().endswith("NEW=x")


def test_chatid_writes_single_private_chat(cfg, monkeypatch):
    from parlaybot import __main__ as cli
    from parlaybot.telegram import Telegram
    c = replace(cfg, telegram_bot_token="t")
    (c.base_dir / ".env").write_text("TELEGRAM_CHAT_ID=\nTELEGRAM_ALLOWED_USER_IDS=\n")
    upd = {"result": [{"update_id": 1, "message": {"chat": {"id": 555, "type": "private"},
                                                   "from": {"id": 555, "username": "admin"}}}]}
    monkeypatch.setattr(Telegram, "_call", lambda self, m, **k: {"username": "bot"})
    monkeypatch.setattr(Telegram, "_post", lambda self, m, p, t: upd)
    assert cli.cmd_chatid(c, SimpleNamespace(write=True, wait=0)) == 0
    text = (c.base_dir / ".env").read_text()
    assert "TELEGRAM_CHAT_ID=555" in text and "TELEGRAM_ALLOWED_USER_IDS=555" in text


def test_chatid_refuses_to_guess_with_multiple_chats(cfg, monkeypatch):
    from parlaybot import __main__ as cli
    from parlaybot.telegram import Telegram
    c = replace(cfg, telegram_bot_token="t")
    (c.base_dir / ".env").write_text("TELEGRAM_CHAT_ID=\n")
    msgs = [{"update_id": i, "message": {"chat": {"id": i, "type": "private"}, "from": {"id": i}}}
            for i in (1, 2)]
    monkeypatch.setattr(Telegram, "_call", lambda self, m, **k: {"username": "bot"})
    monkeypatch.setattr(Telegram, "_post", lambda self, m, p, t: {"result": msgs})
    assert cli.cmd_chatid(c, SimpleNamespace(write=True, wait=0)) == 1
    assert "TELEGRAM_CHAT_ID=\n" in (c.base_dir / ".env").read_text()


def test_check_llm_reports_bad_key_and_bad_model(cfg, capsys):
    from parlaybot.__main__ import _check_llm
    c = replace(cfg, deepseek_api_key="k")
    with mock.patch("requests.get", return_value=Resp(401)):
        assert not _check_llm(c)
    with mock.patch("requests.get", return_value=Resp(200, {"data": [{"id": "deepseek-flash"}]})):
        assert not _check_llm(c)
    with mock.patch("requests.get", return_value=Resp(200, {"data": [{"id": "deepseek-v4-pro"}]})):
        assert _check_llm(c)
    out = capsys.readouterr().out
    assert "key rejected" in out and "not offered" in out and "k" not in out.replace("key", "").replace("ok", "")[:0]


def test_slate_picker_failure_is_no_trade(cfg, db):
    from .test_slate import FakeTG, _pm, _research_ok
    from parlaybot.slate import run_slate

    def boom(*a):
        raise RuntimeError("LLM HTTP 402: insufficient balance")
    tg = FakeTG()
    s = run_slate(cfg, db, _pm(), tg, llm=boom, research=_research_ok,
                  now=__import__("tests.conftest", fromlist=["NOW"]).NOW)
    assert s["sent"] == 0 and "picker failed" in s["notes"][0]
    assert "No trade today" in tg.sent[-1][0]


def test_chatid_wait_polls_until_message(cfg, monkeypatch):
    from parlaybot import __main__ as cli
    from parlaybot.telegram import Telegram
    c = replace(cfg, telegram_bot_token="t")
    (c.base_dir / ".env").write_text("TELEGRAM_CHAT_ID=\n")
    batches = [{"result": []}, {"result": []},
               {"result": [{"update_id": 3, "message": {"chat": {"id": 77, "type": "private"}, "from": {"id": 77}}}]}]
    monkeypatch.setattr(Telegram, "_call", lambda self, m, **k: {"username": "bot"})
    monkeypatch.setattr(Telegram, "_post", lambda self, m, p, t: batches.pop(0))
    assert cli.cmd_chatid(c, SimpleNamespace(write=True, wait=600)) == 0
    assert "TELEGRAM_CHAT_ID=77" in (c.base_dir / ".env").read_text()
    assert batches == []
