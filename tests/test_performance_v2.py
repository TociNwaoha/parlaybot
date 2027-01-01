from datetime import datetime,timezone
import pytest
from parlaybot.performance import gather_performance,render_performance
from .test_performance import _bet


def test_performance_equity_tooltips_ranges_and_breakdowns(cfg,db):
    first=_bet(db,cfg,pnl=3,outcome='WON',date='2026-11-01T02:00:00+00:00')
    second=_bet(db,cfg,pnl=-2,outcome='LOST',date='2026-11-20T02:00:00+00:00')
    db.update(first,strategy='A',variant='single',game_label='<old>')
    db.update(second,strategy='C',variant='council',game_label='<new>')
    db.conn.execute("UPDATE legs SET settlement=0,stat='PTS',filter_snapshot=? WHERE parlay_id=? AND idx=0",('{"color":"PURPLE"}',second))
    d=gather_performance(db.conn,'live')
    assert d['pnl']==1 and d['roi']==pytest.approx(.05) and (d['wins'],d['losses'])==(1,1)
    assert [p['cumulative'] for p in d['equity']]==[3,1]
    assert any(x['label']=='PURPLE' and x['n']==1 and x['wins']==0 for x in d['breakdowns']['tier'])
    assert any(x['label']=='PTS' for x in d['breakdowns']['stat'])
    d['range']='7d';page=render_performance(d,now=datetime(2026,11,21,tzinfo=timezone.utc))
    assert 'Won and lost' in page and '1-1' in page and 'Strategy and picker' in page and 'Leg count' in page
    assert 'Leg tier' in page and 'Stat type' in page and '<title>' in page
    assert '&lt;new&gt;' in page and '&lt;old&gt;' not in page.split('<svg',1)[1].split('</svg>',1)[0]
    assert 'range=7d' in page and 'range=30d' in page and 'range=all' in page


def test_empty_performance_states(cfg,db):
    page=render_performance(gather_performance(db.conn,'live'))
    assert 'No settled live bets yet' in page and 'No settled bets yet' in page and 'No settled data yet' in page
