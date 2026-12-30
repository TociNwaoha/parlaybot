import math
import statistics
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

import pytest

from parlaybot.strategy_phase1 import evaluate_leg, top_two_stats, validate_parlay
from parlaybot.injuries import returning_players, teammate_returns
from parlaybot.llm_errors import call_with_retry
from parlaybot.picker import LLMCallError
from parlaybot.grounding import validate_grounding
from .test_strategy_phase1 import A, NOW, TIP, cand, leg, logs


def test_top_two_normalizes_and_blocks_only_rebound_or_assist():
    games=[{**g,'PTS':30,'REB':6,'AST':3} for g in logs()]
    assert top_two_stats(games)==['PTS','REB']
    assert not evaluate_leg(cand(stat='AST',line=1),games,'G','',TIP,NOW,A)['checks']['top_two_stat']
    assert evaluate_leg(cand(stat='REB',line=3),games,'C','',TIP,NOW,A)['checks']['top_two_stat']
    assert evaluate_leg(cand(stat='PTS',line=15),games,'G','',TIP,NOW,A)['checks']['top_two_stat']
    assert evaluate_leg(cand(stat='PRA',line=25),games,'G','',TIP,NOW,A)['checks']['top_two_stat']
    assert top_two_stats(games[:9]) is None


def test_purple_consistency_minutes_and_hit_thresholds():
    games=[{**g,'PTS':25,'REB':5,'AST':5} for g in logs()]
    r=evaluate_leg(cand(line=19),games,'G','',TIP,NOW,A,is_star=False)
    assert r['color']=='PURPLE' and r['measurements']['cv']==0
    varied=[{**g,'PTS':v} for g,v in zip(games,[20,30]*7+[30])]
    r=evaluate_leg(cand(line=16),varied,'G','',TIP,NOW,A)
    assert r['measurements']['cv']==pytest.approx(statistics.stdev([20,30]*7+[30])/statistics.mean([20,30]*7+[30]))
    assert evaluate_leg(cand(line=19),[{**g,'MIN':29} for g in games],'G','',TIP,NOW,A,is_star=False)['color']=='GREEN'
    weak=[{**g,'PTS':0} if i in (0,1) else g for i,g in enumerate(games)]
    assert evaluate_leg(cand(line=19),weak,'G','',TIP,NOW,A)['color']!='PURPLE'
    assert evaluate_leg(cand(line=19),games[:9],'G','',TIP,NOW,A)['color']=='RED'


def test_injury_snapshots_and_shared_role(db):
    out={'team':'Team A','player':'Returning Player','status':'Out'}
    for day,items in [('2026-11-16',[out]),('2026-11-17',[]),('2026-11-18',[out]),('2026-11-19',[])]:
        db.save_injury_snapshot(day,items)
    prev=db.previous_injury_snapshots('2026-11-20')
    assert len(prev)==3 and returning_players(prev,[])
    assert not returning_players(prev,[out])
    returning=returning_players(prev,[])
    player=SimpleNamespace(team='Team A',name='Starter')
    teammate=SimpleNamespace(team='Team A',name='Returning Player',game_logs=logs())
    assert teammate_returns(player,'PTS',[teammate],returning)==['Returning Player']
    r=evaluate_leg(cand(),logs(),'G','',TIP,NOW,A,returning_teammates=['Returning Player'])
    assert r['color']=='YELLOW' and 'teammate returning' in r['color_reason']


def test_a_star_optional_role_minutes_and_teammate_correlations():
    star=leg('star',is_star=True,player='star',price=.8)
    star2=leg('star2',is_star=True,player='other',price=.8,stat='PRA')
    assert not validate_parlay(A,[star,star2])
    starter=leg('starter',is_star=False,player='starter',stat='REB',price=.8)
    assert not validate_parlay(A,[star,starter])
    role={**starter,'filter':{'passed':True,'measurements':{'median_minutes_l5':25,'top_two':['REB','AST']}}}
    assert not validate_parlay(A,[star,role])
    other={**role,'market_slug':'other','player':'other','stat':'AST'}
    assert 'A at most one role player' in validate_parlay(A,[star,role,other])
    assert 'A teammate same rebound or assist stat' in validate_parlay(A,[star,starter,{**starter,'market_slug':'b','player':'b'}])
    nonstar={**starter,'stat':'PTS'}
    assert 'A teammate scoring pair requires two stars' in validate_parlay(A,[star,nonstar])
    assert 'combined price' in validate_parlay(A,[{**star,'market_price':.9},{**star2,'market_price':.9}])
    assert 'A star leg required' in validate_parlay(A,[starter,{**starter,'market_slug':'x','team':'other'}])


