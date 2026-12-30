import hashlib
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from parlaybot.dashboard import render_leg_board
from parlaybot.markets import main_spread
from parlaybot.strategy_phase1 import SPEC_VERSION, evaluate_leg, strategies, validate_parlay
from .test_strategy_phase1 import NOW, TIP, cand, logs, leg

A,C,B = strategies(True)


def test_caps_modes_and_version(monkeypatch):
    monkeypatch.setenv('STRATEGY_A_MAX_PICKS', '500')
    a,c,b = strategies(True)
    assert SPEC_VERSION == 14
    assert (a.max_picks,c.max_picks,b.max_picks) == (5,3,1)
    assert (a.max_leg_price,c.max_leg_price) == (.93,.93)
    assert (a.mode,c.mode,b.mode) == ('live','paper','paper')
    assert not evaluate_leg(cand(cost=.931), logs(), 'G', '', TIP, NOW, a)['checks']['price']
    assert evaluate_leg(cand(cost=.93), logs(), 'G', '', TIP, NOW, a)['checks']['price']


@pytest.mark.parametrize('n,hits,expected',[(9,9,False),(10,8,True),(11,8,False),(11,9,True),
                                              (14,10,False),(14,11,True),(15,10,False),(15,11,True)])
def test_early_season_rate(n,hits,expected):
    g=logs()[:n]
    for game in g[hits:]: game['PTS']=0
    r=evaluate_leg(cand(),g,'G','',TIP,NOW,A)
    assert r['checks']['hits_l15'] == expected
    assert r['measurements']['games_l15'] == n


def test_assist_role_and_threes():
    g=logs()
    for game in g: game['AST']=4; game['REB']=2
    assert evaluate_leg(cand(stat='AST',line=2),g,'PG','',TIP,NOW,A)['color'] in ('GREEN','PURPLE')
    assert evaluate_leg(cand(stat='AST',line=2),g,'F','',TIP,NOW,A)['color']=='RED'
    for game in g: game['AST']=7
    yellow=evaluate_leg(cand(stat='AST',line=4),g,'F','',TIP,NOW,A)
    assert yellow['color']=='YELLOW' and 'non-guard assist' in yellow['color_reason']
    assert evaluate_leg(cand(stat='3PM',line=1),g,'G','',TIP,NOW,A)['color']=='RED'
    assert '3PM excluded' in validate_parlay(C,[leg('a',stat='3PM'),leg('b')],risks='weakest star')


def test_yellow_single_caution_and_required_reason():
    g=logs()
    for row in g[7:10]: row['PTS']=0
    yellow=evaluate_leg(cand(),g,'G','',TIP,NOW,A)
    assert yellow['color']=='YELLOW' and yellow['measurements']['hits_l10']==7
    assert evaluate_leg(cand(),g,'G','Questionable',TIP,NOW,A)['color']=='RED'
    player=leg('a', filter=yellow, why='good')
    assert 'yellow leg needs a written reason' in validate_parlay(C,[player,leg('b')],risks='weakest star')
    player['why']='Recent hit rate supports the risk'
    assert 'yellow leg needs a written reason' not in validate_parlay(C,[player,leg('b')],risks='weakest star')
    yellow=evaluate_leg(cand(line=22),logs(),'G','',TIP,NOW,A)
    assert yellow['color']=='YELLOW' and 'cushion' in yellow['color_reason']
    assert evaluate_leg(cand(),logs(),'G','Questionable',TIP,NOW,A)['color']=='YELLOW'
    assert evaluate_leg(cand(),logs(),'G','Out',TIP,NOW,A)['color']=='RED'


def test_favorite_blowout_and_missing_spread():
    kwargs={'team':'Team A','spread_favorite':'Team A','spread_margin':9,'spread_required':True}
    passing=evaluate_leg(cand(line=18.75),logs(),'G','',TIP,NOW,A,**kwargs)
    assert passing['checks']['blowout_line'] and passing['color']=='YELLOW'
    failing=evaluate_leg(cand(line=19),logs(),'G','',TIP,NOW,A,**kwargs)
    assert failing['color']=='RED' and not failing['checks']['blowout_line']
    assert evaluate_leg(cand(line=19),logs(),'G','',TIP,NOW,A,**{**kwargs,'spread_margin':7.5})['color'] in ('GREEN','PURPLE')
    assert evaluate_leg(cand(line=19),logs(),'G','',TIP,NOW,A,**{**kwargs,'team':'Team B'})['color'] in ('GREEN','PURPLE')
    assert evaluate_leg(cand(),logs(),'G','',TIP,NOW,A,**{**kwargs,'spread_margin':None})['color']=='RED'


