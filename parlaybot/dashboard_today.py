"""Server-rendered Today page; all values remain untrusted and are escaped."""
from __future__ import annotations

import html
import json
import math
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .dashboard_explain import render_status
from .dashboard_home import games_on, render_market_game, render_top
from .dashboard_schedule import dates
from .dashboard_shell import CSS, PICKERS, RETIRED, SPORT, document
from .lines import _parse_time
from .links import event_url
from .prop_board import HOW_TO_READ,choose,render_rows
from .dashboard_legs import LegSources,enrich_legs,leg_result,final_score

ET=ZoneInfo('America/New_York')


def esc(value):
    return html.escape(str(value if value is not None else '—'),quote=True)


def unpack(value, default):
    try:
        return json.loads(value) if value else default
    except (TypeError,ValueError):
        return default


def percent(value, places=0):
    return f'{value:.{places}%}' if isinstance(value,(float,int)) and not isinstance(value,bool) and math.isfinite(value) else '—'


def _exists(conn,name):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone())


PAGE_SIZE=40


def hydrate_parlay(conn,row,sources=None):
    p=dict(row);raw_legs=[dict(x) for x in conn.execute('SELECT * FROM legs WHERE parlay_id=? ORDER BY idx',(p['id'],))];p['legs']=enrich_legs(conn,p,raw_legs,sources)
    p['council']={}
    if p.get('council_id') and _exists(conn,'agent_outputs'):
        parsed={}
        for agent in conn.execute("SELECT agent,raw FROM agent_outputs WHERE run_id=? AND attempt>0 AND (error IS NULL OR error='') ORDER BY id",(p['run_id'],)):
            parsed[agent['agent']]=unpack(agent['raw'],{})
        builder=next((x for x in parsed.get('parlay_builder',{}).get('parlays',[]) if x.get('parlay_id')==p['council_id']),{})
        ids=set(builder.get('legs') or [])
        p['council']={'Builder':builder.get('why'),
            **{label:'; '.join(str(x.get('reason') or '') for x in parsed.get(name,{}).get('legs',[]) if x.get('leg_id') in ids) for label,name in [('Stats','stats_scout'),('Lineup','lineup_scout'),('Matchup','matchup_scout'),('Offense','offense_scout')]},
            'Skeptic':next((x.get('how_it_loses') for x in parsed.get('skeptic',{}).get('reviews',[]) if x.get('parlay_id')==p['council_id']),None),
            'Judge':next((x.get('case') for x in parsed.get('judge',{}).get('picks',[]) if x.get('parlay_id')==p['council_id']),None)}
    return p