def test_grounding_checks_players_and_unlisted_names():
    roster=['LaMelo Ball','Brandon Miller']
    validate_grounding({'player':'LaMelo Ball','reason':'Ball handles the offense.'},roster,['Charlotte Hornets'])
    with pytest.raises(ValueError,match='roster grounding'):
        validate_grounding({'player':'Naz Reid'},roster,['Charlotte Hornets'])
    with pytest.raises(ValueError,match='roster grounding'):
        validate_grounding({'reason':'Naz Reid starts tonight.'},roster,['Charlotte Hornets'])


def test_failed_calls_store_redacted_details_and_retry_once(cfg,db):
    fake_secret='fake-private-value-for-test'
    cfg=SimpleNamespace(llm_api_key=fake_secret,picker_model="test")
    calls=[]; sleeps=[]
    def bad(*args):
        calls.append(1)
        raise LLMCallError('upstream '+fake_secret,error_type='HTTPError',status=429,body='token='+fake_secret+'x'*400)
    run=db.new_run('2026-11-20','paper')
    with pytest.raises(LLMCallError): call_with_retry(bad,cfg,'prompt',db,run,'stats_scout',sleeps.append)
    rows=db.conn.execute('select * from llm_errors where run_id=? order by id',(run,)).fetchall()
    assert len(calls)==2 and sleeps==[5] and len(rows)==2
    assert all(r['error_type']=='HTTPError' and r['http_status']==429 and len(r['response_body'])<=300 for r in rows)
    assert all(fake_secret not in r['message'] and fake_secret not in r['response_body'] for r in rows)


def test_settlement_tracks_actual_margin_and_blocked_outcomes(db):
    from parlaybot.stat_tracking import update_stat_margins
    from parlaybot.performance import gather_performance
    from .conftest import FakePM
    tip='2026-11-19T23:00:00+00:00'
    now=datetime(2026,11,20,10,tzinfo=timezone.utc)
    rows=[{'event_slug':'e','market_slug':'a','side':'SIDE_BUY','tip':tip,'player':'Player','athlete_id':5,'team':'Team','stat':'REB','line':4,'line_inclusive':True,'price':.8,'color':'RED','checks':{'top_two_stat':False}},
          {'event_slug':'e','market_slug':'b','side':'SIDE_BUY','tip':tip,'player':'Player','athlete_id':5,'team':'Team','stat':'PTS','line':19,'price':.75,'color':'PURPLE','checks':{'top_two_stat':True}}]
    db.save_evaluated_legs(None,rows)
    source=SimpleNamespace(gamelog=lambda _: [{'date':'2026-11-19T23:00:00.000+00:00','wl':'W','regular_season_verified':True,'available_stats':['MIN','PTS','REB','AST'],'MIN':30,'PTS':25,'REB':3,'AST':2}])
    pm=FakePM(); pm.settlements={'a':0,'b':1}
    assert update_stat_margins(db,pm,source=source,now=now)==2
    a,b=db.conn.execute('select * from evaluated_legs order by id').fetchall()
    assert (a['actual'],a['margin'],a['hit'],a['top2_blocked'])==(3,-1,0,1)
    assert (b['actual'],b['margin'],b['hit'])==(25,6,1)
    perf=gather_performance(db.conn,'paper')
    assert perf['top2_block_calibration']=={'n':1,'hits':0}
    assert perf['tier_calibration'][0]=={'tier':'PURPLE','n':1,'hit_rate':1,'market':.75}


def test_dnp_does_not_invent_zero_and_fractional_settlement(db):
    from parlaybot.stat_tracking import update_stat_margins
    from parlaybot.performance import gather_performance
    from .conftest import FakePM
    tip='2026-11-19T23:00:00+00:00'
    db.save_evaluated_legs(None,[{'event_slug':'e','market_slug':'dnp','side':'SIDE_BUY','tip':tip,'athlete_id':5,'stat':'PTS','line':20,'price':.8,'color':'GREEN','checks':{}}])
    pm=FakePM(); pm.settlements={'dnp':.68}
    update_stat_margins(db,pm,source=SimpleNamespace(gamelog=lambda _: []),now=datetime(2026,11,20,10,tzinfo=timezone.utc))
    row=db.conn.execute('select * from evaluated_legs').fetchone()
    assert row['actual'] is None and row['hit'] is None and row['settled_at'] is None
    assert not gather_performance(db.conn,'paper')['tier_calibration']


@pytest.mark.parametrize('stat', ['REB','AST'])
def test_a_blocks_same_stat_competing_teammates(stat):
    star=leg('star',is_star=True,player='star',price=.8)
    first=leg('one',is_star=True,player='one',stat=stat,price=.8)
    second=leg('two',is_star=True,player='two',stat=stat,price=.8)
    assert 'A teammate same rebound or assist stat' in validate_parlay(A,[star,first,second])
    assert 'A teammate same rebound or assist stat' not in validate_parlay(A,[star,first,{**second,'team':'opponent'}])


