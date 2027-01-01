"""The prop board: tonight's open NBA props beside how often each player cleared that same line lately.

Prices come from data/lines.db. Results come from settled Polymarket lines that the Light purple test
already saves, so the board needs no stats feed. Both files are opened read-only and no rule is applied.
"""
from __future__ import annotations

import json
import math
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from .dashboard_shell import esc
from .hit_count_rules import cleared, plain_name, stat_ranges
from .lines import ET, _parse_time, lines_db_path, stamp
from .lines_page import cents, when

STAT_CODES = {'Points': 'PTS', 'Rebounds': 'REB', 'Assists': 'AST', 'Pts + Reb + Ast': 'PRA'}
STAT_NAMES = {code: name for name, code in STAT_CODES.items()}
USUAL = (.55, .93)          # the price range the bot's own rules look at
PAGE = 50
ENOUGH = 8                  # known results needed in the last 10 games before a line is ranked
AHEAD = timedelta(hours=36)
_lock, _saved = threading.Lock(), {}


def _read(path):
    conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _history(path):
    """{plain player name: (team, [stat ranges of each finished game, newest first])}, kept until new results arrive."""
    conn = _read(path)
    try:
        key = (str(path), *conn.execute('SELECT (SELECT COUNT(*) FROM light_purple_props WHERE yes IS NOT NULL),'
                                        '(SELECT COUNT(*) FROM light_purple_games WHERE final=1)').fetchone())
        with _lock:
            if _saved.get('key') == key:
                return _saved['value']
            games = {}
            for row in conn.execute('SELECT g.start_time,p.game_slug,p.player,p.team,p.stat,p.line,p.yes FROM light_purple_props p '
                                    'JOIN light_purple_games g ON g.slug=p.game_slug WHERE g.final=1 AND p.yes IN (0,1) AND p.line IS NOT NULL'):
                games.setdefault((plain_name(row['player']), _parse_time(row['start_time']), row['game_slug']), (row['team'], []))[1].append(
                    (row['stat'], row['line'], row['yes']))
            value = {}
            for (name, start, _), (team, lines) in sorted(games.items(), key=lambda item: item[0], reverse=True):
                value.setdefault(name, (team, []))[1].append(stat_ranges(lines))
            _saved.update(key=key, value=value)
            return value
    finally:
        conn.close()


def _injuries(path, now):
    """{plain name: status} from the newest saved injury list, if it is from today or yesterday."""
    conn = _read(path)
    try:
        row = conn.execute('SELECT day,players FROM light_purple_reports ORDER BY day DESC LIMIT 1').fetchone()
    finally:
        conn.close()
    if not row or row['day'] < (now.astimezone(ET).date() - timedelta(days=1)).isoformat():
        return {}
    found, twice = {}, set()
    for name, team, _, status in json.loads(row['players']):
        key = plain_name(name)
        if team and key in found:
            twice.add(key)
        if team:
            found[key] = status
    return {key: status for key, status in found.items() if status and key not in twice}


def gather_board(cfg, now=None):
    """{'rows', 'games', 'checked', 'problem'}: every open prop with its recent results, best hit counts first."""
    now = now or datetime.now(timezone.utc)
    result = {'rows': [], 'games': [], 'checked': None, 'problem': None}
    lines_path = lines_db_path(cfg)
    history_path = Path(cfg.base_dir) / 'data' / 'light-purple' / 'light_purple.db'
    if not lines_path.exists():
        result['problem'] = 'No prices have been collected yet.'
        return result
    try:
        conn = _read(lines_path)
        try:
            markets = conn.execute(
                "SELECT m.*,g.title AS game,g.tip_time,g.last_ok_at FROM line_markets m JOIN line_games g ON g.event_slug=m.event_slug "
                "WHERE g.closed=0 AND m.status='open' AND m.yes_price IS NOT NULL AND g.tip_time BETWEEN ? AND ? ORDER BY g.tip_time,g.event_slug",
                (stamp(now), stamp(now + AHEAD))).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        result['problem'] = f'The saved prices could not be read ({type(exc).__name__}).'
        return result
    history, injuries = {}, {}
    try:
        if history_path.exists():
            history, injuries = _history(history_path), _injuries(history_path, now)
    except (sqlite3.Error, ValueError, TypeError) as exc:
        result['problem'] = f'Past results could not be read ({type(exc).__name__}), so only prices are shown.'
    if not history and not result['problem']:
        result['problem'] = 'No past results are saved yet, so only prices are shown.'
    games = {}
    for market in markets:
        stat = STAT_CODES.get(market['stat'])
        if stat is None or market['line'] is None:
            continue
        games.setdefault(market['event_slug'], {'slug': market['event_slug'], 'title': market['game'], 'tip': market['tip_time']})
        result['checked'] = max(result['checked'] or '', market['last_ok_at'] or '') or None
        name = plain_name(market['player'])
        team, played = history.get(name, (None, []))
        marks = [cleared(spans[stat], market['line']) if spans else None for spans in played]
        last10, last15 = marks[:10], marks[:15]
        result['rows'].append({
            'player': market['player'], 'team': team, 'game': market['game'], 'slug': market['event_slug'], 'tip': market['tip_time'],
            'stat': stat, 'line': market['line'], 'price': market['yes_price'], 'tradable': bool(market['yes_tradable']),
            'marks': last10, 'hits10': last10.count(True), 'known10': len(last10) - last10.count(None),
            'hits15': last15.count(True), 'known15': len(last15) - last15.count(None),
            'hits': marks.count(True), 'known': len(marks) - marks.count(None), 'status': injuries.get(name)})
    rate = lambda hits, known: hits / known if known else 0
    result['rows'].sort(key=lambda r: (r['known10'] < ENOUGH, -rate(r['hits10'], r['known10']), -rate(r['hits15'], r['known15']),
                                       r['price'], r['player'], r['line']))
    result['games'] = list(games.values())
    return result


