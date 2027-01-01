from datetime import datetime,timezone
from parlaybot.dashboard_today import gather_parlays,render_parlays,render_today
from parlaybot.dashboard import CSS
from .test_core import _insert


def test_parlays_today_first_status_strategy_variant_and_results(db,cfg):
    old=_insert(db,cfg,status='SETTLED');new=_insert(db,cfg,status='PENDING')
    db.update(old,strategy='C',variant='council',outcome='LOST',created_at='2026-11-20T17:00:00+00:00')
    db.update(new,strategy='A',variant='single',created_at='2026-11-21T17:00:00+00:00')
    db.conn.execute("UPDATE legs SET title='PROP Tyler Herro 20+ PRA (line 20): Yes',settlement=0,actual_stat=17,stat_margin=-3 WHERE parlay_id=? AND idx=0",(old,))
    now=datetime(2026,11,21,20,tzinfo=timezone.utc)
    picks=gather_parlays(db.conn,now=now)
    assert [p['id'] for p in picks]==[new,old]
    assert [p['id'] for p in gather_parlays(db.conn,'C','council','lost',now)]==[old]
    page=render_parlays(picks)
    assert page.index('<h2>Today</h2>')<page.index('<h2>Friday, November 20')     # with the year once it is past
    assert 'Picked <time datetime="2026-11-20T17:00:00+00:00">Fri, Nov 20, 12:00 PM ET</time>' in page
    assert 'Lost on:' in page and 'LOST · 17, missed by 3' in page and 'Moneyline' in page
    assert 'name=strategy' in page and 'name=variant' in page and 'name=status' in page
    assert 'No parlays match' in render_parlays([])


def test_home_links_to_parlays_and_escapes_council():
    p={'id':1,'status':'SETTLED','outcome':'LOST','strategy':'A','variant':'council','mode':'paper','council':{'Judge':'<script>bad</script>'},'legs':[]}
    page=render_today({'today_parlays':[p],'rules':[],'board':[]},CSS,{})
    assert 'href="/parlays"' in page and 'See all parlays' in page
    assert '&lt;script&gt;bad&lt;/script&gt;' in page and '<script>bad</script>' not in page
