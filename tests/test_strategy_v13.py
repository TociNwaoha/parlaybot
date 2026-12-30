import json
from datetime import timedelta
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from parlaybot.council import CouncilError, run_council, stable_id
from parlaybot.markets import Candidate, Game
from parlaybot.picker import structured_reason_errors
from parlaybot.strategy_phase1 import evaluate_leg, strategies, validate_parlay
from .conftest import NOW, TIP
from .test_strategy_phase1 import cand, leg, logs

A,C,B=strategies(True)


def test_strategy_a_same_game_optional_moneyline_and_roles():
    star=leg('star',stat='PTS',is_star=True)
    role=leg('role',stat='REB',is_star=False,player='big')
    assert not validate_parlay(A,[star,role])
    assert 'A same game' in validate_parlay(A,[star,{**role,'event_slug':'other'}])
    assert 'A role-player leg required' not in validate_parlay(A,[star,{**star,'market_slug':'star2'}])
    assert 'A star leg required' in validate_parlay(A,[role,{**role,'market_slug':'role2'}])
    assert 'leg count' not in validate_parlay(A,[star,role,leg('r2',stat='REB',is_star=False),leg('r3',stat='AST',is_star=False),leg('r4',stat='REB',is_star=False)])


def test_nine_point_spread_applies_only_favored_stars():
    args={'team':'Home','spread_favorite':'Home','spread_required':True}
    below=evaluate_leg(cand(line=19),logs(),'G','',TIP,NOW,A,spread_margin=8.5,is_star=True,**args)
    star=evaluate_leg(cand(line=19),logs(),'G','',TIP,NOW,A,spread_margin=9,is_star=True,**args)
    other=evaluate_leg(cand(line=19),logs(),'G','',TIP,NOW,A,spread_margin=9,is_star=False,**args)
    assert below['color'] in ('GREEN','PURPLE') and star['color']=='RED' and other['color'] in ('GREEN','PURPLE')
    rebound=evaluate_leg(cand(stat='REB',line=5),[{**x,'AST':4} for x in logs()],'C','',TIP,NOW,A,spread_margin=9,is_star=True,**args)
    assert rebound['color'] in ('GREEN','PURPLE')


def test_structured_reasons_are_conditional_and_not_free_text():
    g=Game('game',TIP,spread_margin=9); ml=cand(kind='moneyline'); ml.slug='ml'
    prop=cand(); prop.slug='prop'; idx={'m':(g,ml),'p':(g,prop)}
    data={'parlays':[{'legs':[{'id':'m','p':.8,'why':'matchup'},{'id':'p','p':.8,'why':'recent form'}], 'risks':'weakest p; blowout injury'}]}
    errors=structured_reason_errors(json.dumps(data),idx)
    assert len(errors)==3 and any('weakest_leg' in e for e in errors)
    data['parlays'][0].update(weakest_leg={'id':'p','why':'minutes'},moneyline_reason='injuries',blowout_note='star could sit')
    assert not structured_reason_errors(json.dumps(data),idx)


def test_moneyline_used_once_atomically(db):
    run=db.new_run('2026-11-19','live')
    ml={'market_slug':'moneyline','side':'SIDE_BUY','stat':None,'team':'Team A'}
    fields={'status':'PENDING','status_reason':None,'strategy':'A','mode':'live','variant':'single'}
    first=db.insert_parlay(run,fields,[ml],daily_caps=('2000-01-01',8,5))
    second=db.insert_parlay(run,fields,[{**ml,'market_slug':'another'}],daily_caps=('2000-01-01',8,5))
    assert db.get(first)['status']=='PENDING' and db.get(second)['status']=='PRICER_REJECTED'
    assert 'moneyline' in db.get(second)['status_reason']