def gather_today(conn, now=None):
    now=now or datetime.now(timezone.utc)
    today=now.astimezone(ET).date()
    start=datetime(today.year,today.month,today.day,tzinfo=ET).astimezone(timezone.utc).isoformat()
    next_day=(datetime(today.year,today.month,today.day,tzinfo=ET)+timedelta(days=1)).astimezone(timezone.utc).isoformat()
    year=today.year if today.month>=10 else today.year-1
    season=datetime(year,10,1,tzinfo=ET).astimezone(timezone.utc).isoformat()
    data={'board':[],'board_date':None,'today_parlays':[],'props_by_slug':{},'picks_today':0,
          'live_pnl':0,'live_settled':0,'premium_hits':0,'premium_settled':0}
    if conn is None:
        return data
    data['llm_today'] = None
    if _exists(conn,'llm_usage'):
        usage=conn.execute("SELECT COUNT(*),SUM(prompt_tokens+completion_tokens),SUM(estimated_usd),SUM(CASE WHEN prompt_tokens IS NULL OR completion_tokens IS NULL OR estimated_usd IS NULL THEN 1 ELSE 0 END) FROM llm_usage WHERE created_at>=? AND created_at<?",(start,next_day)).fetchone()
        if usage[0]: data['llm_today']={'tokens':usage[1] or 0,'cost':usage[2] or 0,'incomplete':bool(usage[3])}
    rows=conn.execute("SELECT p.* FROM parlays p JOIN runs r ON r.id=p.run_id "
        "WHERE p.mode!='test' AND ("
        "p.status='PENDING' OR (p.status='EXPIRED' AND p.status_reason='game started') OR "
        "(r.strategy IS NOT NULL AND r.id IN (SELECT MAX(id) FROM runs WHERE strategy IS NOT NULL AND mode!='test' GROUP BY strategy,COALESCE(variant,'single'))) "
        "OR (r.strategy IS NULL AND p.run_id=(SELECT MAX(p2.run_id) FROM parlays p2 JOIN runs r2 ON r2.id=p2.run_id "
        "WHERE r2.strategy IS NULL AND COALESCE(p2.strategy,'')=COALESCE(p.strategy,'') AND COALESCE(p2.variant,'single')=COALESCE(p.variant,'single')))) ORDER BY p.id DESC").fetchall()
    sources=LegSources(conn);data['today_parlays']=[hydrate_parlay(conn,row,sources) for row in rows]
    data['picks_today']=conn.execute("SELECT COUNT(*) FROM parlays WHERE mode!='test' AND status NOT IN ('PRICER_REJECTED','WATCHLIST') AND created_at>=? AND created_at<?",(start,next_day)).fetchone()[0]
    pnl=conn.execute("SELECT COALESCE(SUM(pnl_usd),0),COUNT(*) FROM parlays WHERE mode='live' AND status='SETTLED' AND settled_at>=?",(season,)).fetchone()
    data['live_pnl'],data['live_settled']=pnl[0],pnl[1]
    if _exists(conn,'leg_board_snapshots'):
        latest=conn.execute('SELECT slate_date,batch_id FROM leg_board_snapshots ORDER BY id DESC LIMIT 1').fetchone()
        if latest:
            data['board_date']=latest['slate_date']
            for row in conn.execute('SELECT event_slug,market_slug,side,details FROM leg_board_snapshots WHERE slate_date=? AND batch_id=? ORDER BY id',(latest['slate_date'],latest['batch_id'])):
                report=unpack(row['details'],{})
                if report.get('color') in ('PURPLE','GREEN','YELLOW'):
                    data['board'].append({'event_slug':row['event_slug'],'market_slug':row['market_slug'],'report':report})
            rank={'PURPLE':0,'GREEN':1,'YELLOW':2}
            data['board'].sort(key=lambda x:(rank[x['report']['color']],not (.70<=((x['report'].get('candidate') or {}).get('price') or 0)<=.88),-((x['report'].get('measurements') or {}).get('cushion') or 0)))
    observed={}
    if _exists(conn,'prop_availability'):
        for row in conn.execute('SELECT event_slug,prop_count,observed_at FROM prop_availability WHERE id IN (SELECT MAX(id) FROM prop_availability GROUP BY event_slug)'):
            if row['prop_count'] is not None:
                observed[row['event_slug']]=(str(row['observed_at'] or ''),row['prop_count'])
    if _exists(conn,'run_inputs'):
        row=conn.execute("SELECT i.catalog,r.created_at FROM run_inputs i JOIN runs r ON r.id=i.run_id WHERE r.strategy='A' ORDER BY r.id DESC LIMIT 1").fetchone()
        if row:
            grouped={}
            for item in unpack(row['catalog'],[]):
                if item.get('kind')=='prop' and item.get('event_slug') and item.get('market_slug'):
                    grouped.setdefault(item['event_slug'],set()).add(item['market_slug'])
            for slug,markets in grouped.items():
                stamp=str(row['created_at'] or '')
                if slug not in observed or stamp>observed[slug][0]:
                    observed[slug]=(stamp,len(markets))
    data['props_by_slug']={slug:value for slug,(_,value) in observed.items()}
    if _exists(conn,'evaluated_legs'):
        result=conn.execute("SELECT COUNT(*),COALESCE(SUM(hit),0) FROM evaluated_legs WHERE tier='PURPLE' AND settled_at IS NOT NULL AND hit IS NOT NULL AND exchange_settlement IN (0,1) AND id IN (SELECT MAX(id) FROM evaluated_legs WHERE settled_at IS NOT NULL GROUP BY event_slug,market_slug,side)").fetchone()
        data['premium_settled'],data['premium_hits']=result[0],result[1]
    return data


def _initials(value):
    return ''.join(x[0] for x in str(value or '?').split()[:2]).upper()


