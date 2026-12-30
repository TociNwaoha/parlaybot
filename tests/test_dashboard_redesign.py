from datetime import datetime, timezone
from types import SimpleNamespace
import base64
import urllib.error
import urllib.parse
import urllib.request

import pytest

from parlaybot.dashboard_schedule import ScheduleCache, dates, spread_tag
from parlaybot.dashboard_today import gather_today, render_today
from parlaybot.dashboard import CSS
from .test_dashboard import server


def test_seven_et_dates_and_15_minute_schedule_cache(monkeypatch):
    now=datetime(2026,11,21,2,tzinfo=timezone.utc)  # still Nov 20 in New York
    days=dates(now)
    assert days==['2026-11-20','2026-11-21','2026-11-22','2026-11-23','2026-11-24','2026-11-25','2026-11-26']
    calls=[];clock=[100]
    cache=ScheduleCache(fetch=lambda ds,gateway: (calls.append((ds,gateway)) or {d:{'games':[],'error':None} for d in ds}),clock=lambda:clock[0])
    cache._refresh((tuple(days),'gateway'),days,'gateway')
    assert cache.get(now,'gateway')==cache.get(now,'gateway') and len(calls)==1
    class DummyThread:
        def __init__(self,*args,**kwargs): pass
        def start(self): calls.append('refresh requested')
    monkeypatch.setattr('parlaybot.dashboard_schedule.threading.Thread',DummyThread)
    clock[0]=1000
    cache.get(now,'gateway');cache.get(now,'gateway')
    assert calls.count('refresh requested')==1


@pytest.mark.parametrize('value,expected',[(None,None),(4,'Contender clash'),(4.5,None),(8.5,None),(9,'Blowout watch')])
def test_spread_tags(value,expected):
    assert spread_tag(value)==expected


def test_today_html_escaping_and_empty_states(cfg,db):
    data=gather_today(db.conn)
    data.update({'mode':'PAPER','report':'No database yet','rules':[],'schedule':{},'parlays':[]})
    page=render_today(data,CSS,{'mode':'PAPER','stake':2,'csrf':'abc'})
    assert 'No NBA games scheduled' in page or 'Schedule unavailable' in page
    assert 'No picks or watchlist' in page and 'No green, yellow, or premium legs' in page
    data['board']=[{'event_slug':'x" onmouseover="bad','report':{'color':'YELLOW','color_reason':'<script>bad</script>','candidate':{'player':'<img src=x onerror=bad>','stat':'PTS'},'measurements':{}}}]
    page=render_today(data,CSS,{'mode':'PAPER','stake':2,'csrf':'abc'})
    assert '&lt;img src=x onerror=bad&gt;' in page and '&lt;script&gt;bad&lt;/script&gt;' in page
    assert '<img src=x onerror=bad>' not in page and '<script>bad</script>' not in page
    assert 'x&quot; onmouseover=&quot;bad' in page


def test_run_now_requires_auth_and_csrf(server,monkeypatch):
    calls=[]
    monkeypatch.setattr('parlaybot.dashboard.subprocess.run',lambda cmd,**kw:calls.append(cmd))
    auth='Basic '+base64.b64encode(b'admin:correct-horse-battery').decode()
    def post(token,authorized=True):
        req=urllib.request.Request(server+'/run',data=urllib.parse.urlencode({'csrf':token}).encode(),method='POST')
        if authorized:req.add_header('Authorization',auth)
        try:return urllib.request.urlopen(req,timeout=5)
        except urllib.error.HTTPError as exc:return exc
    assert post('bad',False).code==401
    assert post('bad').code==403 and not calls
    req=urllib.request.Request(server+'/',headers={'Authorization':auth})
    page=urllib.request.urlopen(req,timeout=5).read().decode()
    import re
    token=re.search(r'name="csrf" value="([^"]+)"',page).group(1)
    response=post(token)
    assert response.code==200  # urllib follows the 303 redirect
    assert calls==[['systemctl','start','--no-block','parlaybot-slate.service']]


def test_public_game_join_uses_real_market_fields(monkeypatch):
    from parlaybot import dashboard_schedule as mod
    team1={'name':'Charlotte Hornets','short':'Hornets','abbreviation':'CHA','color':'#008ca8'}
    team2={'name':'Atlanta Hawks','short':'Hawks','abbreviation':'ATL','color':'#c8102e'}
    game={'id':'1','tip':'2026-11-21T00:00:00Z','away':team1,'home':team2,'slug':None,'prices':{},'spread':None}
    event={'title':'CHA Hornets vs. ATL Hawks','slug':'nba-cha-atl-2026-11-20','startTime':'2026-11-21T00:00:00Z'}
    assert mod._matches(game,event)
    markets=[{'title':'Charlotte Hornets vs Atlanta Hawks','sportsMarketType':'basketball_team_full_game_winner','sportsMarketTypeV2':'SPORTS_MARKET_TYPE_MONEYLINE','marketType':'moneyline','marketSides':[{'team':{'name':'Charlotte Hornets'},'quote':{'value':'0.3'}},{'team':{'name':'Atlanta Hawks'},'quote':{'value':'0.71'}}]},
        {'sportsMarketType':'basketball_team_full_game_spread','marketSides':[{'team':{'name':'Charlotte Hornets'},'description':'+3.5','quote':{'value':'0.50'}},{'team':{'name':'Atlanta Hawks'},'description':'-3.5','quote':{'value':'0.51'}}]}]
    class Client:
        def __init__(self,**kwargs):pass
        def event_by_slug(self,slug):return {'event':{'markets':markets}}
    monkeypatch.setattr(mod,'PolymarketUS',Client)
    result=mod.enrich(game,event,'unused')
    assert result['prices']['charlotte hornets']==.3 and result['prices']['atlanta hawks']==.71
    assert result['spread']==3.5 and result['tag']=='Contender clash'


def test_scoreboard_403_is_reported_without_retry_workaround(monkeypatch):
    from parlaybot import dashboard_schedule as mod
    def blocked(day):raise RuntimeError('ESPN HTTP 403 for scoreboard')
    monkeypatch.setattr(mod,'scoreboard',blocked)
    monkeypatch.setattr(mod,'fetch_nba_events',lambda *args,**kwargs:[])
    result=mod.fetch_week(['2026-11-20'],'unused')
    assert result['2026-11-20']['error']=='ESPN schedule unavailable (HTTP 403)'


def test_props_count_uses_newer_of_slate_and_propwatch(db):
    db.conn.execute('CREATE TABLE prop_availability (id INTEGER PRIMARY KEY,event_slug TEXT,prop_count INTEGER,observed_at TEXT)')
    db.conn.execute("INSERT INTO prop_availability(event_slug,prop_count,observed_at) VALUES('game',2,'2026-11-20T16:00:00+00:00')")
    run=db.new_run('2026-11-20','paper')
    db.conn.execute("UPDATE runs SET strategy='A',created_at='2026-11-20T17:00:00+00:00' WHERE id=?",(run,))
    db.save_run_inputs(run,[{'kind':'prop','event_slug':'game','market_slug':str(i)} for i in range(4)],{},'',[])
    assert gather_today(db.conn)['props_by_slug']['game']==4
    db.conn.execute("INSERT INTO prop_availability(event_slug,prop_count,observed_at) VALUES('game',7,'2026-11-20T18:00:00+00:00')")
    assert gather_today(db.conn)['props_by_slug']['game']==7