def test_council_retries_schema_records_hashes_and_stays_paper(cfg,db):
    shutil.copytree(Path(__file__).resolve().parent.parent/'agents',cfg.base_dir/'agents')
    c1=Candidate('a','A points','Over',yes_ask=.8,kind='prop',player='A',stat='PTS',line=10,event_slug='g',combo_enabled=True)
    c2=Candidate('b','B rebounds','Over',yes_ask=.75,kind='prop',player='B',stat='REB',line=5,event_slug='g',combo_enabled=True)
    game=Game('Game',TIP,candidates=[c1,c2],game_key='g',spread_margin=4,spread_favorite='Home')
    idx={'x':(game,c1),'y':(game,c2)}
    report={'color':'GREEN','passed':True,'measurements':{},'candidate':{}}
    evidence=[(game,c1,report),(game,c2,report)]; ids=[stable_id(c1),stable_id(c2)]
    calls=[]
    settings=[]
    def model(key,model,prompt):
        from parlaybot.llm_errors import output_cap, thinking_mode
        settings.append((output_cap.get(),thinking_mode.get()))
        names=['stats_scout','lineup_scout','matchup_scout','offense_scout','parlay_builder','skeptic','judge']
        titles=['# Stats Scout','# Lineup Scout','# Matchup & Injury Scout','# Offense Scout','# Parlay Builder','# Skeptic','# Judge']
        name=next(n for n,title in zip(names,titles) if title in prompt)
        calls.append((name,prompt))
        if name=='stats_scout' and sum(n=='stats_scout' for n,_ in calls)==1: return '{}'
        grades=[{'leg_id':i,'p':.9,'verdict':'strong','reason':'role and sample support'} for i in ids]
        if name=='stats_scout':
            return json.dumps({'legs':[{**g,'market':'fair'} for g in grades]})
        if name=='lineup_scout': return json.dumps({'teams':[],'legs':[{**g,'lineup_fact':'no changes'} for g in grades]})
        if name=='matchup_scout':
            from parlaybot.council import stable_game_id
            return json.dumps({'games':[{'game_id':stable_game_id(game),'game_type':'normal','blowout_risk':'low','blowout_reason':'low spread','role_changes':[],'moneyline_view':{'side':'none','reason':'no view'}}],'legs':grades})
        if name=='offense_scout': return json.dumps({'teams':[],'legs':[{**g,'role_match':True} for g in grades]})
        if name=='parlay_builder': return json.dumps({'parlays':[{'parlay_id':'P1','strategy':'A','legs':ids,'why':'role and numbers','weakest_leg':{'leg_id':ids[0],'why':'minutes'},'moneyline_reason':None,'blowout_note':None,'correlation':'shared game','yellow_reasons':{}}]})
        if name=='skeptic': return json.dumps({'reviews':[{'parlay_id':'P1','weakest_leg':ids[0],'how_it_loses':'star minutes fall','failure_risk':'medium','keep':True}]})
        return json.dumps({'picks':[{'parlay_id':'P1','p_joint':.7,'case':'two strong roles','main_risk':'minutes','weakest_leg':{'id':ids[0],'why':'minutes'}}],'passed_on':[]})
    run=db.new_run('2026-11-19','paper')
    raw,stable,details=run_council(cfg,db,run,A,idx,evidence,{'Game':{'rosters':{'Home':['A'],'Away':['B']},'injuries':[]}},[],model)
    assert set(stable)==set(ids) and json.loads(raw)['parlays'][0]['weakest_leg']['id']==ids[0]
    assert len(calls)==8 and 'Your prior output failed validation:' in calls[1][1]
    assert settings == [(4000,False)]*5 + [(8000,True),(4000,True),(4000,True)]
    assert all('\"rosters\"' in p and '\"injuries\"' in p for _,p in calls)
    assert all(p.startswith((cfg.base_dir/'agents'/'PLAYBOOK.md').read_text()) for _,p in calls)
    assert len({p.split('INPUT:',1)[0] for _,p in calls}) == 1
    assert db.conn.execute('select count(distinct agent) from agent_outputs where run_id=?',(run,)).fetchone()[0]==8


def test_watchlist_only_when_edge_alone_fails():
    from parlaybot.pricer import Priced, watchlist_edge
    from dataclasses import replace
    fee=lambda rate,price:.04
    under=Priced(False,'limit 0.50 is below indicative 0.55',p_used=.61,indicative_price=.55)
    assert 0 < watchlist_edge(under,A,0,fee,[]) < A.min_edge
    assert watchlist_edge(under,A,0,fee,['injury']) is None
    assert watchlist_edge(replace(under,p_used=.57),A,0,fee,[]) is None
    assert watchlist_edge(replace(under,reason='stake too small'),A,0,fee,[]) is None
    assert watchlist_edge(replace(under,indicative_price=.8),A,0,fee,[]) is None