def _team_info(name,schedule):
    needle=str(name or '').casefold()
    for item in schedule.values():
        for game in item.get('games',[]):
            for side in ('away','home'):
                team=game[side]
                if needle and needle in (team['name'].casefold(),team['short'].casefold(),team['abbreviation'].casefold()):
                    return team
    return {'name':name or '', 'short':name or '', 'abbreviation':'', 'color':'#64748b'}


def _color(team):
    color=str(team.get('color') or '')
    return color if re.fullmatch(r'#[0-9A-Fa-f]{6}',color) else '#64748b'


def _avatar(name,team,schedule):
    color=_color(_team_info(team,schedule))
    return f'<span class=av style="background:{esc(color)}">{esc(_initials(name or team))}</span>'


def _price_for(game,team):
    prices=game.get('prices') or {}
    for key in (team.get('name'),team.get('short')):
        if key and str(key).casefold() in prices:
            return prices[str(key).casefold()]
    return None


def _tip(value):
    try:
        return datetime.fromisoformat(str(value).replace('Z','+00:00')).astimezone(ET).strftime('%-I:%M %p ET')
    except (ValueError,TypeError):
        return 'Time unavailable'


STATUS_WORDS={'PENDING':'Waiting for approval','APPROVED':'Approved','EXECUTING':'Placing','FILLED':'Open','UNKNOWN':'Needs checking',
              'FAILED':'Failed','NO_FILL':'Not filled','DECLINED':'Declined','EXPIRED':'Expired','PRICER_REJECTED':'Rejected on price',
              'WATCHLIST':'Watchlist','PRACTICE':'Practice','COUNCIL_PASSED':'Council passed on it','SETTLED':'Settled','WON':'Won','LOST':'Lost','VOID':'Void'}
UNBET=('PRICER_REJECTED','WATCHLIST','EXPIRED','DECLINED','NO_FILL','COUNCIL_PASSED')
WOULD={'WON':'would have won','LOST':'would have lost','VOID':'would have been void'}
SIDE_WORDS={'SIDE_BUY':'Yes','SIDE_SELL':'No'}


def plain_status(status):
    return ' · '.join(STATUS_WORDS.get(part,part) for part in str(status).split(' · '))


def picked(value,year=False):
    """'Tue, Dec 2, 12:23 PM ET', or None when the saved time is missing or unreadable."""
    try:
        at=datetime.fromisoformat(str(value).replace('Z','+00:00')).astimezone(ET)
    except ValueError:
        return None
    return at.strftime('%A, %B %-d'+('' if at.year==datetime.now(ET).year else ', %Y') if year else '%a, %b %-d, %-I:%M %p ET')


def proposal_bucket(p):
    state=p.get('status')
    if state=='WATCHLIST': return 'watchlist'
    if state=='SETTLED' or p.get('outcome') in ('WON','LOST','VOID'): return 'settled'
    if state in ('APPROVED','EXECUTING','FILLED','UNKNOWN','PRACTICE'): return 'placed'
    return 'proposed'


