from unittest.mock import Mock
import pytest
from parlaybot.llm_budget import BudgetStopped,check_budget
from parlaybot.llm_errors import call_with_retry, output_cap, thinking_mode
from parlaybot.picker import call_llm
from parlaybot.dashboard import render_runs


def test_failed_request_without_usage_does_not_block(cfg,db,monkeypatch):
    run=db.new_run("2026-11-23","paper")
    db.save_llm_usage(run,"single_picker","deepseek","deepseek-v4-pro",None,500)
    monkeypatch.setenv("LLM_DAILY_TOKEN_CAP","10000")
    check_budget(db,run,"stats_scout","small",cfg)


def test_empty_response_without_usage_does_not_block(cfg,db,monkeypatch):
    response=Mock(ok=True,status_code=200)
    response.json.return_value={"choices":[{"message":{"content":""},"finish_reason":"stop"}]}
    monkeypatch.setattr("parlaybot.picker.requests.post",Mock(return_value=response))
    run=db.new_run("2026-11-23","paper")
    with pytest.raises(Exception):
        call_with_retry(call_llm,cfg,"fake prompt",db,run,"scout",sleep=lambda _:None,max_attempts=1)
    assert db.conn.execute("SELECT error_type FROM llm_errors").fetchone()[0]=="EMPTY_RESPONSE"
    check_budget(db,run,"scout","small",cfg)


def test_actual_overage_blocks_with_values_and_slate_time(cfg,db,monkeypatch):
    run=db.new_run("2026-11-23","paper")
    db.save_llm_usage(run,"scout","deepseek","deepseek-v4-pro",{"prompt_tokens":90,"completion_tokens":10,"prompt_cache_hit_tokens":0})
    monkeypatch.setenv("LLM_DAILY_TOKEN_CAP","100")
    with pytest.raises(BudgetStopped,match=r"daily token cap: used 100, prompt estimate .*limit 100; slate .* ET"):
        check_budget(db,run,"scout","next",cfg)


def test_usd_cap_blocks_actual_spend_plus_prompt(cfg,db,monkeypatch):
    run=db.new_run("2026-11-23","paper")
    db.save_llm_usage(run,"scout","deepseek","deepseek-v4-pro",{"prompt_tokens":1000,"completion_tokens":100,"prompt_cache_hit_tokens":0})
    monkeypatch.setenv("LLM_DAILY_USD_CAP","0.001")
    with pytest.raises(BudgetStopped,match="daily USD cap"):
        check_budget(db,run,"scout","next",cfg)


def test_length_empty_retries_doubled_and_saves_reasoning(cfg,db,monkeypatch):
    first=Mock(ok=True,status_code=200)
    first.json.return_value={"choices":[{"message":{"content":""},"finish_reason":"length"}],"usage":{"prompt_tokens":10,"completion_tokens":4000,"prompt_cache_hit_tokens":0,"completion_tokens_details":{"reasoning_tokens":4000}}}
    second=Mock(ok=True,status_code=200)
    second.json.return_value={"choices":[{"message":{"content":"{}"},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":20,"prompt_cache_hit_tokens":0,"completion_tokens_details":{"reasoning_tokens":3}}}
    post=Mock(side_effect=[first,second])
    monkeypatch.setattr("parlaybot.picker.requests.post",post)
    run=db.new_run("2026-11-23","paper")
    cap=output_cap.set(4000);think=thinking_mode.set(False)
    try:
        assert call_with_retry(call_llm,cfg,"prompt",db,run,"scout",sleep=lambda _:None)=="{}"
    finally:
        thinking_mode.reset(think);output_cap.reset(cap)
    bodies=[x.kwargs["json"] for x in post.call_args_list]
    assert [x["max_tokens"] for x in bodies]==[4000,8000]
    assert all(x["thinking"]=={"type":"disabled"} for x in bodies)
    assert db.conn.execute("SELECT error_type FROM llm_errors").fetchone()[0]=="OUTPUT_CAP_HIT"
    assert db.conn.execute("SELECT SUM(reasoning_tokens) FROM llm_reasoning_usage").fetchone()[0]==4003
    assert "4,003 reasoning tokens" in render_runs(db.conn)


def test_enabled_thinking_and_output_cap(cfg,db,monkeypatch):
    response=Mock(ok=True,status_code=200)
    response.json.return_value={"choices":[{"message":{"content":"{}"},"finish_reason":"stop"}]}
    post=Mock(return_value=response);monkeypatch.setattr("parlaybot.picker.requests.post",post)
    cap=output_cap.set(8000);think=thinking_mode.set(True)
    try: assert call_llm("fake","deepseek-v4-pro","prompt")=="{}"
    finally: thinking_mode.reset(think);output_cap.reset(cap)
    assert post.call_args.kwargs["json"]["thinking"]=={"type":"enabled"}
    assert post.call_args.kwargs["json"]["max_tokens"]==8000
