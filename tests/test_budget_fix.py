import json
import pytest
from parlaybot.llm_budget import BudgetStopped, check_budget
from parlaybot.llm_errors import usage_callback
from parlaybot.slate import run_slate
from .conftest import NOW
from .test_slate import _pm, _research_ok, FakeTG


def test_historical_rejected_402_does_not_block_budget(cfg,db):
    old=db.new_run("2026-11-22","live")
    db.save_llm_usage(old,"single_picker","deepseek","deepseek-v4-pro",None)
    db.save_llm_error(old,"single_picker",1,{"error_type":"HTTPError","message":"rejected","http_status":402,"body":""})
    run=db.new_run("2026-11-22","paper")
    check_budget(db,run,"stats_scout","prompt",cfg)
    assert db.conn.execute("SELECT COUNT(*) FROM llm_budget_reservations").fetchone()[0]==0


def test_unknown_usage_does_not_block(cfg,db):
    run=db.new_run("2026-11-22","live")
    db.save_llm_usage(run,"single_picker","deepseek","deepseek-v4-pro",None)
    db.save_llm_usage(run,"single_picker","deepseek","deepseek-v4-pro",None)
    check_budget(db,run,"stats_scout","prompt",cfg)


def test_legacy_picker_records_usage_without_reservation(cfg,db):
    def llm(key,model,prompt):
        usage_callback.get()({"prompt_tokens":100,"completion_tokens":20,"prompt_cache_hit_tokens":50},200)
        return json.dumps({"parlays":[]})
    run_slate(cfg,db,_pm(),FakeTG(),now=NOW,llm=llm,research=_research_ok)
    row=db.conn.execute("SELECT agent,prompt_tokens,completion_tokens FROM llm_usage").fetchone()
    assert tuple(row)==("legacy_picker",100,20)
    assert db.conn.execute("SELECT COUNT(*) FROM llm_budget_reservations").fetchone()[0]==0


def test_legacy_picker_stops_before_model_at_cap(cfg,db,monkeypatch):
    monkeypatch.setenv("LLM_RUN_TOKEN_CAP","1")
    calls=[]
    summary=run_slate(cfg,db,_pm(),FakeTG(),now=NOW,llm=lambda *args:calls.append(1),research=_research_ok)
    assert not calls
    assert any("BUDGET_STOPPED" in x for x in summary["notes"])
    assert "BUDGET_STOPPED" in db.conn.execute("SELECT notes FROM runs ORDER BY id DESC").fetchone()[0]
