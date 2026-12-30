"""Seven-day public game rail; background refresh with a 15-minute memory cache."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import threading
import time
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .markets import classify, fetch_nba_events, main_spread
from .pm_client import PolymarketUS, amount
from .research_espn import EspnResearch

ET = ZoneInfo('America/New_York')
URL = 'https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={}&limit=100'


def dates(now=None):
    day=(now or datetime.now(timezone.utc)).astimezone(ET).date()
    return [(day+timedelta(days=i)).isoformat() for i in range(7)]


def spread_tag(spread):
    if spread is None:
        return None
    if spread <= 4:
        return 'Contender clash'
    if spread >= 9:
        return 'Blowout watch'
    return None


def scoreboard(day):
    client=EspnResearch(timeout=6,pause=0)
    # Use the same HTTP client, but identify the application honestly.
    client.http.headers.clear()
    client.http.headers.update({'User-Agent':'parlaybot/1.0 (NBA dashboard)','Accept':'application/json'})
    payload=client._get(URL.format(day.replace('-','')))
    games=[]
    for event in payload.get('events',[]):
        competitions=event.get('competitions') or []
        if not competitions:
            continue
        teams={}
        for row in competitions[0].get('competitors',[]):
            t=row.get('team') or {}; side=row.get('homeAway')
            if side not in ('home','away'):
                continue
            color=str(t.get('color') or '')
            teams[side]={'name':t.get('displayName') or '', 'short':t.get('shortDisplayName') or '',
                         'abbreviation':t.get('abbreviation') or '',
                         'color':'#'+color if re.fullmatch(r'[0-9A-Fa-f]{6}',color) else '#64748b', 'score':row.get('score')}
        if 'home' in teams and 'away' in teams:
            games.append({'id':str(event.get('id') or ''),'tip':event.get('date'),'home':teams['home'],'away':teams['away'],
                          'slug':None,'prices':{},'spread':None,'favorite':None,'tag':None,'state':((event.get('status') or {}).get('type') or {}).get('state')})
    return games


def _matches(game,event):
    text=(event.get('title') or '').casefold()
    for side in ('away','home'):
        team=game[side]; abbr=team['abbreviation'].casefold()
        short=team['short'].casefold()
        full=team['name'].casefold()
        if not ((abbr and re.search(r'\b'+re.escape(abbr)+r'\b',text)) or (short and short in text) or (full and full in text)):
            return False
    try:
        a=datetime.fromisoformat(str(game['tip']).replace('Z','+00:00'))
        b=datetime.fromisoformat(str(event['startTime']).replace('Z','+00:00'))
        return abs((a-b).total_seconds())<=6*3600
    except (ValueError,KeyError,TypeError):
        return False


def enrich(game,event, gateway):
    slug=event.get('slug')
    if not slug:
        return game
    try:
        client=PolymarketUS(gateway_base=gateway,timeout=4)
        result=client.event_by_slug(slug)
        detail=result.get('event',result)
        markets=detail.get('markets') or []
        favorite,spread=main_spread(markets)
        prices={}
        for market in markets:
            kind=classify(market)
            if not kind or kind[0]!='moneyline':
                continue
            for side in market.get('marketSides') or []:
                team=side.get('team') or {}
                name=team.get('name') or side.get('description') or ''
                price=amount(side.get('quote'))
                if name and isinstance(price,(int,float)) and 0<=price<=1:
                    prices[str(name).casefold()]=price
            if prices:
                break
        game.update(slug=slug,prices=prices,spread=spread,favorite=favorite,tag=spread_tag(spread))
    except Exception:
        # Keep the ESPN game and identify the matching event, without inventing quotes.
        game['slug']=slug
    return game


def fetch_week(days,gateway):
    output={}
    def fetch(day):
        try:
            return {'games':scoreboard(day),'error':None}
        except Exception as exc:
            match=re.search(r'HTTP (\d{3})',str(exc))
            return {'games':[],'error':f'ESPN schedule unavailable (HTTP {match.group(1)})' if match else 'ESPN schedule unavailable'}
    with ThreadPoolExecutor(max_workers=7) as pool:
        output=dict(zip(days,pool.map(fetch,days)))
    try:
        events=fetch_nba_events(PolymarketUS(gateway_base=gateway,timeout=4),max_pages=4)
    except Exception:
        events=[]
    matched=[]
    for day in days:
        for game in output[day]['games']:
            event=next((e for e in events if _matches(game,e)),None)
            if event:
                matched.append((game,event))
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda pair: enrich(pair[0],pair[1],gateway),matched))
    return output


class ScheduleCache:
    def __init__(self,fetch=fetch_week,clock=time.monotonic,ttl=900,cache_path=None,wall=time.time):
        self.fetch,self.clock,self.ttl,self.wall=fetch,clock,ttl,wall
        self.cache_path=Path(cache_path) if cache_path else None
        self.lock=threading.Lock();self.key=None;self.value=None;self.expires=0;self.loading=False;self.last_good={}
        if self.cache_path:
            try:
                raw=json.loads(self.cache_path.read_text())
                self.last_good={d:(float(v['at']),v['data']) for d,v in raw.items() if re.fullmatch(r'\d{4}-\d{2}-\d{2}',d) and isinstance(v,dict) and isinstance(v.get('data'),dict)}
            except (OSError,ValueError,TypeError,KeyError):
                self.last_good={}

    def _stale(self,day,error):
        saved=self.last_good.get(day)
        if not saved:return {'games':[],'error':error}
        stamp,item=saved
        return {**item,'error':error,'stale_seconds':max(0,int(self.wall()-stamp))}

    def get(self,now=None,gateway='https://gateway.polymarket.us'):
        days=dates(now);key=(tuple(days),gateway)
        with self.lock:
            current=self.clock()
            if self.key==key and self.value is not None and current<self.expires:
                return {d:(self._stale(d,item['error']) if item.get('stale_seconds') is not None else item) for d,item in self.value.items()}
            if not self.loading:
                self.loading=True
                threading.Thread(target=self._refresh,args=(key,days,gateway),daemon=True).start()
            return {day:self._stale(day,'Refreshing cached schedule') if day in self.last_good else {'games':[],'error':'Loading schedule…'} for day in days}

    def _refresh(self,key,days,gateway):
        try:
            result=self.fetch(days,gateway)
        except Exception:
            result={d:{'games':[],'error':'Schedule unavailable'} for d in days}
        with self.lock:
            now=self.wall()
            for day,item in result.items():
                if not item.get('error'):
                    self.last_good[day]=(now,item)
                else:
                    result[day]=self._stale(day,item['error'])
            if self.cache_path:
                try:
                    self.cache_path.parent.mkdir(parents=True,exist_ok=True)
                    tmp=self.cache_path.with_suffix('.tmp')
                    with open(tmp,'w') as stream:
                        json.dump({d:{'at':stamp,'data':item} for d,(stamp,item) in self.last_good.items()},stream)
                    os.replace(tmp,self.cache_path)
                except OSError:
                    pass
            self.key=key;self.value=result;self.expires=self.clock()+self.ttl;self.loading=False


class ScoreCache:
    """Fetch historical scoreboard results in the background; never invent scores."""
    def __init__(self,fetch=scoreboard,clock=time.monotonic,ttl=900):
        self.fetch,self.clock,self.ttl=fetch,clock,ttl
        self.lock=threading.Lock();self.values={};self.loading=set()

    def get(self,days):
        with self.lock:
            now=self.clock()
            for day in set(days):
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',str(day)):
                    continue
                item=self.values.get(day)
                if (item is None or now-item[0]>=self.ttl) and day not in self.loading:
                    self.loading.add(day)
                    threading.Thread(target=self._refresh,args=(day,),daemon=True).start()
            return {day:item[1] for day,item in self.values.items() if day in days}

    def _refresh(self,day):
        try:result={'games':self.fetch(day),'error':None}
        except Exception:result={'games':[],'error':'Final scores unavailable'}
        with self.lock:
            previous=self.values.get(day)
            if result['error'] and previous and not previous[1].get('error'):
                result=previous[1]
            self.values[day]=(self.clock(),result);self.loading.discard(day)
