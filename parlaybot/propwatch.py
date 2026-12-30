"""Record public NBA player-stat market availability without trading."""
from datetime import datetime, timedelta, timezone
import sqlite3

from .markets import _parse_time, fetch_nba_events
from .pm_client import PMError, PolymarketUS

SCHEMA = '''CREATE TABLE IF NOT EXISTS prop_availability (
    id INTEGER PRIMARY KEY, observed_at TEXT NOT NULL, event_slug TEXT NOT NULL,
    game TEXT NOT NULL, tip_time TEXT NOT NULL, prop_count INTEGER, error TEXT
)'''


def is_player_stat_market(m):
    subject = m.get('subject') if isinstance(m.get('subject'), dict) else {}
    metadata = m.get('metadata') if isinstance(m.get('metadata'), dict) else {}
    market_type = str(m.get('sportsMarketType') or '').lower()
    player_market = ('player' in market_type
                     or str(subject.get('subjectType') or '').lower() == 'player'
                     or bool(metadata.get('playerName')))
    prop_type = ('player' in market_type
                 or 'PROP' in str(m.get('sportsMarketTypeV2') or '').upper()
                 or 'prop' in str(m.get('marketType') or '').lower())
    return bool(player_market and prop_type)


def collect(pm, league, conn, now=None):
    """Log every dated event through 36 hours; NULL count means detail failed."""
    now = now or datetime.now(timezone.utc)
    events = fetch_nba_events(pm, league)
    rows = []
    for e in events:
        tip = _parse_time(e.get('startTime'))
        slug = e.get('slug')
        if not tip or not slug or not now <= tip <= now + timedelta(hours=36):
            continue
        try:
            detail = pm.event_by_slug(slug)
            detail = detail.get('event', detail) if isinstance(detail, dict) else None
            if not isinstance(detail, dict) or not isinstance(detail.get('markets'), list):
                raise ValueError('event detail has no markets list')
            count = sum(is_player_stat_market(m) for m in detail['markets'] if isinstance(m, dict))
            error = None
        except (PMError, ValueError, TypeError):
            count, error = None, 'detail unavailable'
        rows.append((now.isoformat(timespec='seconds'), slug, e.get('title') or slug,
                     tip.isoformat(timespec='seconds'), count, error))
    conn.execute(SCHEMA)
    with conn:
        conn.executemany('INSERT INTO prop_availability(observed_at,event_slug,game,tip_time,prop_count,error) VALUES (?,?,?,?,?,?)', rows)
    return {'events': len(rows), 'detail_failures': sum(r[4] is None for r in rows),
            'player_stat_markets': sum(r[4] or 0 for r in rows)}


def run(cfg):
    pm = PolymarketUS('', '', cfg.pm_api_base, cfg.pm_gateway_base)
    with sqlite3.connect(cfg.db_path, timeout=30) as conn:
        result=collect(pm, cfg.pm_nba_league_slug, conn)
    from .db import DB
    from .research_espn import EspnResearch
    from zoneinfo import ZoneInfo
    source=EspnResearch(timeout=cfg.nba_timeout)
    injuries=source.injuries()
    if source.injuries_ok:
        db=DB(cfg.db_path)
        db.save_injury_snapshot(datetime.now(ZoneInfo('America/New_York')).date().isoformat(),injuries)
        db.conn.close()
    from .stat_tracking import update_stat_margins
    db=DB(cfg.db_path)
    try:
        result['stat_margins_updated']=update_stat_margins(db,pm,source=source,limit=20)
    finally:
        db.conn.close()
    result['injury_snapshot_ok']=source.injuries_ok
    return result
