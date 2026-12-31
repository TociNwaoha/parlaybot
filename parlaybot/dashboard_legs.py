"""Recover stored leg details and present only evidence-backed outcomes."""
import json
import re
import sqlite3


def _json(value,default):
    try:return json.loads(value) if value else default
    except (TypeError,ValueError):return default


def _teams_in_research(value):
    """{player name: set of team names} found anywhere in one run's saved research."""
    teams={};stack=[value]
    while stack:
        item=stack.pop()
        if isinstance(item,dict):
            name=item.get('name') or item.get('player') or item.get('displayName')
            team=item.get('team') or item.get('team_name')
            if isinstance(name,str) and isinstance(team,str) and team.strip():teams.setdefault(name.casefold(),set()).add(team.strip())
            stack.extend(x for x in item.values() if isinstance(x,(dict,list)))
        elif isinstance(item,list):stack.extend(x for x in item if isinstance(x,(dict,list)))
    return teams


class LegSources:
    """What was saved about legs, read once per page. A run's catalog and research are large and
    shared by all its parlays, so parsing them again for every leg made history pages slow."""
    def __init__(self,conn):
        self.conn=conn;self._catalogs={};self._teams={};self._graded=None

    def catalog(self,run_id):
        if run_id not in self._catalogs:
            row=self.conn.execute('SELECT catalog FROM run_inputs WHERE run_id=?',(run_id,)).fetchone()
            items=_json(row['catalog'],[]) if row else [];by_slug={}
            for item in items if isinstance(items,list) else []:
                if isinstance(item,dict) and isinstance(item.get('market_slug'),str):by_slug.setdefault(item['market_slug'],[]).append(item)
            self._catalogs[run_id]=by_slug
        return self._catalogs[run_id]

    def team(self,run_id,player):
        """The player's team, or None unless the research names exactly one."""
        if not player:return None
        if run_id not in self._teams:
            row=self.conn.execute('SELECT research FROM run_inputs WHERE run_id=?',(run_id,)).fetchone()
            self._teams[run_id]=_teams_in_research(_json(row['research'],{})) if row else {}
        found=self._teams[run_id].get(player.casefold(),())
        return next(iter(found)) if len(found)==1 else None

    def graded(self,slug,side):
        """The newest graded record of one market side."""
        if self._graded is None:
            try:   # MAX(id) makes SQLite take the other columns from that same newest row
                rows=self.conn.execute('SELECT market_slug,side,player,team,stat,line,actual,margin,MAX(id) FROM evaluated_legs GROUP BY market_slug,side')
                self._graded={(r['market_slug'],r['side']):r for r in rows}
            except sqlite3.Error:self._graded={}
        return self._graded.get((slug,side))


def enrich_legs(conn,parlay,legs,sources=None):
    sources=sources or LegSources(conn);run_id=parlay.get('run_id')
    output=[]
    for original in legs:
        leg=dict(original);title=str(leg.get('title') or '');slug=str(leg.get('market_slug') or '')
        item=next((x for x in sources.catalog(run_id).get(slug,[]) if (not x.get('side') or x.get('side')==leg.get('side'))),{})
        snap=_json(leg.get('filter_snapshot'),{})
        if not isinstance(snap,dict):snap={}
        candidate=snap.get('candidate') or (item.get('filter') or {}).get('candidate') or {}
        if not isinstance(candidate,dict):candidate={}
        for key in ('player','stat','line','event_slug','team'):
            if leg.get(key) is None:
                leg[key]=item.get(key) if item.get(key) is not None else candidate.get(key)
        is_prop=bool(leg.get('stat') or item.get('kind')=='prop' or title.startswith('PROP ') or slug.startswith('astat'))
        leg['kind']='prop' if is_prop else 'moneyline'
        if is_prop:
            if not leg.get('stat'):
                match=re.search(r'\b(PRA|PTS|REB|AST|3PM)\b',title,re.I)
                if match:leg['stat']=match.group(1).upper()
                else:
                    match=re.search(r'-(pra|pts|reb|ast|3pm)-',slug,re.I)
                    if match:leg['stat']=match.group(1).upper()
            if leg.get('line') is None:
                match=re.search(r'\(line\s+([0-9]+(?:\.[0-9]+)?)\)',title,re.I) or re.search(r'\b([0-9]+(?:\.[0-9]+)?)\+',title)
                if match:leg['line']=float(match.group(1))
            if not leg.get('player') and title.startswith('PROP '):
                name=title[5:]
                name=re.split(r'\s+\d+(?:\.\d+)?\+|\s+(?:PRA|PTS|REB|AST|3PM)\b',name,maxsplit=1,flags=re.I)[0]
                leg['player']=name.strip() or None
            if not leg.get('team'):
                leg['team']=sources.team(run_id,leg.get('player'))
        if not leg.get('event_slug'):
            match=re.search(r'(nba-[a-z0-9]+-[a-z0-9]+-\d{4}-\d{2}-\d{2})',slug,re.I)
            if match:leg['event_slug']=match.group(1)
        row=sources.graded(slug,leg.get('side'))
        if row:
            for dst,src in [('player','player'),('team','team'),('stat','stat'),('line','line'),('actual_stat','actual'),('stat_margin','margin')]:
                if leg.get(dst) is None and row[src] is not None:leg[dst]=row[src]
        output.append(leg)
    return output


def leg_result(leg):
    settlement=leg.get('settlement');side=leg.get('side')
    if isinstance(settlement,(float,int)):
        value=settlement if side!='SIDE_SELL' else 1-settlement
        status='WON' if value>=.999 else 'LOST' if value<=.001 else 'VOID'
    else:status='PENDING'
    actual=leg.get('actual_stat');margin=leg.get('stat_margin')
    if isinstance(actual,(int,float)) and isinstance(margin,(int,float)):
        detail=f'{actual:g}'
        if margin<0:detail+=f', missed by {abs(margin):g}'
        elif margin>0:detail+=f', hit by {margin:g}'
        else:detail+=', on the line'
        return status,detail
    return status,None


def final_score(leg,scores):
    slug=str(leg.get('event_slug') or '')
    match=re.search(r'nba-([a-z0-9]+)-([a-z0-9]+)-(\d{4}-\d{2}-\d{2})',slug,re.I)
    if not match:return None
    aliases={'GS':'GSW','NY':'NYK','NO':'NOP','SA':'SAS','UTAH':'UTA','WSH':'WAS','PHO':'PHX'}
    def norm(x):
        x=str(x or '').upper();return aliases.get(x,x)
    teams={norm(match.group(1)),norm(match.group(2))}
    for game in (scores.get(match.group(3)) or {}).get('games',[]):
        if {norm(game['away'].get('abbreviation')),norm(game['home'].get('abbreviation'))}!=teams:continue
        if game.get('state')!='post':return None
        a,b=game['away'],game['home'];sa,sb=a.get('score'),b.get('score')
        if sa is None or sb is None:return None
        return f"{a.get('abbreviation')} {sa} – {b.get('abbreviation')} {sb}"
    return None
