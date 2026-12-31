"""Record public Polymarket NFL and soccer prices over time. Read-only: no login, no orders.

  python -m parlaybot.sports_lines     one collection pass (the timer runs this)

The NBA recorder (lines.py) is only imported here, never changed. These sports go in
their own file, data/lines_sports.db, because other parts of the site
treat every row of data/lines.db as an NBA game. The tables have the same names and
columns as the NBA ones plus sport, league, market_count and kind.

Kept: full-game winner (with the soccer draw as its own row), spread, total, team
totals and every player prop. Not kept: half and quarter lines and novelty markets
such as exact score, which would double the size for little use.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .lines import (AFTER_TIP, FAST, JITTER, NEAR, PASS_BUDGET, SLOW, Fetcher, RateLimited, _backoff, _meta,
                    _price, _reason, _set_meta, quiet_until, stamp)
from .markets import _events_from, _parse_time
from .pm_client import PolymarketUS

SCHEMA = '''
CREATE TABLE IF NOT EXISTS line_games (
  event_slug TEXT PRIMARY KEY, sport TEXT NOT NULL, league TEXT NOT NULL, title TEXT NOT NULL, tip_time TEXT NOT NULL,
  listed_markets INTEGER, closed INTEGER NOT NULL DEFAULT 0, prop_count INTEGER, market_count INTEGER,
  first_seen_at TEXT NOT NULL, last_ok_at TEXT, next_due_at TEXT,
  failures INTEGER NOT NULL DEFAULT 0, last_error TEXT
);
CREATE INDEX IF NOT EXISTS line_games_tip ON line_games(sport, tip_time);
CREATE TABLE IF NOT EXISTS line_markets (
  id INTEGER PRIMARY KEY, market_slug TEXT NOT NULL UNIQUE,
  event_slug TEXT NOT NULL REFERENCES line_games(event_slug), kind TEXT NOT NULL,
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

GAME_LINES = 'Game lines'       # stands in `player` for lines that belong to no player

# Polymarket market type -> (kind, stat). The order here is the order stats are shown in.
FOOTBALL_LINES = {'football_team_full_game_winner': ('moneyline', 'Moneyline'),
                  'football_team_full_game_spread': ('spread', 'Spread'),
                  'football_team_full_game_total': ('total', 'Total'),
                  'football_team_points_full_game_total': ('total', 'Team total')}
SOCCER_LINES = {'soccer_team_full_time_winner': ('moneyline', 'Result'),
                'soccer_team_full_game_spread': ('spread', 'Spread'),
                'soccer_team_full_game_total': ('total', 'Total goals'),
                'soccer_team_total_goals': ('total', 'Team goals')}
FOOTBALL_PROPS = {'football_player_passing_yards': 'Passing yards', 'football_player_passing_touchdowns': 'Passing TDs',
                  'football_player_passing_completions': 'Completions', 'football_player_passing_attempts': 'Pass attempts',
                  'football_player_interceptions_thrown': 'Interceptions', 'football_player_rushing_yards': 'Rushing yards',
                  'football_player_rushing_attempts': 'Rush attempts', 'football_player_receiving_yards': 'Receiving yards',
                  'football_player_receptions': 'Receptions', 'football_player_longest_reception': 'Longest reception',
                  'football_player_scrimmage_yards': 'Scrimmage yards', 'football_player_touchdowns': 'Touchdowns',
                  'football_player_first_touchdown': 'First touchdown',
                  'football_player_team_first_touchdown': 'Team’s first TD',
                  'football_player_fantasy_points_ppr': 'Fantasy points',
                  'football_player_most_passing_yards': 'Most passing yards'}
SOCCER_PROPS = {'soccer_player_goals': 'Goals', 'soccer_player_assists': 'Assists',
                'soccer_player_goals_plus_assists': 'Goals + assists', 'soccer_player_first_goal': 'First goal'}

# Leagues are recognised by the first part of a game's address, for example epl-ast-liv-2026-12-30.
# Polymarket lists about 25 smaller soccer leagues too, with nothing but the match result.
SPORTS = {
    'nfl': {'name': 'NFL', 'list': '/v2/leagues/nfl/events', 'ahead': timedelta(days=7),
            'leagues': {'nfl': 'NFL'}, 'lines': FOOTBALL_LINES, 'props': FOOTBALL_PROPS},
    'soccer': {'name': 'Soccer', 'list': '/v2/sports/soccer/events', 'ahead': timedelta(days=3),
               'leagues': {'epl': 'Premier League', 'lal': 'La Liga', 'sea': 'Serie A', 'bun': 'Bundesliga',
                           'lg1': 'Ligue 1', 'ucl': 'Champions League', 'uel': 'Europa League',
                           'uecl': 'Conference League', 'mls': 'MLS', 'lmx': 'Liga MX', 'fwc': 'World Cup'},
               'lines': SOCCER_LINES, 'props': SOCCER_PROPS},
}

SOON = timedelta(hours=3)             # every pass from this long before the start until the game is over
MIDDLE = timedelta(minutes=10)        # inside NEAR (24 h); the page calls a price old after 15 minutes
LIST_LIMIT = 1000                     # events read from one sport's list at most
WATCHED = ('yes_price', 'no_price', 'yes_tradable', 'no_tradable', 'status')


def stat_order(sport):
    settings = SPORTS[sport]
    return [stat for _, stat in settings['lines'].values()] + list(settings['props'].values())


def sports_db_path(cfg) -> Path:
    return Path(os.environ.get('PARLAYBOT_SPORTS_DB') or cfg.db_path.parent / 'lines_sports.db')


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.executescript(SCHEMA)
    return conn


def _team(side):
    team = side.get('team')
    return str(team.get('name') or '') if isinstance(team, dict) else ''


def _signed(value):
    return f'{value:+g}'.replace('-', '−') if value else '0'


def parse_market(sport, market):
    """One game line or player prop as a plain dict, or None when it is a market we do not keep."""
    if not isinstance(market, dict) or not market.get('slug'):
        return None
    settings = SPORTS[sport]
    market_type = str(market.get('sportsMarketType') or '').lower()
    if market_type in settings['lines']:
        kind, stat = settings['lines'][market_type]
    elif '_player_' in market_type:
        kind, stat = 'prop', (settings['props'].get(market_type)
                              or market_type.split('_player_')[-1].replace('_', ' ').capitalize())
    else:
        return None
    sides = [s for s in market.get('marketSides') or [] if isinstance(s, dict)]
    yes_side = next((s for s in sides if s.get('long') is True), {})
    no_side = next((s for s in sides if s.get('long') is False), {})
    title = str(market.get('title') or market.get('question') or market['slug'])
    yes_label, no_label = str(yes_side.get('description') or 'Yes'), str(no_side.get('description') or 'No')
    line = market.get('line')
    line = float(line) if isinstance(line, (int, float)) and not isinstance(line, bool) else None
    player = GAME_LINES
    if kind == 'prop':
        metadata = market.get('metadata') if isinstance(market.get('metadata'), dict) else {}
        subject = market.get('subject') if isinstance(market.get('subject'), dict) else {}
        player = str(metadata.get('playerName') or subject.get('displayName') or subject.get('name')
                     or ('No touchdown' if title.lower().startswith('no ') or '(no ' in title.lower() else 'Player not named'))
        if title == player:             # first-goal markets are titled with the name alone
            title = f'{player} {stat.lower()}'
    elif kind == 'spread':
        # Half of these titles describe the side you get by buying No, so say what Yes is instead.
        if line is not None and _team(yes_side) and _team(no_side):
            yes_label = f'{_team(yes_side)} {_signed(line)}'
            no_label = f'{_team(no_side)} {_signed(-line)}'
            title = f'{yes_label} or {no_label}'
    elif sport == 'soccer' and kind == 'moneyline':
        # Three separate yes/no markets: home win, draw, away win. Extra time does not count.
        title = f'{_team(yes_side)} win (90 min)' if _team(yes_side) else 'Draw (90 min)'
    bid = _price(market.get('bestBidQuote'))
    is_open = (market.get('status') in (None, '', 'MARKET_STATUS_OPEN')
               and not market.get('closed') and market.get('active') is not False)
    return {
        'market_slug': str(market['slug']), 'kind': kind, 'player': player, 'stat': stat, 'line': line, 'title': title,
        'yes_label': yes_label, 'no_label': no_label,
        'yes_price': _price(market.get('bestAskQuote')),
        # Buying the other side means selling into the best bid, so it costs 1 - bid.
        'no_price': None if bid is None else round(1 - bid, 4),
        'yes_tradable': int(yes_side.get('tradable') is not False),
        'no_tradable': int(no_side.get('tradable') is not False),
        'status': 'open' if is_open else 'closed',
    }


def save_games(conn, sport, events, now):
    """Insert or refresh the schedule rows of the leagues we follow; returns how many were listed."""
    leagues, saved = SPORTS[sport]['leagues'], 0
    for event in events:
        if not isinstance(event, dict):
            continue
        start, slug = _parse_time(event.get('startTime')), str(event.get('slug') or '')
        league = leagues.get(slug.split('-')[0])
        if start is None or league is None:
            continue
        counts = event.get('marketCounts') if isinstance(event.get('marketCounts'), dict) else {}
        conn.execute('''INSERT INTO line_games(event_slug,sport,league,title,tip_time,listed_markets,closed,first_seen_at)
                        VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(event_slug) DO UPDATE SET title=excluded.title,
                        tip_time=excluded.tip_time, listed_markets=excluded.listed_markets,
                        closed=MAX(closed, excluded.closed)''',
                     (slug, sport, league, str(event.get('title') or slug), stamp(start), counts.get('numMarkets'),
                      int(bool(event.get('closed') or event.get('ended'))), stamp(now)))
        saved += 1
    return saved


def due_games(conn, now):
    """Unfinished games of every sport whose turn it is, soonest start first."""
    due = []
    for sport, settings in SPORTS.items():
        due += [game for game in conn.execute('SELECT * FROM line_games WHERE sport=? AND closed=0 AND tip_time BETWEEN ? AND ?',
                                              (sport, stamp(now - AFTER_TIP), stamp(now + settings['ahead'])))
                if not game['next_due_at'] or _parse_time(game['next_due_at']) <= now + JITTER]
    return sorted(due, key=lambda game: (game['tip_time'], game['event_slug']))


def wait_after(start, now):
    return FAST if start <= now + SOON else MIDDLE if start <= now + NEAR else SLOW


def save_detail(conn, game, detail, now, pass_start):
    """Store one game's markets. Raises ValueError for a reply that should not be trusted."""
    if not isinstance(detail, dict) or not isinstance(detail.get('markets'), list):
        raise ValueError('reply has no markets list')
    slug, at = game['event_slug'], stamp(now)
    over = bool(detail.get('closed') or detail.get('ended'))
    offered = {}
    for market in detail['markets']:
        parsed = parse_market(game['sport'], market)
        if parsed:
            offered[parsed['market_slug']] = parsed
    known = {r['market_slug']: r for r in conn.execute('SELECT * FROM line_markets WHERE event_slug=?', (slug,))}
    if known and not offered and not over:
        raise ValueError('markets missing from the reply')
    written = 0
    for market in offered.values():
        old = known.get(market['market_slug'])
        prices = tuple(market[key] for key in WATCHED)
        if old is None:
            market_id = conn.execute('''INSERT INTO line_markets(market_slug,event_slug,kind,player,stat,line,title,yes_label,
                no_label,first_seen_at,first_yes,first_yes_at,last_seen_at,yes_price,no_price,yes_tradable,no_tradable,status)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (market['market_slug'], slug, market['kind'], market['player'], market['stat'], market['line'], market['title'],
                 market['yes_label'], market['no_label'], at, market['yes_price'],
                 at if market['yes_price'] is not None else None, at, *prices)).lastrowid
        else:
            market_id = old['id']
            conn.execute('''UPDATE line_markets SET last_seen_at=?,yes_price=?,no_price=?,yes_tradable=?,no_tradable=?,
                status=?, first_yes_at=CASE WHEN first_yes IS NULL AND ? IS NOT NULL THEN ? ELSE first_yes_at END,
                first_yes=COALESCE(first_yes,?) WHERE id=?''',
                (at, *prices, market['yes_price'], at, market['yes_price'], market_id))
        if old is None or any(old[key] != market[key] for key in WATCHED):
            conn.execute('INSERT OR REPLACE INTO line_snapshots VALUES (?,?,?,?,?,?,?)', (market_id, at, *prices))
            written += 1
    # A market that vanished from a good reply keeps its last price but is no longer on offer.
    gone_status = 'closed' if over else 'unlisted'
    for market_slug, old in known.items():
        if market_slug not in offered and old['status'] not in ('closed', gone_status):
            conn.execute('UPDATE line_markets SET status=? WHERE id=?', (gone_status, old['id']))
            conn.execute('INSERT OR REPLACE INTO line_snapshots VALUES (?,?,?,?,?,?,?)',
                         (old['id'], at, *(old[key] for key in WATCHED[:4]), gone_status))
            written += 1
    if over:
        conn.execute("UPDATE line_markets SET status='closed' WHERE event_slug=?", (slug,))
    start = _parse_time(detail.get('startTime')) or _parse_time(game['tip_time'])
    props = sum(market['kind'] == 'prop' for market in offered.values())
    # Counted from the start of the pass, so a long pass does not push a game past its next turn.
    conn.execute('''UPDATE line_games SET tip_time=?,closed=?,prop_count=?,market_count=?,last_ok_at=?,next_due_at=?,
                    failures=0,last_error=NULL WHERE event_slug=?''',
                 (stamp(start), int(over), props, len(offered), at, stamp(pass_start + wait_after(start, now)), slug))
    conn.execute('INSERT OR REPLACE INTO line_checks VALUES (?,?,?,NULL)', (slug, at, props))
    return len(offered), written


def _read_list(fetcher, path):
    events, offset = [], 0
    while offset < LIST_LIMIT:
        batch = _events_from(fetcher.get(path, {'limit': 100, 'offset': offset}))
        events += batch
        offset += 100
        if len(batch) < 100:
            break
    return events


def collect(pm, conn, now=None, sleep=time.sleep, clock=time.monotonic):
    """One pass over every sport. `now` fixes the time of every row, for tests."""
    started = clock()

    def current():
        return now or datetime.now(timezone.utc)

    result = {'skipped': None, 'requests': 0, 'games': 0, 'markets': 0, 'snapshots': 0, 'failed': []}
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
        for sport, settings in SPORTS.items():
            list_due = _parse_time(_meta(conn, f'{sport}_list_due_at'))
            if list_due and list_due > begin + JITTER:
                continue
            try:
                events = _read_list(fetcher, settings['list'])
                with conn:
                    save_games(conn, sport, events, current())
                    _set_meta(conn, **{f'{sport}_list_due_at': stamp(begin + SLOW), f'{sport}_list_ok_at': stamp(current()),
                                       f'{sport}_list_failures': 0})
            except RateLimited:
                raise
            except Exception as exc:      # the other sport and the games already known still go ahead
                conn.rollback()
                failures = int(_meta(conn, f'{sport}_list_failures') or 0) + 1
                with conn:
                    _set_meta(conn, **{f'{sport}_list_failures': failures,
                                       f'{sport}_list_due_at': stamp(begin + _backoff(failures))})
                result['failed'].append(f'{sport} game list: {_reason(exc)}')
        for game in due_games(conn, begin):
            if clock() - started > PASS_BUDGET:
                result['failed'].append('time budget reached; remaining games wait for the next pass')
                break
            try:
                reply = fetcher.get(f"/v1/events/slug/{game['event_slug']}")
                detail = reply.get('event', reply) if isinstance(reply, dict) else None
                with conn:
                    markets, written = save_detail(conn, game, detail, current(), begin)
                result['games'] += 1
                result['markets'] += markets
                result['snapshots'] += written
            except RateLimited:
                raise
            except Exception as exc:      # one bad game must not cost the others their update
                conn.rollback()
                failures = game['failures'] + 1
                with conn:
                    conn.execute('UPDATE line_games SET failures=?,last_error=?,next_due_at=? WHERE event_slug=?',
                                 (failures, _reason(exc), stamp(begin + _backoff(failures)), game['event_slug']))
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


def main():
    from .config import load_config
    cfg = load_config()
    # Empty credentials on purpose: this process cannot sign a request even by mistake.
    pm = PolymarketUS('', '', cfg.pm_api_base, cfg.pm_gateway_base)
    conn = connect(sports_db_path(cfg))
    try:
        result = collect(pm, conn)
    finally:
        conn.close()
    print(result)
    return 1 if result['failed'] and not result['games'] else 0


if __name__ == '__main__':
    sys.exit(main())