def render_parlay_card(p,schedule=None,scores=None):
    if p.get('variant') in ('rules','extra'):
        from .strategy_page import render_pick
        return render_pick(p)
    schedule=schedule or {}
    scores=scores or {}
    is_started=p.get('status')=='EXPIRED' and p.get('status_reason')=='game started'
    out=[]
    strategy=p.get('strategy') or 'Legacy';variant=p.get('variant') or 'single';status='EXPIRED' if is_started else p.get('status') or 'Unknown';status=(str(status)+' · '+str(p.get('outcome'))) if p.get('outcome') else status
    tone='watch' if p.get('status')=='WATCHLIST' else 'won' if p.get('outcome')=='WON' else 'lost' if p.get('outcome')=='LOST' else 'await' if p.get('status')=='PENDING' else 'rej'
    gamekeys=','.join(sorted({str(x.get('event_slug')) for x in p.get('legs',[]) if x.get('event_slug')}))
    price=p.get('fill_price') or p.get('indicative_price');payout=f'{1/price:.2f}x' if isinstance(price,(int,float)) and price>0 else '—'
    need=p.get('needs_to_hit');need=(p.get('indicative_price') or 0)+(p.get('fee_est') or 0) if need is None and p.get('indicative_price') is not None else need
    label=plain_status(status)+(' · '+str(p.get('mode')) if p.get('mode')!='live' or p.get('status') in ('APPROVED','EXECUTING','FILLED','SETTLED','UNKNOWN') else '')
    if p.get('status') in UNBET and p.get('outcome') in WOULD:
        label,tone='Not bet · '+WOULD[p['outcome']],'rej'
    when,first=picked(p.get('created_at')),picked(p.get('tip_time'))
    dated=f'<div class=picked>Picked <time datetime="{esc(p.get("created_at"))}">{esc(when)}</time>'+(f' · first game {esc(first)}' if first else '')+'</div>' if when else '<div class=picked>Pick date not saved</div>'
    out.append(f'<article class="parlay {"started" if is_started else ""}" data-card data-strategy="{esc(strategy)}" data-status="{esc(proposal_bucket(p))}" data-games="{esc(gamekeys)}"><div class=p-head><div class=p-title><div class=strat>Strategy {esc(strategy)} · {"council" if variant=="council" else "single AI"}</div><h3>{esc(p.get("game_label") or "Parlay")} · #{esc(p.get("id"))}</h3></div><span class="pill {tone}" title="{esc(status)}">{esc(label)}</span></div>{dated}<div class=p-odds>')
    for label,value in [('Price',percent(price,1)),('Pays',payout),('Needs to hit',percent(need,1)),('AI says',percent(p.get('model_p_joint'),1))]:
        out.append(f'<div><div class=k>{esc(label)}</div><div class=v>{esc(value)}</div></div>')
    out.append('</div>')
    if p.get('status_reason'):
        reason=' '.join(str(p['status_reason']).split())
        out.append(f'<div class=p-foot>Reason: {esc(reason[:177]+("..." if len(reason)>177 else ""))}</div>')
    lost=[l for l in p.get('legs',[]) if leg_result(l)[0]=='LOST']
    if p.get('outcome')=='LOST':
        labels=[str(l.get('title') or l.get('market_slug') or 'Unknown leg') for l in lost]
        out.append('<div class=p-foot>Lost on: '+esc(', '.join(labels) if labels else 'leg result unavailable')+'</div>')
    out.append('<ul class=legs>')
    for leg in p.get('legs',[]):
        name=leg.get('player') or leg.get('title') or leg.get('market_slug');team=leg.get('team');stat=leg.get('stat') or ('Moneyline' if leg.get('kind')=='moneyline' else 'Prop');line=leg.get('line')
        margin=leg.get('stat_margin');actual=leg.get('actual_stat');line_text=f'{stat} {line:g}' if isinstance(line,(int,float)) else str(stat)
        result=percent(leg.get('model_p'))
        if isinstance(actual,(int,float)) and isinstance(margin,(int,float)):
            result+=f' · actual {actual:g} · {margin:+g}'
        if p.get('status')=='SETTLED' or p.get('outcome') in ('WON','LOST','VOID'):
            leg_status,detail=leg_result(leg)
            if leg.get('kind')=='moneyline':detail=final_score(leg,scores) or 'Final score unavailable'
            result=leg_status + (' · '+detail if detail else ' · result unavailable')
        team_text=(str(team)+' · ') if team else ''
        url=event_url(leg.get('event_slug'));link=f' · <a href="{esc(url)}" rel="noopener noreferrer">Open on Polymarket</a>' if url else ''
        out.append(f'<li class=leg>{_avatar(name,team,schedule)}<div class=who><b>{esc(name)}</b><span>{esc(team_text)}{esc(SIDE_WORDS.get(leg.get("side"),leg.get("side")))}{link}</span></div><div class=line><b>{esc(line_text)}</b><span>{esc(result)}</span></div></li>')
    tip=_parse_time(p.get('tip_time'))
    finished=is_started or proposal_bucket(p)=='settled' or bool(tip and tip<datetime.now(timezone.utc))
    out.append('</ul>'+('' if finished else '<div class=p-foot><span class=need>Approvals happen in Telegram</span><span class=spacer></span>'))
    if str(p.get("id") or "").isdigit() and not finished:
        out.append(f'<a class=btn-primary href="/parlays/{int(p["id"])}/bet">Use parlay</a>')

    if p.get('status')=='PENDING' and not finished:
        out.append('<div class=p-actions><button class=btn-ghost type=button disabled title="Use Telegram">Decline</button><button class=btn-ok type=button disabled title="Use Telegram">Approve</button></div>')
    out.append(('' if finished else '</div>')+'<details class=why data-key="why-'+esc(p.get('id'))+'"><summary>'+('How the council decided' if any((p.get('council') or {}).values()) else 'Why the AI picked it')+'</summary><div class=council>')
    reason=p.get('rationale') or p.get('status_reason')
    if reason:out.append(f'<div class=voice><b>Reason</b><p>{esc(reason)}</p></div>')
    for label,value in (p.get('council') or {}).items():
        if value:out.append(f'<div class=voice><b>{esc(label)}</b><p>{esc(value)}</p></div>')
    if not reason and not any((p.get('council') or {}).values()):out.append('<div class=empty>Reasoning unavailable.</div>')
    out.append('</div></details></article>')
    return ''.join(out)


