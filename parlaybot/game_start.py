"""Determine whether any game in a pick has started, with a short ESPN cache."""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')
SCOREBOARD = 'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={}&limit=100'
ALIASES = {'GS':'GSW','NY':'NYK','NO':'NOP','SA':'SAS','UTAH':'UTA','WSH':'WAS','PHO':'PHX'}


def _time(value):
    try:
        dt=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except (TypeError,ValueError):
        return None


def _code(value):
    value=str(value or '').strip().upper()
    return ALIASES.get(value,value)


def _started(event):
    competitions=event.get('competitions') or []
    status=(competitions[0].get('status') if competitions else None) or event.get('status') or {}
    kind=status.get('type') or {}
    state=str(kind.get('state') or '').lower()
    name=str(kind.get('name') or '').upper()
    if state=='in':
        return True
    if state=='post' and ('FINAL' in name or 'final' in str(kind.get('description') or '').lower()):
        return True
    if state in ('pre','post'):
        return False
    return None


def _teams(event):
    games=event.get('competitions') or []
    competitors=games[0].get('competitors',[]) if games else []
    return {_code((x.get('team') or {}).get('abbreviation')) for x in competitors if (x.get('team') or {}).get('abbreviation')}


def _matches_label(event,label):
    competitions=event.get('competitions') or []
    teams=competitions[0].get('competitors',[]) if competitions else []
    if len(teams)!=2 or not label:
        return False
    text=str(label).casefold()
    for row in teams:
        team=row.get('team') or {}
        names=[team.get('displayName'),team.get('shortDisplayName'),team.get('name'),team.get('abbreviation')]
        if not any(name and re.search(r'(?<![a-z0-9])'+re.escape(str(name).casefold())+r'(?![a-z0-9])',text) for name in names):
            return False
    return True


def _identity(leg,parlay):
    slug=str(leg.get('event_slug') or '')
    match=re.search(r'(?:^|-)nba-([a-z0-9]+)-([a-z0-9]+)-(\d{4}-\d{2}-\d{2})(?:-|$)',slug,re.I)
    snapshot={}
    try:
        snapshot=json.loads(leg.get('filter_snapshot') or '{}')
    except (TypeError,ValueError):
        pass
    if not isinstance(snapshot,dict):
        snapshot={}
    tip=_time((snapshot.get('candidate') or {}).get('tip_time')) or _time(parlay.get('tip_time'))
    if match:
        return ({_code(match.group(1)),_code(match.group(2))},match.group(3),tip)
    day=tip.astimezone(ET).date().isoformat() if tip else None
    return (None,day,tip)


class GameStartChecker:
    def __init__(self,fetch=None,clock=time.monotonic,ttl=120):
        self.fetch=fetch or self._fetch
        self.clock=clock
        self.ttl=min(120,max(0,ttl))
        self.cache={}
        self.lock=threading.Lock()

    @staticmethod
    def _fetch(day):
        request=urllib.request.Request(SCOREBOARD.format(day.replace('-','')),headers={'User-Agent':'parlaybot-dashboard/1.0','Accept':'application/json'})
        with urllib.request.urlopen(request,timeout=5) as response:
            value=json.load(response)
        if not isinstance(value,dict) or not isinstance(value.get('events'),list):
            raise ValueError('ESPN scoreboard has no events')
        return value['events']

    def events(self,day,force=False):
        with self.lock:
            item=self.cache.get(day)
            if not force and item and self.clock()-item[0]<self.ttl:
                return item[1]
            try:
                result=self.fetch(day)
            except Exception:
                result=None
            self.cache[day]=(self.clock(),result)
            return result

    def started(self,parlay,legs,*,now=None,force=False):
        """True = first game started; False = all known not started; None = cannot decide."""
        p=dict(parlay);now=now or datetime.now(timezone.utc)
        games=[];seen=set()
        for leg in legs:
            codes,day,tip=_identity(dict(leg),p)
            key=(tuple(sorted(codes or ())),day,tip)
            if key not in seen:
                seen.add(key);games.append((codes,day,tip))
        if not games:
            tip=_time(p.get('tip_time'));games=[(None,tip.astimezone(ET).date().isoformat() if tip else None,tip)]
        unknown=False;loaded={}
        for codes,day,tip in games:
            if day and day not in loaded:
                loaded[day]=self.events(day,force=force)
            events=loaded.get(day)
            status=None
            if events is not None:
                if codes and len(codes)==2:
                    matches=[event for event in events if _teams(event)==codes]
                else:
                    matches=[event for event in events if _matches_label(event,p.get('game_label'))]
                states=[_started(event) for event in matches]
                if any(x is True for x in states):
                    return True
                if states and all(x is False for x in states):
                    status=False
                if status is None:
                    # An available scoreboard without a matching game is not proof
                    # that the game has or has not started.
                    unknown=True
                    continue
            if status is False:
                continue
            # If ESPN is unavailable, use this game's stored scheduled tip.
            if tip is None:
                unknown=True
            elif now>=tip+timedelta(minutes=15):
                return True
        return None if unknown else False
