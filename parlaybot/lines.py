"""Record public Polymarket player-prop prices over time. Read-only: no login, no orders.

  python -m parlaybot.lines            one collection pass (the timer runs this)

One event-detail request returns every prop of a game with both best quotes, so a
pass costs at most one list request plus one request per game that is due. Prices
live in their own SQLite file (data/lines.db), which keeps this recorder off the
main database's write lock and out of its daily full copy.

A snapshot row is written only when something about a market changed. Together with
line_checks (one row per game per pass) that still tells you the price at any
checked moment, without storing the same number again every five minutes.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import time
from datetime import datetime, time as clock_time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .markets import _events_from, _parse_time
from .pm_client import PMError, PolymarketUS, amount

ET = ZoneInfo('America/New_York')

SCHEMA = '''
CREATE TABLE IF NOT EXISTS line_games (
  event_slug TEXT PRIMARY KEY, title TEXT NOT NULL, tip_time TEXT NOT NULL,
  listed_markets INTEGER, closed INTEGER NOT NULL DEFAULT 0, prop_count INTEGER,
  first_seen_at TEXT NOT NULL, last_ok_at TEXT, next_due_at TEXT,
  failures INTEGER NOT NULL DEFAULT 0, last_error TEXT
);
CREATE INDEX IF NOT EXISTS line_games_tip ON line_games(tip_time);
CREATE TABLE IF NOT EXISTS line_markets (
  id INTEGER PRIMARY KEY, market_slug TEXT NOT NULL UNIQUE,
  event_slug TEXT NOT NULL REFERENCES line_games(event_slug),
  player TEXT NOT NULL, stat TEXT NOT NULL, line REAL, title TEXT NOT NULL,
  yes_label TEXT NOT NULL, no_label TEXT NOT NULL,
  first_seen_at TEXT NOT NULL, first_yes REAL, first_yes_at TEXT,
  last_seen_at TEXT NOT NULL, yes_price REAL, no_price REAL,
  yes_tradable INTEGER NOT NULL, no_tradable INTEGER NOT NULL, status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS line_markets_event ON line_markets(event_slug);
CREATE TABLE IF NOT EXISTS line_snapshots (
  market_id INTEGER NOT NULL REFERENCES line_markets(id), observed_at TEXT NOT NULL,
  yes_price REAL, no_price REAL, yes_tradable INTEGER NOT NULL, no_tradable INTEGER NOT NULL,
  status TEXT NOT NULL, PRIMARY KEY (market_id, observed_at)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS line_checks (
  event_slug TEXT NOT NULL, observed_at TEXT NOT NULL, prop_count INTEGER, error TEXT,
  PRIMARY KEY (event_slug, observed_at)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS line_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
'''

STATS = {'basketball_player_points': 'Points', 'basketball_player_rebounds': 'Rebounds',
         'basketball_player_assists': 'Assists', 'basketball_player_threes': 'Threes',
         'basketball_player_points_rebounds_assists': 'Pts + Reb + Ast',
         'basketball_player_steals': 'Steals', 'basketball_player_blocks': 'Blocks',
         'basketball_player_double_double': 'Double-double',
         'basketball_player_triple_double': 'Triple-double'}

NEAR = timedelta(hours=24)            # poll every pass inside this
FAR = timedelta(hours=72)             # poll hourly inside this, ignore anything later
AFTER_TIP = timedelta(hours=6)        # stop asking about a game this long after tip
FAST = timedelta(minutes=5)
SLOW = timedelta(hours=1)
JITTER = timedelta(seconds=45)        # a pass a few seconds early must not skip a turn
REQUEST_GAP = 0.5                     # seconds between requests: 2/s against a 25/s limit
PASS_BUDGET = 150                     # seconds; whatever is left waits for the next pass
# The purple prop recorder works in these Eastern windows; stay out of its way.
QUIET = ((clock_time(12, 10), clock_time(12, 30)), (clock_time(17, 40), clock_time(18, 0)))


def quiet_until(now):
    """End of the quiet window `now` falls in (Eastern datetime), or None."""
    local = now.astimezone(ET)
    for start, end in QUIET:
        if start <= local.time() < end:
            return datetime.combine(local.date(), end, ET)
    return None


def lines_db_path(cfg) -> Path:
    return Path(os.environ.get('PARLAYBOT_LINES_DB') or cfg.db_path.parent / 'lines.db')


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.executescript(SCHEMA)
    return conn


def stamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec='seconds')


def _price(value):
    value = amount(value)
    return value if value is not None and 0 < value < 1 else None


def parse_prop(market):
    """One player-prop market as a plain dict, or None when it is some other market."""
    if not isinstance(market, dict) or not market.get('slug'):
        return None
    kind = str(market.get('sportsMarketType') or '').lower()
    if 'player' not in kind:
        return None
    metadata = market.get('metadata') if isinstance(market.get('metadata'), dict) else {}
    subject = market.get('subject') if isinstance(market.get('subject'), dict) else {}
    title = str(market.get('title') or market.get('question') or market['slug'])
    sides = [s for s in market.get('marketSides') or [] if isinstance(s, dict)]
    yes_side = next((s for s in sides if s.get('long') is True), {})
    no_side = next((s for s in sides if s.get('long') is False), {})
    bid = _price(market.get('bestBidQuote'))
    line = market.get('line')
    is_open = (market.get('status') in (None, '', 'MARKET_STATUS_OPEN')
               and not market.get('closed') and market.get('active') is not False)
    return {
        'market_slug': str(market['slug']),
        'player': str(metadata.get('playerName') or subject.get('displayName') or subject.get('name') or 'Player not named'),
        'stat': STATS.get(kind) or kind.split('player_')[-1].replace('_', ' ').capitalize(),
        'line': float(line) if isinstance(line, (int, float)) and not isinstance(line, bool) else None,
        'title': title,
        'yes_label': str(yes_side.get('description') or 'Yes'),
        'no_label': str(no_side.get('description') or 'No'),
        'yes_price': _price(market.get('bestAskQuote')),
        # Buying the other side means selling into the best bid, so it costs 1 - bid.
        'no_price': None if bid is None else round(1 - bid, 4),
        'yes_tradable': int(yes_side.get('tradable') is not False),
        'no_tradable': int(no_side.get('tradable') is not False),
        'status': 'open' if is_open else 'closed',
    }


def _meta(conn, key):
    row = conn.execute('SELECT value FROM line_meta WHERE key=?', (key,)).fetchone()
    return row[0] if row else None


def _set_meta(conn, **values):
    conn.executemany('INSERT INTO line_meta(key,value) VALUES (?,?) '
                     'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                     [(k, str(v)) for k, v in values.items()])


def _backoff(failures):
    return min(FAST * 2 ** (min(failures, 5) - 1), SLOW)


def save_games(conn, events, now):
    """Insert or refresh the schedule rows; returns how many usable games were listed."""
    saved = 0
    for event in events:
        if not isinstance(event, dict):
            continue
        tip = _parse_time(event.get('startTime'))
        slug = event.get('slug')
        if tip is None or not slug:
            continue
        counts = event.get('marketCounts') if isinstance(event.get('marketCounts'), dict) else {}
        conn.execute('''INSERT INTO line_games(event_slug,title,tip_time,listed_markets,closed,first_seen_at)
                        VALUES (?,?,?,?,?,?) ON CONFLICT(event_slug) DO UPDATE SET title=excluded.title,
                        tip_time=excluded.tip_time, listed_markets=excluded.listed_markets,
                        closed=MAX(closed, excluded.closed)''',
                     (str(slug), str(event.get('title') or slug), stamp(tip), counts.get('numMarkets'),
                      int(bool(event.get('closed') or event.get('ended'))), stamp(now)))
        saved += 1
    return saved


def due_games(conn, now):
    """Unfinished games whose turn it is, soonest tip first."""
    due = []
    for game in conn.execute('SELECT * FROM line_games WHERE closed=0 AND tip_time BETWEEN ? AND ? ORDER BY tip_time',
                             (stamp(now - AFTER_TIP), stamp(now + FAR))):
        far = _parse_time(game['tip_time']) > now + NEAR
        if far and game['listed_markets'] is not None and game['listed_markets'] <= 1:
            continue        # only the moneyline is up, so there is no prop to fetch yet
        if not game['next_due_at'] or _parse_time(game['next_due_at']) <= now + JITTER:
            due.append(game)
    return due


def save_detail(conn, game, detail, now):
    """Store one game's props. Raises ValueError for a reply that should not be trusted."""
    if not isinstance(detail, dict) or not isinstance(detail.get('markets'), list):
        raise ValueError('reply has no markets list')
    slug, at = game['event_slug'], stamp(now)
    over = bool(detail.get('closed') or detail.get('ended'))
    props = {}
    for market in detail['markets']:
        prop = parse_prop(market)
        if prop:
            props[prop['market_slug']] = prop
    known = {r['market_slug']: r for r in conn.execute('SELECT * FROM line_markets WHERE event_slug=?', (slug,))}
    if known and not props and not over:
        raise ValueError('props missing from the reply')
    written = 0
    watched = ('yes_price', 'no_price', 'yes_tradable', 'no_tradable', 'status')
    for prop in props.values():
        old = known.get(prop['market_slug'])
        if old is None:
            cursor = conn.execute('''INSERT INTO line_markets(market_slug,event_slug,player,stat,line,title,yes_label,
                no_label,first_seen_at,first_yes,first_yes_at,last_seen_at,yes_price,no_price,yes_tradable,no_tradable,status)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (prop['market_slug'], slug, prop['player'], prop['stat'], prop['line'], prop['title'], prop['yes_label'],
                 prop['no_label'], at, prop['yes_price'], at if prop['yes_price'] is not None else None, at,
                 *(prop[k] for k in watched)))
            market_id = cursor.lastrowid
        else:
            market_id = old['id']
            conn.execute('''UPDATE line_markets SET last_seen_at=?,yes_price=?,no_price=?,yes_tradable=?,no_tradable=?,
                status=?, first_yes_at=CASE WHEN first_yes IS NULL AND ? IS NOT NULL THEN ? ELSE first_yes_at END,
                first_yes=COALESCE(first_yes,?) WHERE id=?''',
                (at, *(prop[k] for k in watched), prop['yes_price'], at, prop['yes_price'], market_id))
        if old is None or any(old[k] != prop[k] for k in watched):
            conn.execute('INSERT OR REPLACE INTO line_snapshots VALUES (?,?,?,?,?,?,?)',
                         (market_id, at, *(prop[k] for k in watched)))
            written += 1
    # A market that vanished from a good reply keeps its last price but is no longer on offer.
    gone_status = 'closed' if over else 'unlisted'
    for market_slug, old in known.items():
        if market_slug not in props and old['status'] not in ('closed', gone_status):
            conn.execute('UPDATE line_markets SET status=? WHERE id=?', (gone_status, old['id']))
            conn.execute('INSERT OR REPLACE INTO line_snapshots VALUES (?,?,?,?,?,?,?)',
                         (old['id'], at, *(old[k] for k in watched[:4]), gone_status))
            written += 1
    if over:
        conn.execute("UPDATE line_markets SET status='closed' WHERE event_slug=?", (slug,))
    tip = _parse_time(detail.get('startTime')) or _parse_time(game['tip_time'])
    wait = FAST if tip <= now + NEAR else SLOW
    conn.execute('''UPDATE line_games SET tip_time=?,closed=?,prop_count=?,last_ok_at=?,next_due_at=?,failures=0,
                    last_error=NULL WHERE event_slug=?''', (stamp(tip), int(over), len(props), at, stamp(now + wait), slug))
    conn.execute('INSERT OR REPLACE INTO line_checks VALUES (?,?,?,NULL)', (slug, at, len(props)))
    return len(props), written


class RateLimited(Exception):
    pass


class Fetcher:
    """GETs through the existing client, spaced out, with one quick retry.

    The client's own retries are off because they sleep for however long the server
    says; here a 429 ends the pass and the wait is kept in the database instead.
    """

    def __init__(self, pm, sleep=time.sleep):
        self.pm, self.sleep, self.requests = pm, sleep, 0

    def get(self, path, query=None):
        for attempt in (0, 1):
            if self.requests:
                self.sleep(REQUEST_GAP if not attempt else 2)
            self.requests += 1
            try:
                return self.pm._request('GET', path, query=query, retries=0)
            except PMError as exc:
                if exc.status == 429:
                    raise RateLimited from exc
                if attempt or (exc.status is not None and exc.status < 500):
                    raise


def collect(pm, league, conn, now=None, sleep=time.sleep, clock=time.monotonic):
    """One pass. `now` fixes the time of every row, for tests; normally each request gets its own."""
    started = clock()

    def current():
        return now or datetime.now(timezone.utc)

    result = {'skipped': None, 'requests': 0, 'games': 0, 'props': 0, 'snapshots': 0, 'failed': []}
    begin = current()
    if quiet_until(begin):
        result['skipped'] = 'quiet window'
        return result
    pause = _parse_time(_meta(conn, 'paused_until'))
    if pause and pause > begin:
        result['skipped'] = 'rate-limit pause'
        return result
    fetcher = Fetcher(pm, sleep)
    try:
        list_due = _parse_time(_meta(conn, 'list_due_at'))
        if list_due is None or list_due <= begin + JITTER:
            try:
                events, offset = [], 0
                while offset < 500:
                    batch = _events_from(fetcher.get(f'/v2/leagues/{league}/events', {'limit': 100, 'offset': offset}))
                    events += batch
                    offset += 100
                    if len(batch) < 100:
                        break
                with conn:
                    save_games(conn, events, current())
                    _set_meta(conn, list_due_at=stamp(current() + SLOW), list_ok_at=stamp(current()), list_failures=0)
            except RateLimited:
                raise
            except Exception as exc:      # games already known are still collected below
                conn.rollback()
                failures = int(_meta(conn, 'list_failures') or 0) + 1
                with conn:
                    _set_meta(conn, list_failures=failures, list_due_at=stamp(current() + _backoff(failures)))
                result['failed'].append(f'game list: {_reason(exc)}')
        for game in due_games(conn, begin):
            if clock() - started > PASS_BUDGET:
                result['failed'].append('time budget reached; remaining games wait for the next pass')
                break
            try:
                reply = fetcher.get(f"/v1/events/slug/{game['event_slug']}")
                detail = reply.get('event', reply) if isinstance(reply, dict) else None
                with conn:
                    props, written = save_detail(conn, game, detail, current())
                result['games'] += 1
                result['props'] += props
                result['snapshots'] += written
            except RateLimited:
                raise
            except Exception as exc:      # one bad game must not cost the others their update
                conn.rollback()
                failures = game['failures'] + 1
                with conn:
                    conn.execute('UPDATE line_games SET failures=?,last_error=?,next_due_at=? WHERE event_slug=?',
                                 (failures, _reason(exc), stamp(current() + _backoff(failures)), game['event_slug']))
                    conn.execute('INSERT OR REPLACE INTO line_checks VALUES (?,?,NULL,?)',
                                 (game['event_slug'], stamp(current()), _reason(exc)))
                result['failed'].append(f"{game['event_slug']}: {_reason(exc)}")
        with conn:
            _set_meta(conn, limit_failures=0)
    except RateLimited:
        hits = int(_meta(conn, 'limit_failures') or 0) + 1
        with conn:
            _set_meta(conn, limit_failures=hits, paused_until=stamp(current() + _backoff(hits + 1)))
        result['failed'].append('rate limited: pass stopped')
    result['requests'] = fetcher.requests
    return result


def _reason(exc):
    return (str(exc) if isinstance(exc, (PMError, ValueError)) else type(exc).__name__)[:200]


def main():
    from .config import load_config
    cfg = load_config()
    # Empty credentials on purpose: this process cannot sign a request even by mistake.
    pm = PolymarketUS('', '', cfg.pm_api_base, cfg.pm_gateway_base)
    conn = connect(lines_db_path(cfg))
    try:
        result = collect(pm, cfg.pm_nba_league_slug, conn)
    finally:
        conn.close()
    print(result)
    return 1 if result['failed'] and not result['games'] else 0


if __name__ == '__main__':
    sys.exit(main())