def render_today(d,css=CSS,context=None):
    now=datetime.now(timezone.utc);days=dates(now);selected=d.get('selected_date') if d.get('selected_date') in days else days[0];schedule=d.get('schedule') or {day:{'games':[],'error':'Schedule unavailable'} for day in days}
    board=d.get('board',[]);parlays=d.get('today_parlays',d.get('parlays',[]));props={**{g['slug']:g['props'] for g in (d.get('home') or {}).get('games',[]) if g['props']},**d.get('props_by_slug',{})}
    active=[p for p in parlays if not (p.get('status')=='EXPIRED' and p.get('status_reason')=='game started')]
    started=[p for p in parlays if p.get('status')=='EXPIRED' and p.get('status_reason')=='game started']
    parlays=active+started
    refresh=5 if any(item.get('error')=='Loading schedule…' for item in schedule.values()) else 60
    home=d.get('home') or {'games':[],'moves':[]}
    out=['<main>',render_top(home,schedule,now),'<div class=wrap id=today data-live>',render_status(d.get('status') or [])]
    out.append('<div class=sec-h><h2>'+esc(SPORT['league'])+' games</h2><span class=sub>Percentages are win prices on Polymarket</span></div><div class=days role=group aria-label="Pick a day">')
    for i,day in enumerate(days):
        dt=datetime.fromisoformat(day);label='Today' if i==0 else 'Tomorrow' if i==1 else dt.strftime('%A')
        item=schedule.get(day,{})
        listed=item.get('games') or games_on(home,day)
        count=f' · {len(listed)} game'+('' if len(listed)==1 else 's') if listed or not item.get('error') else ''
        out.append(f'<a class=day href="/?date={esc(day)}" aria-current="{"page" if day==selected else "false"}"><b>{esc(label)}</b><span>{esc(dt.strftime("%a, %b %-d")+count)}</span></a>')
    out.append('</div><div class=rail role=group aria-label="Games">')
    for i,day in enumerate(days):
        item=schedule.get(day,{})
        games=item.get('games') or []
        fallback=games_on(home,day) if not games else []
        if item.get('stale_seconds') is not None and not fallback:
            out.append(f'<div class=game data-date="{esc(day)}" {"" if day==selected else "hidden"}>Cached schedule · {int(item["stale_seconds"])//60} minutes old · {esc(item.get("error"))}</div>')
        out.extend(render_market_game(game,day,day!=selected) for game in fallback)
        if not games and not fallback:
            why=item.get("error");far=bool(why) and (datetime.fromisoformat(day).date()-now.astimezone(ET).date()).days>=3
            text=f"Not listed yet. Polymarket lists games about three days ahead.<br><small>{esc(why)}</small>" if far else esc(why or "No NBA games scheduled.")
            out.append(f'<div class="game empty" data-date="{esc(day)}" {"" if day==selected else "hidden"}>{text}</div>')
        for game in games:
            slug=game.get('slug') or '';key=slug or ('espn-'+str(game.get('id') or ''))
            spread=game.get('spread');favorite=game.get('favorite')
            spread_text=f'{favorite} −{spread:g}' if isinstance(spread,(int,float)) and favorite else 'Spread unavailable'
            out.append(f'<button class=game type=button data-date="{esc(day)}" data-game="{esc(key)}" aria-pressed=false {"" if day==selected else "hidden"}><div class=meta><span>{esc(_tip(game.get("tip")))}</span><span>{esc(spread_text)}</span></div>')
            for side in ('away','home'):
                t=game[side];color=_color(t)
                out.append(f'<div class=team><span class=tdot style="background:{esc(color)}"></span><span class=tname>{esc(t.get("abbreviation"))}<small>{esc(t.get("short"))}</small></span><span class=pct>{esc(percent(_price_for(game,t)))}</span></div>')
            odds=[_price_for(game,game[side]) for side in ('away','home')]
            if all(isinstance(x,(int,float)) and x>0 for x in odds):
                out.append('<div class=odds aria-hidden=true>'+''.join(f'<i style="flex:{x/sum(odds):.3f};background:{esc(_color(game[side]))}"></i>' for side,x in zip(('away','home'),odds))+'</div>')
            n=props.get(slug);proptext=f'{n} props posted' if isinstance(n,int) and n>0 else 'Props post on game day'
            tag=game.get('tag');klass='clash' if tag=='Contender clash' else 'blow'
            out.append(f'<div class=foot><span class={"props-ok" if isinstance(n,int) and n>0 else "props-wait"}>{esc(proptext)}</span>'+ (f'<span class="tag {klass}">{esc(tag)}</span>' if tag else '')+'</div></button>')
    out.append('</div>')
    tonight=(d.get('props') or {}).get('rows') or []
    paper=next((r for r in d.get('settled') or [] if r.get('mode')=='paper'),{})
    paper_pnl=paper.get('pnl') or 0
    pnl=d.get('live_pnl',0) or 0
    tiles=[('Props on the board',str(len(tonight)),'Open now, any price'),('Parlays picked today',str(d.get('picks_today',0)),'Excludes watchlist'),('Paper profit',f'{"−" if paper_pnl<0 else "+" if paper_pnl>0 else ""}${abs(paper_pnl):.2f}',f'{paper["n"]} practice bet'+('' if paper["n"]==1 else 's')+' finished' if paper.get('n') else 'No practice bets finished'),('Real-money profit',f'{"−" if pnl<0 else "+" if pnl>0 else ""}${abs(pnl):.2f}',f'{d["live_settled"]} bets settled this season' if d.get('live_settled') else 'No real-money bets settled')]
    out.append('<section class=kpis aria-label=Summary>')
    for label,value,note in tiles:
        out.append(f'<div class=kpi><div class=k>{esc(label)}</div><div class="v num">{esc(value)}</div><div class=n>{esc(note)}</div></div>')
    out.append('</section>')
    usage=d.get('llm_today')
    if usage:
        out.append(f"<p class=usage>Today’s LLM usage: {int(usage['tokens']):,} known tokens · ${float(usage['cost']):.4f} estimated peak price" + (' · incomplete usage' if usage['incomplete'] else '') + '</p>')
    out.append('<div class=main><section class=col id=parlays><div class=sec-h><h2>Latest parlays</h2><span class=sub id=parlay-scope>All games</span></div>')
    if len(parlays)>5:
        out.append('<div class=filters role=group aria-label=Strategy>')
        for val,label in [('all','All'),('A','A · Same game'),('B','B · Winners'),('C','C · Props')]:
            if val in RETIRED:continue
            out.append(f'<button class=fbtn type=button data-strategy="{val}" aria-pressed="{str(val=="all").lower()}">{esc(label)}</button>')
        out.append('</div>')
    out.append('<div class=parlays id=parlay-list>')

    if not parlays:
        out.append('<div class="parlay empty">No picks or watchlist entries in the latest runs.</div>')
    for i,p in enumerate(parlays):
        is_started=p.get('status')=='EXPIRED' and p.get('status_reason')=='game started'
        if is_started and i==len(active):
            out.append('<div class=sec-h><h2>Started</h2><span class=sub>Approval expired after a game started</span></div>')
        out.append(render_parlay_card(p,schedule,d.get('scores',{})))
    out.append('<div class="parlay empty" id=parlay-filter-empty hidden>No parlays match these filters.</div><p><a href="/parlays">See all parlays</a></p></div></section><section class=col id=board>')
    today=now.astimezone(ET).date().isoformat()
    if tonight and d.get('board_date')!=today:
        best=choose(tonight)[:8]
        out.append('<div class=sec-h><h2>Prop board</h2><span class=sub>Best recent hit counts, 55¢ to 93¢</span></div>'+HOW_TO_READ+(render_rows(best) if best else '<div class="board empty">No props in this price range right now.</div>')+'<p><a href="/leg-board">See the whole board</a></p>')
    else:
        out.append('<div class=sec-h><h2>Prop board</h2><span class=sub>Graded by the picker</span></div><div class=board><div class=board-h><div class=filters role=group aria-label=Tier>')
        for val,label in [('all','All'),('PURPLE','Premium'),('GREEN','Green'),('YELLOW','Watch')]:
            out.append(f'<button class=fbtn type=button data-tier-filter="{val}" aria-pressed="{str(val=="all").lower()}">{esc(label)}</button>')
        out.append('</div><div class=filters role=group aria-label=Stat>')
        for val in ('all','PTS','REB','AST','PRA'):
            out.append(f'<button class=fbtn type=button data-stat-filter="{val}" aria-pressed="{str(val=="all").lower()}">{esc("Any stat" if val=="all" else val)}</button>')
        out.append('</div></div><div id=leg-list>')
        if not board:out.append('<div class=empty>No green, yellow, or premium legs recorded.</div>')
        for item in board:
            r=item['report'];c=r.get('candidate') or {};m=r.get('measurements') or {};tier=r['color'];stat=c.get('stat') or '';hits=m.get('hits_l10');name=c.get('player') or 'Player unavailable';team=c.get('team');line=c.get('line');price=c.get('price')
            bars=''.join('<i'+(' class=m' if not isinstance(hits,int) or i>=hits else '')+'></i>' for i in range(10));reason=r.get('color_reason') if tier=='YELLOW' else None
            h15=m.get('hits_l15');n15=m.get('games_l15');cushion=percent(m.get('cushion'));cv=m.get('cv');cv=f'{cv:.2f}' if isinstance(cv,(int,float)) else '—'
            out.append(f'<div class=legrow data-board-row data-tier="{esc(tier)}" data-stat="{esc(stat)}" data-game="{esc(item.get("event_slug") or "")}">{_avatar(name,team,schedule)}<div class=who><b>{esc(name)}</b><div class=sub>{esc(team or "Team unavailable")} · <span class="badge {"prem" if tier=="PURPLE" else "green" if tier=="GREEN" else "yellow"}">{esc("Premium" if tier=="PURPLE" else tier.capitalize())}</span></div><div class=stats><span class=hits aria-label="{esc(hits)}/10 hits">{bars}</span><span class=num>{esc(hits)}/10 · {esc(h15)}/{esc(n15)}</span><span>median <span class=num>{esc(m.get("median"))}</span></span><span>cushion <span class=num>{esc(cushion)}</span></span><span>CV <span class=num>{esc(cv)}</span></span></div>')
            if reason:out.append(f'<div class=reason>{esc(reason)}</div>')
            out.append(f'</div><div class=price><b>{esc(percent(price))}</b><span class=ln>{esc(stat)} {esc(line)}</span></div></div>')
        out.append('<div class=empty id=board-filter-empty hidden>No legs match these filters.</div></div></div>')
    out.append('</section></div>')
    latest=d.get('latest_slate_report')
    out.append('<section class=notes><div class=sec-h><h2>The picker’s own notes</h2><span class=sub>Raw text it saved for itself</span></div>')
    if latest:out.append(f'<details class=fold data-key=slate><summary>Last picker report</summary><div><b>{esc(latest.get("name"))}</b><pre class=report-copy>{esc(latest.get("text"))}</pre></div></details>')
    if d.get('rules'):
        out.append('<details class=fold data-key=rules><summary>Active rules</summary><div>'+''.join(f'<p>#{esc(r.get("id"))}: {esc(r.get("text"))}</p>' for r in d['rules'])+'</div></details>')
    out.append(f'<details class=fold data-key=report><summary>Results so far, in detail</summary><pre>{esc(d.get("report"))}</pre></details></section></div></main>')
    return document('Today',''.join(out),context,'Today',refresh,css)


