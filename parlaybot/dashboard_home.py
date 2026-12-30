"""The top of the home page: next game, price ticker, and a schedule fallback. Reads only data/lines.db."""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from urllib.parse import urlencode

from .dashboard_shell import BALL, SPORT, esc
from .lines import AFTER_TIP, ET, FAR, _parse_time, lines_db_path, stamp
from .lines_page import cents, game_state, move, when

TICKER_SIZE = 14
SMALLEST_MOVE = .01


def lines_url(slug, stat=''):
    return '/lines?' + urlencode({'game': slug, **({'stat': stat} if stat else {})})


def gather_home(cfg, now=None):
    """Listed games and the biggest price moves; empty when nothing has been recorded."""
    now, empty = now or datetime.now(timezone.utc), {'games': [], 'moves': []}
    path = lines_db_path(cfg)
    if not path.exists():
        return empty
    conn = None
    try:
        conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        games, current = [], []
        for row in conn.execute('SELECT * FROM line_games WHERE closed=0 AND tip_time BETWEEN ? AND ? ORDER BY tip_time,event_slug',
                                (stamp(now - AFTER_TIP), stamp(now + FAR))):
            state, warning = game_state(row, now)
            games.append({'slug': row['event_slug'], 'title': row['title'], 'tip': _parse_time(row['tip_time']),
                          'props': row['prop_count'], 'state': state})
            if row['last_ok_at'] and state in ('Upcoming', 'Started'):
                current.append(row['event_slug'])       # an out-of-date price must not look like news
        moves = []
        if current:
            moves = [dict(row) for row in conn.execute(
                'SELECT event_slug,player,stat,title,yes_price,first_yes FROM line_markets WHERE status=\'open\' '
                f'AND event_slug IN ({",".join("?" * len(current))}) AND ABS(yes_price-first_yes)>=? '
                'ORDER BY ABS(yes_price-first_yes) DESC,market_slug LIMIT ?', (*current, SMALLEST_MOVE - 1e-9, TICKER_SIZE))]
        return {'games': games, 'moves': moves}
    except sqlite3.Error:
        return empty
    finally:
        if conn:
            conn.close()


def next_game(home, schedule, now):
    """The soonest game that has not started, from Polymarket's list first, then the ESPN schedule."""
    for game in home.get('games', []):
        if game['tip'] > now:
            return game
    found = []
    for day in schedule.values():
        for game in day.get('games', []):
            tip = _parse_time(game.get('tip'))
            if tip and tip > now:
                found.append({'slug': None, 'title': f"{game['away']['short']} vs. {game['home']['short']}", 'tip': tip, 'props': None})
    return min(found, key=lambda game: game['tip'], default=None)


def team_name(text):
    """'LAL Lakers' reads better as 'Lakers' at this size."""
    return re.sub(r'^[A-Z]{2,3}\s+(?=\S)', '', text.strip())


def _court():
    planks = ''.join(f'<rect class=plank x=0 y={y} width=640 height=22 />' for y in range(0, 440, 44))
    line = lambda shape: shape.replace(' />', ' class=mk pathLength=1 />')
    marks = ''.join(map(line, (
        '<path d="M620 22V418H-20M620 22H-20" />', '<path d="M620 152H430V288H620" />',
        '<path d="M430 152A68 68 0 0 0 430 288" />', '<path d="M620 48H520A200 200 0 0 0 520 392H620" />',
        '<path d="M-20 140A80 80 0 0 1 -20 300" />', '<path d="M590 194V246" />')))
    return ('<svg class=court viewBox="0 0 640 440" preserveAspectRatio="xMaxYMid slice" aria-hidden=true>' + planks
            + '<rect class=paint x=430 y=152 width=190 height=136 />' + marks
            + '<path class=trail d="M70 330C150 60 420 20 556 230"/><circle class=hoop cx=570 cy=220 r=17 /><circle class=ring cx=570 cy=220 r=17 />'
            + f'<ellipse class=shade rx=13 ry=7 /><g class=ball><g>{BALL}</g></g></svg>')


def render_hero(home, schedule, now):
    game = next_game(home, schedule, now)
    if game is None:
        copy = (f'<p class=when>{esc(SPORT["name"])}</p><h1>No games listed yet</h1>'
                '<p class=when style="margin-top:18px">The next tip-off appears here when Polymarket lists it.</p>')
    else:
        away, split, home_team = game['title'].partition(' vs. ')
        name = (f'<span>{esc(team_name(away))}</span><small>against</small><span>{esc(team_name(home_team))}</span>'
                if split else f'<span>{esc(game["title"])}</span>')
        cells = ''.join(f'<div><b data-u={unit}>--</b><span>{label}</span></div>'
                        for unit, label in (('d', 'days'), ('h', 'hours'), ('m', 'min'), ('s', 'sec')))
        props = game.get('props')
        if game['slug']:
            action = f'<a class=btn-primary href="{esc(lines_url(game["slug"]))}">View lines</a>'
            note = f'{props} player props posted' if props else 'No player props posted yet'
        else:
            action, note = '<a class=btn-primary href="/lines">View lines</a>', ''
        copy = (f'<p class=when>Next {esc(SPORT["league"])} tip-off · {when(game["tip"])}</p><h1>{name}</h1>'
                f'<div class=clock data-countdown="{stamp(game["tip"])}" aria-hidden=true hidden>{cells}</div>'
                f'<div class=hero-links>{action}<span>{esc(note)}</span></div>')
    return copy


def render_ticker(home):
    if len(home.get('moves', [])) < 4:      # too few to fill the strip
        return ''
    items = []
    for row in home['moves']:
        up = row['yes_price'] > row['first_yes']
        rest = row['title'].removeprefix(row['player']).strip() or row['title']
        items.append(f'<li><a href="{esc(lines_url(row["event_slug"], row["stat"]))}"><b>{esc(row["player"])}</b>{esc(rest)} '
                     f'<b class=num>{cents(row["yes_price"])}</b><span class="num {"up" if up else "down"}">'
                     f'{move(row["yes_price"], row["first_yes"])}</span></a></li>')
    row = ''.join(items)
    copy = row.replace('<a ', '<a tabindex=-1 ')
    return ('<strong>Biggest moves since first seen</strong>'
            f'<div class=tick-view><div class=tick-run style="--dur:{len(items) * 5}s"><ul>{row}</ul><ul aria-hidden=true>{copy}</ul></div></div>'
            '<button class=tick-stop type=button>Pause</button>')


def render_top(home, schedule, now):
    ticker = render_ticker(home)
    return (f'<section class=hero><div class=hero-copy id=hero data-live>{render_hero(home, schedule, now)}</div>{_court()}</section>'
            f'<div class=ticker id=ticker data-live{"" if ticker else " hidden"}>{ticker}</div>')


def games_on(home, day):
    """Polymarket's games on one Eastern date, for when ESPN has no schedule to give."""
    return [game for game in home.get('games', []) if game['tip'].astimezone(ET).date().isoformat() == day]


def render_market_game(game, day, hidden):
    props = f"{game['props']} props posted" if game['props'] else 'No props posted yet'
    tip = game['tip'].astimezone(ET).strftime('%-I:%M %p ET')
    title = '<br>'.join(esc(part) for part in game['title'].split(' vs. '))
    return (f'<a class=game data-date="{esc(day)}" href="{esc(lines_url(game["slug"]))}"{" hidden" if hidden else ""}>'
            f'<div class=meta><span>{tip}</span><span>{esc(game["state"])}</span></div><b class=matchup>{title}</b>'
            f'<div class=foot><span class={"props-ok" if game["props"] else "props-wait"}>{props}</span></div></a>')
