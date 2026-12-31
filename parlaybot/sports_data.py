"""Saved lines of every sport as plain dicts, for the /lines page. Reads only.

NBA comes from data/lines.db; NFL and soccer from data/lines_sports.db. When that second
file is missing, empty, locked or damaged, only NBA is offered and nothing is raised.
"""
from __future__ import annotations

import sqlite3
import unicodedata
from datetime import datetime, timedelta, timezone

from .lines import AFTER_TIP, ET, FAR, STATS, _parse_time, lines_db_path, stamp
from .sports_lines import SPORTS, sports_db_path, stat_order

STALE_LIST = timedelta(hours=2, minutes=10)     # the schedule is read hourly
NAMES = {'nba': 'NBA', **{code: settings['name'] for code, settings in SPORTS.items()}}


def _plain(text):
    """Lower case without accents: the same club can be 'Futbol' in one place and 'Fútbol' in another."""
    return ''.join(c for c in unicodedata.normalize('NFKD', text) if not unicodedata.combining(c)).casefold()


def _open(cfg, sport):
    path = lines_db_path(cfg) if sport == 'nba' else sports_db_path(cfg)
    if not path.exists():
        return None
    conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    return conn


def _window(sport, now):
    """Start of today (Eastern), or six hours back for games running past midnight, up to the look-ahead."""
    midnight = now.astimezone(ET).replace(hour=0, minute=0, second=0, microsecond=0)
    since = min(midnight.astimezone(timezone.utc), now - AFTER_TIP)
    return stamp(since), stamp(now + (FAR if sport == 'nba' else SPORTS[sport]['ahead']))


def available_sports(cfg, now=None):
    """[{'code': 'nba', 'name': 'NBA'}, ...]: NBA always, the others only while they have games with prices."""
    now = now or datetime.now(timezone.utc)
    found = ['nba']
    conn = None
    try:
        conn = _open(cfg, 'nfl')
        if conn:
            found += [sport for sport in SPORTS if conn.execute(
                'SELECT 1 FROM line_games WHERE sport=? AND market_count>0 AND tip_time BETWEEN ? AND ? LIMIT 1',
                (sport, *_window(sport, now))).fetchone()]
    except sqlite3.Error:
        found = ['nba']
    finally:
        if conn:
            conn.close()
    return [{'code': code, 'name': NAMES[code]} for code in found]


def load_sport(cfg, sport, event_slug='', stat='', now=None):
    """One sport's games, plus the markets of the chosen game.

    `stat` picks which markets get their price history ('all' for every one); an unknown
    stat falls back to the first the game has. Never raises for a database problem:
    'error' then holds the reason and the lists are empty.
    """
    now = now or datetime.now(timezone.utc)
    if sport not in NAMES:
        sport = 'nba'
    result = {'sport': sport, 'name': NAMES[sport], 'stat_order': list(STATS.values()) if sport == 'nba' else stat_order(sport),
              'list_ok_at': None, 'list_stale': True, 'games': [], 'game': None, 'stats': [], 'stat': '',
              'markets': [], 'hour_ago_at': None, 'error': None}
    conn = None
    try:
        conn = _open(cfg, sport)
        if conn:
            _fill(conn, result, event_slug, stat, now)
    except sqlite3.Error as exc:
        result.update(games=[], game=None, stats=[], stat='', markets=[], hour_ago_at=None, error=type(exc).__name__)
    finally:
        if conn:
            conn.close()
    return result


def _fill(conn, result, event_slug, stat, now):
    from .lines_page import game_state, hour_ago, price_at      # here, so the page can import this module
    sport = result['sport']
    row = conn.execute('SELECT value FROM line_meta WHERE key=?',
                       ('list_ok_at' if sport == 'nba' else f'{sport}_list_ok_at',)).fetchone()
    result['list_ok_at'] = _parse_time(row[0]) if row else None
    result['list_stale'] = result['list_ok_at'] is None or now - result['list_ok_at'] > STALE_LIST
    own = '' if sport == 'nba' else ' AND sport=?'
    for row in conn.execute(f'SELECT * FROM line_games WHERE tip_time BETWEEN ? AND ?{own} ORDER BY tip_time,event_slug',
                            (*_window(sport, now), *([sport] if own else []))):
        game = {'sport': sport, 'league': NAMES[sport], 'market_count': row['prop_count'], **dict(row)}
        game['state'], game['warning'] = game_state(row, now)
        game['stale'] = game['state'] == 'Out of date'
        result['games'].append(game)
    games = result['games']
    if not games:
        return
    game = (next((g for g in games if g['event_slug'] == event_slug), None)
            or next((g for g in games if g['market_count'] and not g['closed']
                     and _parse_time(g['tip_time']) >= now - AFTER_TIP), None) or games[0])
    result['game'] = game
    markets = [{'kind': 'prop', **dict(row), 'history': [], 'hour_ago_yes': None}
               for row in conn.execute('SELECT * FROM line_markets WHERE event_slug=?', (game['event_slug'],))]
    order = {name: index for index, name in enumerate(result['stat_order'])}
    place = lambda name: (order.get(name, len(order)), name)
    result['stats'] = sorted({market['stat'] for market in markets}, key=place)
    if markets:
        result['stat'] = stat if stat == 'all' or stat in result['stats'] else result['stats'][0]
    home = _plain(game['title'].split(' vs')[0])

    def position(market):
        # Game lines before players; a soccer result reads home, draw, away.
        side = 0
        if market['kind'] == 'moneyline':
            side = 0 if _plain(market['title']).startswith(home) else 1 if market['title'].startswith('Draw') else 2
        return (market['kind'] == 'prop', market['player'].casefold(), place(market['stat']), side,
                market['line'] or 0, market['title'])

    markets.sort(key=position)
    result['markets'] = markets
    result['hour_ago_at'] = baseline = hour_ago(conn, game['event_slug'], _parse_time(game['last_ok_at']))
    shown = {m['id']: m for m in markets if result['stat'] in ('all', m['stat'])}
    for market_id, at, price in conn.execute(
            'SELECT s.market_id,s.observed_at,s.yes_price FROM line_snapshots s JOIN line_markets m ON m.id=s.market_id '
            "WHERE m.event_slug=? AND (?='all' OR m.stat=?) ORDER BY s.market_id,s.observed_at",
            (game['event_slug'], result['stat'], result['stat'])):
        shown[market_id]['history'].append((_parse_time(at), price))
    if baseline:
        for market in shown.values():
            market['hour_ago_yes'] = price_at(market['history'], baseline)
