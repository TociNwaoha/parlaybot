"""Record live NBA scores beside the moneyline price. Read-only: no login, no orders.

  python -m parlaybot.scores            one pass (the timer runs this every minute)

One public Polymarket US list request returns the score, quarter, clock and best quotes of every game under way.
A pass with no game near or under way makes no request, apart from an hourly look at the schedule.
Rows live in their own file (data/scores.db).
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .lines import _price, quiet_until, stamp
from .markets import _events_from, _parse_time, classify
from .pm_client import PMError, PolymarketUS

SCHEMA = '''
CREATE TABLE IF NOT EXISTS score_games (
  event_slug TEXT PRIMARY KEY, title TEXT, tip_time TEXT NOT NULL, market_slug TEXT, first_team TEXT, second_team TEXT,
  finished INTEGER NOT NULL DEFAULT 0, final_score TEXT
);
CREATE TABLE IF NOT EXISTS score_ticks (
  event_slug TEXT NOT NULL REFERENCES score_games(event_slug), observed_at TEXT NOT NULL,
  period TEXT, clock TEXT, first_score INTEGER, second_score INTEGER,
  ask REAL, bid REAL, tradable INTEGER NOT NULL, source_updated TEXT, PRIMARY KEY (event_slug, observed_at)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS score_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
'''
BEFORE_TIP, AFTER_TIP, AHEAD, HOUR = timedelta(minutes=15), timedelta(hours=5), timedelta(hours=24), timedelta(hours=1)
GAME = re.compile(r'nba-[a-z]+-[a-z]+-\d{4}-\d\d-\d\d')


def scores_db_path(cfg) -> Path:
    return Path(os.environ.get('PARLAYBOT_SCORES_DB') or cfg.db_path.parent / 'scores.db')


def connect(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.executescript(SCHEMA)
    return conn


def _meta(conn, key):
    row = conn.execute('SELECT value FROM score_meta WHERE key=?', (key,)).fetchone()
    return row[0] if row else None


def _set_meta(conn, **values):
    conn.executemany('INSERT OR REPLACE INTO score_meta VALUES (?,?)', [(k, str(v)) for k, v in values.items()])


def _score(event):
    """Polymarket lists the moneyline's Yes team first in the score."""
    match = re.fullmatch(r'\s*(\d+)\s*-\s*(\d+)\s*', str(event.get('score') or ''))
    return (int(match[1]), int(match[2])) if match else (None, None)


def save(conn, event, now):
    """Store one game; returns 1 when a price row was added."""
    slug, tip = str(event.get('slug') or ''), _parse_time(event.get('startTime'))
    if not GAME.fullmatch(slug) or '-lead-' in slug or tip is None:
        return 0
    market = next((m for m in event.get('markets') or [] if classify(m) == ('moneyline', None)), None) or {}
    sides = market.get('marketSides') or []
    name = lambda long: next(((s.get('team') or {}).get('name') for s in sides if s.get('long') is long), None)
    over = bool(event.get('ended') or event.get('closed'))
    conn.execute('''INSERT INTO score_games VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(event_slug) DO UPDATE SET tip_time=excluded.tip_time,
        market_slug=COALESCE(excluded.market_slug,market_slug), first_team=COALESCE(excluded.first_team,first_team),
        second_team=COALESCE(excluded.second_team,second_team), finished=excluded.finished, final_score=excluded.final_score''',
        (slug, event.get('title'), stamp(tip), market.get('slug'), name(True), name(False), int(over), event.get('score') if over else None))
    if over or not market or not tip - BEFORE_TIP <= now <= tip + AFTER_TIP:
        return 0
    first, second = _score(event)
    is_open = market.get('status') in (None, '', 'MARKET_STATUS_OPEN') and all(s.get('tradable') is not False for s in sides)
    conn.execute('INSERT OR REPLACE INTO score_ticks VALUES (?,?,?,?,?,?,?,?,?,?)',
                 (slug, stamp(now), event.get('period'), event.get('elapsed'), first, second,
                  _price(market.get('bestAskQuote')), _price(market.get('bestBidQuote')), int(is_open), event.get('updatedAt')))
    return 1


def collect(pm, conn, now=None):
    now = now or datetime.now(timezone.utc)
    if quiet_until(now):
        return {'skipped': 'quiet window'}
    pause = _parse_time(_meta(conn, 'paused_until'))
    if pause and pause > now:
        return {'skipped': 'pause after a refused or limited request'}
    listed = _parse_time(_meta(conn, 'listed_at'))
    schedule = listed is None or now - listed >= HOUR
    active = conn.execute('SELECT COUNT(*) FROM score_games WHERE finished=0 AND tip_time BETWEEN ? AND ?',
                          (stamp(now - AFTER_TIP), stamp(now + BEFORE_TIP))).fetchone()[0]
    if not schedule and not active:
        return {'skipped': 'no game near'}
    until = now + (AHEAD if schedule else BEFORE_TIP)
    query = {'limit': 50, 'tagSlug': 'nba', 'startTimeMin': (now - AFTER_TIP).strftime('%Y-%m-%dT%H:%M:%SZ'),
             'startTimeMax': until.strftime('%Y-%m-%dT%H:%M:%SZ')}
    try:
        events = _events_from(pm._request('GET', '/v1/events', query=query, retries=0))
    except PMError as exc:
        refused = exc.status in (401, 403, 429, 451)
        with conn:
            _set_meta(conn, last_error=f'{stamp(now)} {exc}'[:200], **({'paused_until': stamp(now + timedelta(minutes=10))} if refused else {}))
        return {'failed': str(exc)[:200]}
    with conn:
        rows = sum(save(conn, event, now) for event in events if isinstance(event, dict))
        _set_meta(conn, last_ok_at=stamp(now), **({'listed_at': stamp(now)} if schedule else {}))
    return {'games': len(events), 'rows': rows}


def main():
    from .config import load_config
    cfg = load_config()
    pm = PolymarketUS('', '', cfg.pm_api_base, cfg.pm_gateway_base)     # no credentials on purpose
    conn = connect(scores_db_path(cfg))
    try:
        result = collect(pm, conn)
    finally:
        conn.close()
    print(result)
    return 1 if 'failed' in result else 0


if __name__ == '__main__':
    sys.exit(main())
