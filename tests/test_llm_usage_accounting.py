import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from parlaybot.llm_errors import call_with_retry
from parlaybot.picker import call_llm
from parlaybot.llm_usage import estimate_cost, usage_fields
from parlaybot.dashboard import render_runs
from parlaybot.dashboard_today import gather_today, render_today


def test_response_usage_is_recorded_with_cache_and_cost(cfg, db, monkeypatch):
    response = Mock(ok=True, status_code=200)
    response.json.return_value = {
        'choices': [{'message': {'content': '{"parlays":[]}'}}],
        'usage': {'prompt_tokens':1000, 'completion_tokens':100, 'prompt_cache_hit_tokens':400}
    }
    post = Mock(return_value=response)
    monkeypatch.setattr('parlaybot.picker.requests.post', post)
    run=db.new_run('2026-11-22','paper')
    raw=call_with_retry(call_llm,cfg,'fake prompt',db,run,'stats_scout',sleep=lambda _:None)
    assert json.loads(raw)=={'parlays':[]}
    row=db.conn.execute('SELECT * FROM llm_usage WHERE run_id=?',(run,)).fetchone()
    assert (row['prompt_tokens'],row['completion_tokens'],row['cache_hit_tokens'])==(1000,100,400)
    assert row['estimated_usd'] == pytest.approx((600*1.32+400*.044+100*3.96)/1000000)
    assert '1,100 known tokens' in render_runs(db.conn)
    data=gather_today(db.conn)
    assert data['llm_today']['tokens'] == 1100
    assert '1,100 known tokens' in render_today(data,'')


def test_missing_usage_is_unknown(db):
    run=db.new_run('2026-11-22','paper')
    db.save_llm_usage(run,'judge','deepseek','deepseek-v4-pro',None)
    row=db.conn.execute('SELECT * FROM llm_usage WHERE run_id=?',(run,)).fetchone()
    assert row['prompt_tokens'] is None and row['estimated_usd'] is None
    assert 'incomplete usage' in render_runs(db.conn)
    assert usage_fields({'prompt_tokens':10,'completion_tokens':2,'prompt_tokens_details':{'cached_tokens':5}})==(10,2,5)
    assert estimate_cost('deepseek','unknown',10,2,5) is None