def test_main_spread_uses_balanced_quote_not_alternate():
    def spread(line,a,b):
        return {'sportsMarketType':'basketball_team_full_game_spread','marketSides':[
            {'description':str(-line),'team':{'name':'Favorite'},'quote':{'value':str(a)}},
            {'description':str(line),'team':{'name':'Underdog'},'quote':{'value':str(b)}}]}
    assert main_spread([spread(20,.08,.94),spread(7.5,.51,.50)])==('Favorite',7.5)
    assert main_spread([spread(20,.08,.94)])==(None,None)


def test_daily_caps_atomic_insertion(db):
    run=db.new_run('2026-11-19','live')
    for strategy, n, cap in [('A',5,5),('C',3,3)]:
        for _ in range(n):
            pid=db.insert_parlay(run,{'status':'PENDING','status_reason':None,'strategy':strategy,'mode':'paper'},[],daily_caps=('2000-01-01',8,cap))
            assert db.get(pid)['status']=='PENDING'
    pid=db.insert_parlay(run,{'status':'PENDING','status_reason':None,'strategy':'B','mode':'paper'},[],daily_caps=('2000-01-01',8,1))
    assert db.get(pid)['status']=='PRICER_REJECTED' and 'cap' in db.get(pid)['status_reason']


def test_leg_board_escapes_and_hides_red(db):
    run=db.new_run('2026-11-19','live'); db.conn.execute("update runs set strategy='A' where id=?",(run,))
    c=SimpleNamespace(event_slug='e',slug='m',side='SIDE_BUY')
    rows=[]
    for i,color in enumerate(('GREEN','YELLOW','RED')):
        rows.append({'event_slug':'e','market_slug':f'm{i}','side':'SIDE_BUY','report':{'passed':color!='RED','color':color,'color_reason':'<bad>',
            'candidate':{'game':'<game>','player':f'player{i}'},'measurements':{}}})
    db.save_board_rows('2026-11-19',rows)
    page=render_leg_board(db.conn,'2026-11-19')
    assert page.index('GREEN')<page.index('YELLOW') and 'player2' not in page
    assert '&lt;game&gt;' in page and '<game>' not in page and '&lt;bad&gt;' in page


def test_non_guard_assist_requires_primary_handler_reason():
    report={'passed':True,'color':'YELLOW','color_reason':'non-guard assist: explain primary ball-handler role',
            'measurements':{'caution':False}}
    player=leg('a',stat='AST',filter=report,why='Recent stats look good')
    assert 'yellow leg needs a written reason' in validate_parlay(C,[player,leg('b')],risks='weakest star')
    player['why']='Primary playmaker runs the offense'
    assert 'yellow leg needs a written reason' not in validate_parlay(C,[player,leg('b')],risks='weakest star')


def test_strategy_cap_before_total_cap(db):
    run=db.new_run('2026-11-19','paper')
    for _ in range(3):
        pid=db.insert_parlay(run,{'status':'PENDING','status_reason':None,'strategy':'C','mode':'paper'},[],daily_caps=('2000-01-01',8,3))
        assert db.get(pid)['status']=='PENDING'
    pid=db.insert_parlay(run,{'status':'PENDING','status_reason':None,'strategy':'C','mode':'paper'},[],daily_caps=('2000-01-01',8,3))
    assert db.get(pid)['status']=='PRICER_REJECTED'


def test_expected_blowout_guard_applies_to_props_only_strategy():
    prop=leg('a',stat='PTS',filter={'passed':True,'measurements':{'cushion':.2}})
    assert 'blowout cushion' in validate_parlay(C,[prop,leg('b')],risks='weakest star',expected_blowout=True)
    prop['filter']['measurements']['cushion']=.25
    assert 'blowout cushion' not in validate_parlay(C,[prop,leg('b')],risks='weakest star',expected_blowout=True)