def gather_parlays(conn,strategy='',variant='',status='',now=None,limit=None,page=1):
    """Matching parlays, today's first. With `limit`, returns (one page of them, how many match)."""
    if conn is None:return [] if limit is None else ([],0)
    now=now or datetime.now(timezone.utc);today=now.astimezone(ET).date()
    rows=conn.execute("SELECT * FROM parlays WHERE mode!='test' ORDER BY created_at DESC,id DESC").fetchall()
    result=[]
    for row in rows:
        p=dict(row)
        if strategy and (p.get('strategy') or '')!=strategy:continue
        if variant and (p.get('variant') or 'single')!=variant:continue
        outcome=p.get('outcome');state=p.get('status')
        matches={'proposed':proposal_bucket(p)=='proposed','settled':proposal_bucket(p)=='settled','pending':state=='PENDING','placed':proposal_bucket(p)=='placed',
                 'won':outcome=='WON','lost':outcome=='LOST','watchlist':state=='WATCHLIST','expired':state=='EXPIRED'}
        if status and not matches.get(status,False):continue
        item={'row':row}
        try:item['is_today']=datetime.fromisoformat(str(p.get('created_at')).replace('Z','+00:00')).astimezone(ET).date()==today
        except (TypeError,ValueError):item['is_today']=False
        result.append(item)
    result.sort(key=lambda p:not p['is_today'])
    shown=result if limit is None else result[(page-1)*limit:page*limit]
    sources=LegSources(conn)
    shown=[{**hydrate_parlay(conn,p['row'],sources),'is_today':p['is_today']} for p in shown]
    return shown if limit is None else (shown,len(result))