def choose(rows, game='', stat='', price=''):
    low, high = (0, 1) if price == 'all' else USUAL
    return [r for r in rows if (not game or r['slug'] == game) and (not stat or r['stat'] == stat) and low - 1e-9 <= r['price'] <= high + 1e-9]


def _row(r, one_player=False):
    bars = ''.join(f'<i{" class=m" if mark is False else " class=u" if mark is None else ""}></i>' for mark in reversed(r['marks']))
    of = lambda hits, known: f'{hits} of {known}' if known else 'none saved'
    status = f' <span class="tag blow">{esc(r["status"])}</span>' if r['status'] else ''
    text = (f'<span class=hits role=img aria-label="Last 10 games, oldest first: cleared {of(r["hits10"], r["known10"])}">{bars}</span>' if r['marks'] else '')
    counts = (f'<span>last 10 <span class=num>{of(r["hits10"], r["known10"])}</span></span><span>last 15 <span class=num>{of(r["hits15"], r["known15"])}</span></span>'
              f'<span>season <span class=num>{of(r["hits"], r["known"])}</span></span>') if r['marks'] else '<span>No saved results for this player</span>'
    name = f'<a href="/player?{esc(urlencode({"name": r["player"], "stat": r["stat"]}))}">{esc(r["player"])}</a>' if r['marks'] else esc(r['player'])
    line = f'{math.ceil(r["line"])}+ {esc(STAT_NAMES[r["stat"]].lower())}'
    if one_player:
        name, line = line, ''
    url = '/lines?' + urlencode({'game': r['slug'], 'stat': STAT_NAMES[r['stat']]})
    return (f'<div class="legrow hitrow"><div class=who><b>{name}{status}</b><div class=sub>{esc((r["team"] + " · ") if r["team"] else "")}{esc(r["game"])}</div>'
            f'<div class=stats>{text}{counts}</div></div><a class=price href="{esc(url)}"><b>{cents(r["price"])}</b><span class=ln>{line}</span>'
            + ('' if r['tradable'] else '<span class=ln>can’t buy now</span>') + '</a></div>')


def render_rows(rows, one_player=False):
    return '<div class=board>' + ''.join(_row(r, one_player) for r in rows) + '</div>'


HOW_TO_READ = ('<p class=ln-sub>Each bar is one of the player’s last 10 games, newest on the right: green cleared this line, dark missed it, and faint is unknown. '
               'The price is what a Yes contract that pays $1 costs.</p>')
WARNING = ('<div class=ln-note>This is a lookup, not a list of picks. High hit counts are usually already in the price: buying every prop that hit '
           '9 of 10 and 13 of 15 came out slightly behind after fees on 2,623 props in December.</div>')


def render_board(data, game='', stat='', price='', page=1):
    options = lambda values, chosen: ''.join(f'<option value="{esc(k)}"{" selected" if k == chosen else ""}>{esc(v)}</option>' for k, v in values)
    out = [HOW_TO_READ, WARNING]
    if data['problem']:
        out.append(f'<div class=ln-note>{esc(data["problem"])}</div>')
    out.append('<form method=get action="/leg-board" class=filters data-auto aria-label="Prop filters">'
               '<label>Game <select name=game>' + options([('', 'All games')] + [(g['slug'], g['title']) for g in data['games']], game) + '</select></label>'
               '<label>Stat <select name=stat>' + options([('', 'All')] + list(STAT_NAMES.items()), stat) + '</select></label>'
               '<label>Price <select name=price>' + options([('', '55¢ to 93¢'), ('all', 'Any price')], price) + '</select></label>'
               '<button class=btn-primary type=submit>Apply</button></form>')
    rows = choose(data['rows'], game, stat, price)
    shown = rows[(page - 1) * PAGE:page * PAGE]
    if not shown:
        out.append('<div class=card>' + ('No props match these filters. <a href="/leg-board?price=all">Show every price</a>' if data['rows']
                                         else 'No props are open right now. Polymarket usually posts them the day before a game.') + '</div>')
        return ''.join(out)
    first = (page - 1) * PAGE + 1
    out.append(f'<p class=ln-sub>Showing {first}–{first + len(shown) - 1} of {len(rows)}, best recent hit counts first'
               + (f' · prices from {when(data["checked"])}' if data['checked'] else '') + '</p>' + render_rows(shown))
    link = lambda label, to: '<a href="/leg-board?' + esc(urlencode({k: v for k, v in {'game': game, 'stat': stat, 'price': price, 'page': to}.items() if v})) + f'">{label}</a>'
    if len(rows) > PAGE:
        out.append('<nav class="seg pages" aria-label="Pages">' + (link('Back', page - 1) if page > 1 else '') + (link('More', page + 1) if page * PAGE < len(rows) else '') + '</nav>')
    out.append('<p class=ln-sub>Results are this season only and cover points, rebounds, assists and their total. Minutes and past seasons are not available. Open a player’s name for the last 20 games.</p>')
    return ''.join(out)
