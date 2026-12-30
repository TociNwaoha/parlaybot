import json
from datetime import datetime,timezone
from parlaybot.dashboard_schedule import ScheduleCache,dates,scoreboard
from parlaybot.dashboard_today import render_today
from parlaybot.dashboard_legs import enrich_legs,leg_result,final_score
from parlaybot.dashboard import CSS,render_leg_board


def test_schedule_uses_honest_research_client_and_stale_cache(monkeypatch,tmp_path):
    captured={}
    class HTTP:headers={}
    class Client:
        def __init__(self,**kwargs):self.http=HTTP()
        def _get(self,url):captured.update(url=url,headers=dict(self.http.headers));return {'events':[]}
    monkeypatch.setattr('parlaybot.dashboard_schedule.EspnResearch',Client)
    assert scoreboard('2026-11-21')==[]
    assert '20261121' in captured['url'] and captured['headers']['User-Agent'].startswith('parlaybot/')
    assert 'Mozilla' not in captured['headers']['User-Agent'] and 'Origin' not in captured['headers']
    clock=[1];day='2026-11-21';calls=[{'games':[{'id':'game'}],'error':None},{'games':[],'error':'ESPN unavailable'}]
    cache_path=tmp_path/'schedule.json'
    cache=ScheduleCache(fetch=lambda days,gateway:{day:calls.pop(0)},clock=lambda:clock[0],wall=lambda:clock[0],cache_path=cache_path)
    key=((day,),'gateway');cache._refresh(key,[day],'gateway');clock[0]=901;cache._refresh(key,[day],'gateway')
    assert cache.value[day]['games']==[{'id':'game'}] and cache.value[day]['stale_seconds']==900
    restored=ScheduleCache(cache_path=cache_path,clock=lambda:clock[0],wall=lambda:clock[0])
    assert restored.last_good[day][1]['games']==[{'id':'game'}]


def test_day_tabs_are_server_links_and_selected_games_are_visible():
    days=dates();day=days[1];game={'id':'1','tip':day+'T22:00:00Z','home':{'name':'Home','short':'Home','abbreviation':'HOM','color':'#112233'},'away':{'name':'Away','short':'Away','abbreviation':'AWY','color':'#445566'},'slug':'nba-awy-hom-'+day,'prices':{},'spread':None}
    schedule={x:{'games':[],'error':None} for x in days};schedule[day]['games']=[game]
    page=render_today({'schedule':schedule,'selected_date':day,'board':[],'today_parlays':[],'rules':[]},CSS,{})
    assert page.count('href="/?date=')==7 and 'href="/?date='+day+'" aria-current="page"' in page
    pos=page.index('data-game="nba-awy-hom-'+day+'"');assert 'hidden' not in page[pos:pos+100]


def test_legacy_prop_type_team_and_leg_results(db,cfg):
    from .test_core import _insert
    pid=_insert(db,cfg,status='SETTLED');p=dict(db.get(pid));leg=dict(db.legs(pid)[0])
    leg.update(title='PROP Tyler Herro 20+ PRA (line 20): Yes',market_slug='astatc-nba-mia-ny-2026-11-20-pra-tylher-gte20',player=None,stat=None,team=None,line=None,settlement=0,actual_stat=17,stat_margin=-3)
    db.save_run_inputs(p['run_id'],[],{'players':[{'name':'Tyler Herro','team':'Miami Heat'}]},'',[])
    value=enrich_legs(db.conn,p,[leg])[0]
    assert (value['kind'],value['player'],value['stat'],value['line'],value['team'])==('prop','Tyler Herro','PRA',20,'Miami Heat')
    assert leg_result(value)==('LOST','17, missed by 3')
    value['team']=None
    db.conn.execute("UPDATE run_inputs SET research='{}' WHERE run_id=?",(p['run_id'],))
    assert enrich_legs(db.conn,p,[leg])[0]['team'] is None
    score={'2026-11-20':{'games':[{'away':{'abbreviation':'MIA','score':'101'},'home':{'abbreviation':'NY','score':'105'},'state':'post'}]}}
    assert final_score(value,score)=='MIA 101 – NY 105'


def test_leg_board_renders_colored_tier_badge(db):
    from types import SimpleNamespace
    row={'event_slug':'game','market_slug':'m','side':'SIDE_BUY','report':{'color':'PURPLE','candidate':{'player':'Example'},'measurements':{}}}
    db.save_board_rows('2026-11-21',[row])
    page=render_leg_board(db.conn,'2026-11-21')
    assert 'badge prem' in page and 'background:var(--premium)' in page