def recent_parlays(conn,latest,count=3,now=None):
    """The latest runs' parlays while they are fresh; otherwise the newest few saved, so the home page never leads with stale ones."""
    if conn is None:return latest
    since=((now or datetime.now(timezone.utc))-timedelta(days=2)).isoformat()
    fresh=[p for p in latest if str(p.get('created_at') or '')>=since]
    if fresh:return fresh
    sources=LegSources(conn)
    return [hydrate_parlay(conn,row,sources) for row in conn.execute("SELECT * FROM parlays WHERE mode!='test' ORDER BY created_at DESC,id DESC LIMIT ?",(count,))]


def render_parlays(parlays,strategy='',variant='',status='',scores=None,total=None,page=1):
    def options(values,selected):
        return ''.join(f'<option value="{esc(key)}"'+(' selected' if key==selected else '')+f'>{esc(label)}</option>' for key,label in values)
    out=['<form method=get action="/parlays" class=filters data-auto aria-label="Parlay filters">',
         '<label>Strategy <select name=strategy>'+options([(k,v) for k,v in (('','All'),('A','A'),('B','B'),('C','C')) if k not in RETIRED or k==strategy],strategy)+'</select></label>',
         '<label>Picker <select name=variant>'+options([(k,v) for k,v in (('','All'),*PICKERS.items()) if k not in RETIRED or k==variant],variant)+'</select></label>',
         '<label>Status <select name=status>'+options([('','All'),('placed','Open'),('settled','Finished'),('proposed','Never bet'),('watchlist','Watchlist')],status)+'</select></label>',
         '<button class=btn-primary type=submit>Apply</button></form>']
    if not parlays:out.append('<p>No parlays match these filters. <a href="/parlays">Show all parlays</a></p>')
    elif total is not None:
        first=(page-1)*PAGE_SIZE+1;out.append(f'<p class=ln-sub>Showing {first}–{first+len(parlays)-1} of {total}, newest first</p>')
    last=None
    for p in parlays:
        day='Today' if p['is_today'] else picked(p.get('created_at'),True) or 'Date not saved'
        if day!=last:
            out.append(f'<h2>{esc(day)}</h2>');last=day
        out.append(render_parlay_card(p,scores=scores))
    if total is not None and total>PAGE_SIZE:
        link=lambda label,to:'<a href="/parlays?'+esc(urlencode({k:v for k,v in {'strategy':strategy,'variant':variant,'status':status,'page':to}.items() if v}))+f'">{label}</a>'
        out.append('<nav class="seg pages" aria-label="Pages">'+(link('Newer',page-1) if page>1 else '')+(link('Older',page+1) if page*PAGE_SIZE<total else '')+'</nav>')
    return ''.join(out)