def test_watchlist_settlement_is_hypothetical_and_not_a_trade(cfg,db):
    from parlaybot.settle import settle_all
    from parlaybot.performance import gather_performance, render_performance
    from .conftest import FakePM
    pm=FakePM(); pm.settlements={'leg':1}
    run=db.new_run('2026-11-19','paper')
    p=db.insert_parlay(run,{'mode':'paper','strategy':'C','variant':'single','status':'WATCHLIST',
                             'hypo_qty':3,'hypo_cost_usd':1.8},[{'market_slug':'leg','side':'SIDE_BUY'}])
    settle_all(db,pm)
    assert db.get(p)['status']=='WATCHLIST' and db.get(p)['outcome']=='WON'
    assert db.get(p)['hypo_pnl_usd']==1.2 and db.get(p)['pnl_usd'] is None
    performance=gather_performance(db.conn,'paper',variant='single')
    assert performance['watchlist_pnl']==1.2 and performance['pnl']==0
    assert 'Watchlist hypothetical' in render_performance(performance)


def test_paper_council_must_not_become_live(cfg,db):
    from parlaybot.executor import Executor
    from .test_core import _insert
    from .conftest import FakePM
    from dataclasses import replace
    from datetime import datetime,timedelta,timezone
    tip=datetime.now(timezone.utc)+timedelta(hours=2)
    pid=_insert(db,cfg,status='PENDING',mode='live',tip=tip,expires=tip,qty=2,limit=.5)
    db.update(pid,strategy='A',spec_version=13,variant='council')
    pm=FakePM()
    result=Executor(replace(cfg,live_trading=True),db,pm).approve(pid,42)
    assert result.status=='FAILED' and not pm.calls


def test_contender_clash_requires_both_teams_and_no_moneyline():
    star=leg('a',stat='PTS',is_star=True,team='Home')
    role=leg('b',stat='REB',is_star=False,team='Away')
    assert 'A contender clash needs props from both teams and no moneyline' not in validate_parlay(A,[star,role],contender_clash=True)
    assert 'A contender clash needs props from both teams and no moneyline' in validate_parlay(A,[star,{**role,'team':'Home'}],contender_clash=True)
    ml=leg('m',kind='moneyline',team='Home',player=None)
    assert 'A contender clash needs props from both teams and no moneyline' in validate_parlay(A,[star,role,ml],contender_clash=True)


def test_leg_board_value_order_and_agent_page_escape(cfg,db):
    from parlaybot.dashboard import render_leg_board,render_agents
    (cfg.base_dir/'agents').mkdir()
    (cfg.base_dir/'agents'/'PLAYBOOK.md').write_text('<script>bad</script>')
    page=render_agents(cfg.base_dir)
    assert '&lt;script&gt;bad&lt;/script&gt;' in page and '<script>bad</script>' not in page and 'SHA-256' in page
    rows=[]
    for slug,price,cushion in [('high',.90,.6),('value_low',.8,.2),('value_high',.75,.4)]:
        report={'color':'GREEN','color_reason':'passed','candidate':{'game':'g','player':slug,'price':price},'measurements':{'cushion':cushion}}
        rows.append({'event_slug':'g','market_slug':slug,'side':'SIDE_BUY','report':report})
    db.save_board_rows('2026-11-19',rows)
    page=render_leg_board(db.conn,'2026-11-19')
    assert page.index('value_high') < page.index('value_low') < page.index('>high<')


def test_moneyline_cap_isolated_between_simulation_variants(db):
    run=db.new_run('2026-11-19','paper')
    ml={'market_slug':'ml1','side':'SIDE_BUY','stat':None,'team':'Team A'}
    fields={'status':'PENDING','status_reason':None,'strategy':'A','mode':'paper','variant':'single'}
    one=db.insert_parlay(run,fields,[ml],daily_caps=('2000-01-01',8,5))
    two=db.insert_parlay(run,{**fields,'variant':'council'},[ml],daily_caps=('2000-01-01',8,5))
    assert db.get(one)['status']=='PENDING' and db.get(two)['status']=='PENDING'
    three=db.insert_parlay(run,fields,[ml],daily_caps=('2000-01-01',8,5))
    assert db.get(three)['status']=='PRICER_REJECTED'


