import json
import shutil
from pathlib import Path

import pytest

from parlaybot.council import CouncilError, run_council, stable_id
from parlaybot.markets import Candidate, Game
from parlaybot.strategy_phase1 import strategies
from .conftest import TIP


def test_passing_top40_without_raw_logs(cfg,db):
    shutil.copytree(Path(__file__).resolve().parent.parent/'agents',cfg.base_dir/'agents')
    game=Game("Game",TIP,game_key="g",spread_margin=4,spread_favorite="Home")
    idx={};evidence=[];players=[]
    for i in range(45):
        name=f"Player{i}"
        candidate=Candidate(f"m{i}",name+" points","Over",yes_ask=.8,kind="prop",player=name,stat="PTS",line=10,event_slug="g",combo_enabled=True)
        report={"passed":i!=44,"color":"RED" if i==44 else "GREEN","measurements":{"cushion":i/100},"candidate":{"team":"Home"}}
        idx[str(i)]=(game,candidate)
        evidence.append((game,candidate,report))
        players.append({"name":name,"team":"Home","game_logs":[{"PTS":20,"raw_marker":"SECRET_RAW_LOG"}]})
    prompts=[]
    def model(key,model,prompt):
        prompts.append(prompt)
        raise RuntimeError("mock failure")
    run=db.new_run('2026-11-22','paper')
    research={"Game":{"rosters":{"Home":[f"Player{i}" for i in range(45)],"Away":["Opponent"]},"players":players,"injuries":[]}}
    with pytest.raises(CouncilError):
        run_council(cfg,db,run,strategies(True)[0],idx,evidence,research,[],model)
    assert len(prompts)==2
    payload=json.loads(prompts[0].split('INPUT:\n',1)[1].split('\n\nAGENT INSTRUCTIONS:',1)[0])
    assert len(payload['board'])==40
    ids={x['id'] for x in payload['board']}
    assert stable_id(idx['44'][1]) not in ids
    assert stable_id(idx['0'][1]) not in ids
    assert stable_id(idx['43'][1]) in ids
    assert 'SECRET_RAW_LOG' not in prompts[0]
    assert payload['board'][0]['l10']==[20]
    assert prompts[0].split('INPUT:',1)[0]==prompts[1].split('INPUT:',1)[0]


def test_budget_counts_only_reported_tokens(cfg,db,monkeypatch):
    from parlaybot.llm_budget import BudgetStopped,check_budget
    run=db.new_run("2026-11-22","paper")
    monkeypatch.setenv("LLM_RUN_TOKEN_CAP","1000")
    db.save_llm_usage(run,"stats_scout","deepseek","deepseek-v4-pro",None)
    check_budget(db,run,"stats_scout","a"*300,cfg)
    db.save_llm_usage(run,"stats_scout","deepseek","deepseek-v4-pro",{"prompt_tokens":900,"completion_tokens":100,"prompt_cache_hit_tokens":0})
    with pytest.raises(BudgetStopped,match="run token cap"):
        check_budget(db,run,"stats_scout","a"*300,cfg)

def test_output_cap_sent_without_network(cfg,db,monkeypatch):
    from unittest.mock import Mock
    from parlaybot.llm_errors import output_cap,call_with_retry
    from parlaybot.picker import call_llm
    response=Mock(ok=True,status_code=200)
    response.json.return_value={"choices":[{"message":{"content":"{}"}}],"usage":{"prompt_tokens":1,"completion_tokens":1,"prompt_cache_hit_tokens":0}}
    post=Mock(return_value=response)
    monkeypatch.setattr("parlaybot.picker.requests.post",post)
    token=output_cap.set(1200)
    try:
        run=db.new_run("2026-11-22","paper")
        call_with_retry(call_llm,cfg,"prompt",db,run,"stats_scout")
    finally:
        output_cap.reset(token)
    assert post.call_args.kwargs["json"]["max_tokens"]==1200
