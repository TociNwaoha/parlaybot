"""Resolve game-log evidence only when an exchange market has settled."""
from datetime import date, datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo
from .markets import _parse_time
from .research_espn import EspnResearch, norm_name
from .strategy_phase1 import _stat
from .db import utcnow

ET=ZoneInfo('America/New_York')


def _eastern_date(value):
    """Game-log dates are UTC timestamps; a night tip-off falls on the next UTC day."""
    text=str(value or '')
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}',text):
        return date.fromisoformat(text)
    when=_parse_time(text)
    return when.astimezone(ET).date() if when else None


def actual_for_game(source, athlete_id, tip_time, cache):
    if not athlete_id:
        return None
    key=str(athlete_id)
    if key not in cache:
        try:
            cache[key]=source.gamelog(key)
        except (RuntimeError,ValueError,KeyError):
            cache[key]=[]
    tip=_parse_time(tip_time)
    if not tip:
        return None
    day=tip.astimezone(ET).date()
    matches=[]
    for row in cache[key]:
        if _eastern_date(row.get('date'))==day and row.get('regular_season_verified') and str(row.get('wl') or '').upper().startswith(('W','L')) and (row.get('MIN') or 0)>0:
            matches.append(row)
    return matches[0] if len(matches)==1 else None


def verified_stat(game, stat):
    if not game:
        return None
    required={'PRA':{'PTS','REB','AST'}}.get(stat,{stat})
    if not required.issubset(set(game.get('available_stats') or [])):
        return None
    return _stat(game,stat)


def update_stat_margins(db,pm,source=None,now=None,limit=100):
    now=now or datetime.now(timezone.utc)
    source=source or EspnResearch()
    cutoff=(now-timedelta(hours=6)).isoformat()
    cache={}; market_cache={}; found=0
    def settled(slug):
        if slug not in market_cache:
            try:
                data=pm.settlement(slug)
                val=data.get('settlement') if isinstance(data,dict) else None
                market_cache[slug]=None if val is None else float(val)
            except Exception:
                market_cache[slug]=None
        return market_cache[slug]
    rows=db.conn.execute("SELECT * FROM evaluated_legs WHERE settled_at IS NULL AND tip_time<=? AND athlete_id IS NOT NULL ORDER BY attempts,tip_time,id LIMIT ?",(cutoff,limit)).fetchall()
    for row in rows:
        db.conn.execute("UPDATE evaluated_legs SET attempts=attempts+1 WHERE id=?",(row['id'],))
        settlement=settled(row['market_slug'])
        if settlement is None:
            continue
        game=actual_for_game(source,row['athlete_id'],row['tip_time'],cache)
        actual=verified_stat(game,row['stat'])
        if actual is None or row['line'] is None:
            continue
        hit=actual>=row['line'] if row['line_inclusive'] else actual>row['line']
        db.conn.execute("UPDATE evaluated_legs SET actual=?,margin=?,hit=?,exchange_settlement=?,settled_at=? WHERE id=? AND settled_at IS NULL",(actual,actual-row['line'],int(hit),settlement,utcnow(),row['id']))
        found+=1
    # Match recorded parlay legs to a tracked candidate observation by event/market/side.
    db.conn.execute("UPDATE legs SET actual_stat=(SELECT e.actual FROM evaluated_legs e WHERE e.event_slug=legs.event_slug AND e.market_slug=legs.market_slug AND e.side=legs.side AND e.settled_at IS NOT NULL ORDER BY e.id DESC LIMIT 1), stat_margin=(SELECT e.margin FROM evaluated_legs e WHERE e.event_slug=legs.event_slug AND e.market_slug=legs.market_slug AND e.side=legs.side AND e.settled_at IS NOT NULL ORDER BY e.id DESC LIMIT 1) WHERE stat IS NOT NULL AND actual_stat IS NULL AND EXISTS (SELECT 1 FROM evaluated_legs e WHERE e.event_slug=legs.event_slug AND e.market_slug=legs.market_slug AND e.side=legs.side AND e.settled_at IS NOT NULL)")
    # Backfill existing settled parlay legs even if they predate v1.4 tracking.
    roster_cache={}
    old=db.conn.execute("SELECT l.*,p.tip_time FROM legs l JOIN parlays p ON p.id=l.parlay_id WHERE l.stat IS NOT NULL AND l.actual_stat IS NULL AND l.player IS NOT NULL AND l.team IS NOT NULL AND p.tip_time<=? ORDER BY p.tip_time,l.id LIMIT ?",(cutoff,limit)).fetchall()
    for leg in old:
        if settled(leg['market_slug']) is None:
            continue
        team=norm_name(leg['team'])
        if team not in roster_cache:
            try:
                matches=source.find_teams(leg['team'])
                exact=next((x for x in matches if norm_name(x.get('displayName',''))==team),None)
                roster_cache[team]=source.roster(exact) if exact else {}
            except (RuntimeError,ValueError,KeyError):
                roster_cache[team]={}
        athlete=roster_cache[team].get(norm_name(leg['player']))
        # A cross-game parlay's stored tip is the earliest leg, not necessarily this leg.
        match=re.search(r'\b(20\d{2}-\d{2}-\d{2})\b',leg['event_slug'] or '')
        if not match:
            continue
        event_day=match.group(1)+'T12:00:00-05:00'
        game=actual_for_game(source,athlete,event_day,cache)
        actual=verified_stat(game,leg['stat'])
        if actual is not None and leg['line'] is not None:
            db.conn.execute("UPDATE legs SET actual_stat=?,stat_margin=? WHERE id=? AND actual_stat IS NULL",(actual,actual-leg['line'],leg['id']))
            found+=1
    return found