@pytest.mark.parametrize("late",[False,True])
@pytest.mark.parametrize("joint,expected",[(.85,"PENDING"),(.68,"WATCHLIST")])
def test_phase1_keeps_council_as_paper_variant(cfg,db,monkeypatch,joint,expected,late):
    from parlaybot.phase1_slate import run_phase1
    from parlaybot.research import GameResearch,PlayerReport
    from parlaybot.council import stable_id
    from .test_slate import _pm,add_balanced_spreads
    pm=_pm(); add_balanced_spreads(pm)
    for detail in pm.details.values():
        for market in detail['markets']:
            if 'player' in market.get('sportsMarketType',''):
                market['bestAskQuote']={'value':'0.75'}
    (cfg.base_dir/'agents').mkdir()
    (cfg.base_dir/'agents'/'PLAYBOOK.md').write_text('test playbook')
    def research(label,texts,players=None,n_games=15):
        reports=[PlayerReport(p,1,15,{},[],[],position='G',team='Home',game_logs=logs()) for p in players]
        return GameResearch(ok=True,teams=['Home','Away'],players=reports,injuries_ok=True)
    def council(cfg,db,run_id,strategy,idx,evidence,research,rules,llm):
        mapping={stable_id(c):(g,c) for g,c in idx.values()}
        ids=list(mapping)
        if strategy.code!='C' or len(ids)<2:
            return json.dumps({'parlays':[]}),mapping,{}
        ids=ids[:2]
        proposal={'legs':[{'id':i,'p':.9,'why':'recent form supports'} for i in ids],
                  'p_joint':joint,'rationale':'recent form','risks':'weakest player injury',
                  'weakest_leg':{'id':ids[0],'why':'minutes'},'council_id':'P1'}
        return json.dumps({'parlays':[proposal]}),mapping,{}
    monkeypatch.setattr('parlaybot.council.run_council',council)
    if late:
        monkeypatch.setattr('parlaybot.phase1_slate._decision_now',lambda started,injected:TIP-timedelta(minutes=5))
    result=run_phase1(cfg,db,pm,None,now=NOW,llm=lambda *args:json.dumps({'parlays':[]}),research=research)
    assert result['strategies']['C-council']['mode']=='paper'
    if late:
        assert not result['strategies']['C-council']['picks']
        assert any('tip-off is less than 10 minutes' in x for x in result['strategies']['C-council']['rejected'])
        assert not pm.calls
        return
    picks=result['strategies']['C-council']['picks' if expected=='PENDING' else 'watchlist']
    assert picks, result['strategies']['C-council']
    row=db.get(picks[0]['id'])
    assert row['mode']=='paper' and row['variant']=='council' and row['council_id']=='P1' and row['status']==expected
    verdict=db.conn.execute('select passed,reason from run_verdicts where run_id=?',(row['run_id'],)).fetchone()
    assert bool(verdict['passed']) == (expected=='PENDING')
    if expected=='WATCHLIST': assert 'WATCHLIST:' in verdict['reason']
    assert not pm.calls


def test_a_requires_structured_contender_classification():
    g=Game('game',TIP,spread_margin=3)
    c=cand();c.slug='leg'; idx={'p':(g,c)}
    proposal={'parlays':[{'legs':[{'id':'p','p':.8,'why':'recent form'}],'weakest_leg':{'id':'p','why':'minutes'}}]}
    assert any('contender_clash' in e for e in structured_reason_errors(json.dumps(proposal),idx,require_clash=True))
    proposal['parlays'][0]['contender_clash']=False
    assert not structured_reason_errors(json.dumps(proposal),idx,require_clash=True)


def test_council_card_identifies_paper_variant(cfg,db):
    from .test_core import _insert
    from parlaybot.telegram import card
    pid=_insert(db,cfg,mode='paper')
    db.update(pid,strategy='A',variant='council')
    text=card(db.get(pid),db.legs(pid),mode='paper')
    assert 'Strategy A-council' in text and 'PAPER - approving does not place a bet' in text


def test_model_blowout_does_not_restrict_underdog_star():
    away=leg('away',stat='PTS',team='Away',is_star=True,filter={'passed':True,'measurements':{'cushion':.2,'spread_favorite':'Home'}})
    role=leg('role',stat='REB',team='Home',is_star=False)
    assert 'A blowout cushion' not in validate_parlay(A,[away,role],expected_blowout=True)
    home={**away,'team':'Home'}
    assert 'A blowout cushion' in validate_parlay(A,[home,role],expected_blowout=True)


def test_picker_missing_leg_probability_is_retried_with_exact_error():
    g=Game('game',TIP,spread_margin=3); c=cand();c.slug='p'
    value={'parlays':[{'legs':[{'id':'p','why':'recent role'}],'weakest_leg':{'id':'p','why':'minutes'},'contender_clash':False}]}
    errors=structured_reason_errors(json.dumps(value),{'p':(g,c)},require_clash=True)
    assert errors == ['parlay 0 leg 0: p must be a probability in (0,1)']