def test_a_leg_counts_price_floor_and_nonstar_threshold():
    star=leg('star',is_star=True,player='star',price=.8)
    starter=leg('starter',is_star=False,player='starter',stat='REB',price=.8)
    assert 'leg count' in validate_parlay(A,[star])
    assert 'leg count' in validate_parlay(A,[star]+[{**starter,'market_slug':str(i),'team':str(i)} for i in range(5)])
    assert 'combined price' not in validate_parlay(A,[{**star,'market_price':.667},{**starter,'market_price':.999}])
    unstable={**starter,'filter':{'passed':True,'measurements':{'median_minutes_l5':23,'top_two':['REB','AST']}}}
    assert 'A non-star lacks stable starter minutes' in validate_parlay(A,[star,unstable])
    wrong={**starter,'filter':{'passed':True,'measurements':{'median_minutes_l5':32,'top_two':['PTS','AST']}}}
    assert 'A non-star stat not in top two' in validate_parlay(A,[star,wrong])


def test_leg_board_purple_first_and_escapes_new_columns(db):
    from parlaybot.dashboard import render_leg_board
    rows=[]
    for index,color in enumerate(('YELLOW','GREEN','PURPLE','RED')):
        rows.append({'event_slug':'e','market_slug':str(index),'side':'SIDE_BUY','report':{'passed':color!='RED','color':color,'color_reason':'reason',
          'candidate':{'game':'Game','player':'<Player>'},'measurements':{'cv':.2,'top_two':['<PTS>','REB']}}})
    db.save_board_rows('2026-11-20',rows)
    page=render_leg_board(db.conn,'2026-11-20')
    assert page.index('PURPLE') < page.index('GREEN') < page.index('YELLOW')
    assert '&lt;Player&gt;' in page and '<Player>' not in page and '&lt;PTS&gt;' in page


def test_scoring_leaderboard_includes_unqualified_and_rejects_incomplete(monkeypatch):
    from parlaybot.research_espn import EspnResearch
    research=EspnResearch()
    requests=[]
    data={'pagination':{'count':2,'pages':1},'categories':[{'name':'offensive','names':['avgPoints']}],
          'athletes':[{'athlete':{'id':'1'},'categories':[{'name':'offensive','values':[22]}]},
                      {'athlete':{'id':'2'},'categories':[{'name':'offensive','values':[14]}]}]}
    monkeypatch.setattr(research,'_get',lambda url: (requests.append(url) or data))
    assert research.scoring_averages()=={'1':22,'2':14}
    assert 'isqualified=false' in requests[0]
    data['pagination']['count']=3
    other=EspnResearch()
    monkeypatch.setattr(other,'_get',lambda url: data)
    assert other.scoring_averages()=={}


def test_scout_consensus_can_trigger_moneyline_twin():
    from parlaybot.council import moneyline_is_weakest
    board={'m':(None,SimpleNamespace(kind='moneyline')),'p':(None,SimpleNamespace(kind='prop'))}
    scores={'one':{'m':{'p':.7},'p':{'p':.9}},'two':{'m':{'p':.8},'p':{'p':.9}}}
    proposal={'legs':['m','p'],'weakest_leg':{'leg_id':'p'}}
    assert moneyline_is_weakest(proposal,board,scores)
    scores['one']['m']['p']=.99; scores['two']['m']['p']=.99
    assert not moneyline_is_weakest(proposal,board,scores)
    proposal['weakest_leg']['leg_id']='m'
    assert moneyline_is_weakest(proposal,board,scores)


def test_run_displays_margin_from_another_variant(db):
    from parlaybot.dashboard import render_run
    first=db.new_run('2026-11-19','paper')
    second=db.new_run('2026-11-19','paper')
    item={'event_slug':'event','market_slug':'market','side':'SIDE_BUY','tip':'2026-11-19T23:00:00+00:00','player':'Test','stat':'PTS','line':10,'price':.8,'color':'PURPLE','checks':{}}
    db.save_evaluated_legs(first,[item])
    db.conn.execute("update evaluated_legs set actual=15,margin=5,settled_at='2026-11-20T00:00:00+00:00'")
    db.conn.execute("insert into strategy_leg_filters(run_id,strategy,event_slug,market_slug,side,passed,details) values(?,?,?,?,?,?,?)",(second,'C','event','market','SIDE_BUY',1,'{}'))
    db.save_run_inputs(second,[{'game':'Game','market_slug':'market','side':'SIDE_BUY','event_slug':'event','title':'Example'}],{},'',[])
    page=render_run(db.conn,second)
    assert 'actual 15' in page and 'margin 5' in page


def test_settlement_does_not_treat_missing_statistics_as_zero():
    from parlaybot.stat_tracking import verified_stat
    game={'PTS':20,'REB':0,'AST':3,'available_stats':['MIN','PTS','AST']}
    assert verified_stat(game,'REB') is None
    assert verified_stat(game,'PRA') is None
    assert verified_stat(game,'PTS')==20
