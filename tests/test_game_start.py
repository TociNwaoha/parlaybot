from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from unittest.mock import Mock

from parlaybot.bot import expire_pending,handle
from parlaybot.dashboard_today import gather_today,render_today
from parlaybot.dashboard import CSS
from parlaybot.executor import Executor
from parlaybot.game_start import GameStartChecker
from parlaybot.telegram import Telegram
from .conftest import FakePM, FakeClock
from .test_core import _insert

NOW=datetime(2026,11,20,23,0,tzinfo=timezone.utc)
TIP=NOW+timedelta(minutes=5)


def event(state='pre', name='STATUS_SCHEDULED', a='CHA', b='ATL'):
    return {'competitions':[{'status':{'type':{'state':state,'name':name}},'competitors':[{'team':{'abbreviation':a,'displayName':'Charlotte Hornets','shortDisplayName':'Hornets'}},{'team':{'abbreviation':b,'displayName':'Atlanta Hawks','shortDisplayName':'Hawks'}}]}]}


def pick(db,cfg,tip=TIP,expires=None):
    pid=_insert(db,cfg,mode='paper',tip=tip,expires=expires or tip)
    db.conn.execute("UPDATE legs SET event_slug='nba-cha-atl-2026-11-20' WHERE parlay_id=?",(pid,))
    return pid


def test_pregame_remains_pending_even_after_scheduled_tip_and_old_ttl(db,cfg,monkeypatch):
    pid=pick(db,cfg,tip=NOW-timedelta(minutes=20),expires=NOW-timedelta(hours=1))
    checker=GameStartChecker(fetch=lambda day:[event('pre')])
    p=db.get(pid)
    assert checker.started(p,db.legs(pid),now=NOW) is False
    clock=FakeClock();pm=FakePM(asks={'gsw-win':.8,'curry-20':.62})
    ex=Executor(cfg,db,pm,sleep=clock.sleep,clock=clock,game_status=checker)
    result=ex.check_game_start(pid,now=NOW,force=True)
    assert result is None and db.get(pid)['status']=='PENDING'
    import parlaybot.executor as executor_module
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls,tz=None):return NOW
    monkeypatch.setattr(executor_module,'datetime',FrozenDateTime)
    assert ex.approve(pid,42).status=='FILLED'


def test_started_status_expires_pending_and_shows_grey_started(db,cfg):
    pid=pick(db,cfg);checker=GameStartChecker(fetch=lambda day:[event('in','STATUS_IN_PROGRESS')])
    tg=Mock();expire_pending(db,tg,checker)
    assert db.get(pid)['status']=='EXPIRED' and db.get(pid)['status_reason']=='game started'
    data=gather_today(db.conn,now=NOW);data.update({'rules':[],'report':'','schedule':{}})
    page=render_today(data,CSS,{})
    assert '<h2>Started</h2>' in page and 'parlay started' in page and 'EXPIRED' in page


def test_fallback_uses_scheduled_tip_plus_15_minutes(db,cfg):
    pid=pick(db,cfg,tip=TIP)
    def failed(day):raise OSError('ESPN unreachable')
    checker=GameStartChecker(fetch=failed)
    p=db.get(pid);legs=db.legs(pid)
    assert checker.started(p,legs,now=TIP+timedelta(minutes=14,seconds=59)) is False
    assert checker.started(p,legs,now=TIP+timedelta(minutes=15)) is True


def test_telegram_approval_refused_when_game_has_started(db,cfg):
    pid=pick(db,cfg);pm=FakePM();checker=GameStartChecker(fetch=lambda day:[event('in','STATUS_IN_PROGRESS')])
    ex=Executor(cfg,db,pm,game_status=checker);tg=Telegram('token','100',frozenset({42}));tg.answer=Mock();tg.edit=Mock()
    update={'callback_query':{'id':'c','data':f'a:{pid}','from':{'id':42},'message':{'message_id':5,'chat':{'id':100}}}}
    handle(update,cfg,db,tg,ex)
    tg.answer.assert_called_once_with('c','Game started, pick expired.')
    assert db.get(pid)['status']=='EXPIRED' and pm.calls==[]


def test_any_game_started_and_final_expire(db,cfg):
    pid=pick(db,cfg);db.conn.execute("UPDATE legs SET event_slug='nba-nyk-bos-2026-11-20' WHERE parlay_id=? AND idx=1",(pid,))
    checker=GameStartChecker(fetch=lambda day:[event('pre'),event('post','STATUS_FINAL',a='NYK',b='BOS')])
    assert checker.started(db.get(pid),db.legs(pid),now=NOW) is True


def test_cache_expires_by_two_minutes_and_approval_can_force_refresh(db,cfg):
    pid=pick(db,cfg);calls=[];t=[0]
    checker=GameStartChecker(fetch=lambda day:(calls.append(day) or [event('pre')]),clock=lambda:t[0],ttl=500)
    p=db.get(pid);legs=db.legs(pid)
    checker.started(p,legs,now=NOW);t[0]=119;checker.started(p,legs,now=NOW)
    assert len(calls)==1
    t[0]=120;checker.started(p,legs,now=NOW)
    checker.started(p,legs,now=NOW,force=True)
    assert len(calls)==3


def test_older_pending_pick_stays_visible_even_after_new_run(db,cfg):
    pid=pick(db,cfg);db.conn.execute("UPDATE runs SET strategy='A',variant='single' WHERE id=(SELECT run_id FROM parlays WHERE id=?)",(pid,))
    later=db.new_run('2026-11-20','paper');db.conn.execute("UPDATE runs SET strategy='A',variant='single' WHERE id=?",(later,))
    data=gather_today(db.conn,now=NOW)
    assert any(p['id']==pid for p in data['today_parlays'])


def test_approval_refreshes_a_cached_pregame_status(db,cfg):
    pid=pick(db,cfg);calls=[]
    def fetch(day):
        calls.append(day)
        return [event('pre')] if len(calls)==1 else [event('in','STATUS_IN_PROGRESS')]
    checker=GameStartChecker(fetch=fetch)
    assert checker.started(db.get(pid),db.legs(pid),now=NOW) is False
    pm=FakePM();ex=Executor(cfg,db,pm,game_status=checker)
    result=ex.check_game_start(pid,now=NOW,force=True)
    assert result.status=='EXPIRED' and result.message=='Game started, pick expired.'
    assert len(calls)==2 and pm.calls==[]


def test_reachable_scoreboard_without_matching_game_does_not_fabricate_expiry(db,cfg):
    pid=pick(db,cfg,tip=NOW-timedelta(hours=1))
    checker=GameStartChecker(fetch=lambda day:[])
    assert checker.started(db.get(pid),db.legs(pid),now=NOW) is None
    pm=FakePM();result=Executor(cfg,db,pm,game_status=checker).check_game_start(pid,now=NOW)
    assert result.status=='ERROR' and db.get(pid)['status']=='PENDING' and not pm.calls
