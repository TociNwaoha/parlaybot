"""The /player page: one player's recent games as ranges, and who has clearly changed lately.

Everything comes from player_history.py (settled Polymarket lines), so a stat is "15 to 19", never an exact number.
"""
from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

from .dashboard_shell import esc
from .hit_count_rules import plain_name
from .player_history import player_histories
from .prop_board import STAT_NAMES, render_rows

SHORT = {'PTS': 'Points', 'REB': 'Rebounds', 'AST': 'Assists', 'PRA': 'Pts + Reb + Ast'}
LIMITS = ('<p class=ln-sub>Polymarket only tells us whether a player reached a number, so every stat is a range. A game is listed only when it had lines for the player: '
          'a missing game does not mean they sat out. Minutes, threes and past seasons are not available from this free source.</p>')


def player_url(name, stat=''):
    return '/player?' + urlencode({k: v for k, v in {'name': name, 'stat': stat}.items() if v})


def history_path(cfg):
    return Path(cfg.base_dir) / 'data' / 'light-purple' / 'light_purple.db'


def known_players(path):
    """Every player with saved lines, by name."""
    if not path.exists():
        return []
    try:
        conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=2)
        try:
            return sorted({name for name, in conn.execute('SELECT DISTINCT player FROM light_purple_props WHERE player IS NOT NULL')}, key=str.casefold)
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def span(value):
    """'15–19', '20+' or '?' for one game's range."""
    if value is None:
        return '?'
    low, high = value
    return f'{low}+' if high is None else str(low) if low == high else f'{low}–{high}'


def change(summary, stat):
    """'up' or 'down' when the two averages cannot overlap, 'same' when they can, None without enough games."""
    now, before = summary['last10'].get(stat), (summary['before_last10'] or {}).get(stat)
    if not now or not before or now['games'] < 5 or before['games'] < 5:
        return None
    if before['high'] is not None and now['low'] > before['high']:
        return 'up'
    if now['high'] is not None and now['high'] < before['low']:
        return 'down'
    return 'same'


def _average(value):
    if not value:
        return 'none saved'
    return f'about {value["about"]:g} <span class=dim>({value["low"]:g} ' + ('or more' if value['high'] is None else f'to {value["high"]:g}') + ')</span>'


WORDS = {'up': '▲ Clearly up', 'down': '▼ Clearly down', 'same': 'No clear change', None: 'Not enough games'}


def _compare(summary):
    out = ['<div class=form-cards>']
    for stat, name in SHORT.items():
        kind = change(summary, stat)
        out.append(f'<div class=card><h3>{esc(name)}</h3><b class="{kind if kind in ("up", "down") else "dim"}">{WORDS[kind]}</b>'
                   f'<p>Last 10: {_average(summary["last10"].get(stat))}</p><p>Before that: {_average((summary["before_last10"] or {}).get(stat))}</p></div>')
    return ''.join(out) + '</div><p class=ln-sub>“Clearly” means the two ranges do not overlap. Ten games is still a small sample.</p>'


def _where(game):
    opponent = game['opponent'] or 'unknown team'
    return opponent if game['home'] is None else ('vs ' if game['home'] else 'at ') + opponent


def _day(game):
    return date.fromisoformat(game['date']).strftime('%b %-d')


def _chart(games, stat):
    """One floating bar per game, oldest first, from the lowest to the highest possible value."""
    shown = [game for game in reversed(games) if game[stat]]
    if len(shown) < 2:
        return ''
    top = max(max(low + 3 if high is None else high for low, high in (g[stat] for g in shown)), 5)
    left, width, height = 34, 760, 200
    step = (width - left) / len(shown)
    y = lambda value: height - value / top * (height - 14)
    out = [f'<div class=chart><svg viewBox="0 0 {width} {height + 26}" data-chart role=img aria-label="{esc(SHORT[stat])} range in each of the last {len(shown)} games, oldest first. The table below has the same numbers.">']
    tick = 5 if top <= 25 else 10 if top <= 50 else 20
    for value in range(0, int(top) + 1, tick):
        out.append(f'<line x1={left} x2={width} y1={y(value):.1f} y2={y(value):.1f} class=grid /><text x={left - 8} y={y(value) + 4:.1f} text-anchor=end>{value}</text>')
    for i, game in enumerate(shown):
        low, high = game[stat]
        x, upper = left + i * step + step * .2, y(top if high is None else high)
        lower = max(y(low), upper + 4)
        tip = f'{_day(game)} {_where(game)}: {span(game[stat])} {SHORT[stat].lower()}'
        out.append(f'<rect class="range{" open" if high is None else ""}" x={x:.1f} y={upper:.1f} width={step * .6:.1f} height={lower - upper:.1f} rx=4 />'
                   f'<rect class=hit x={left + i * step:.1f} y=0 width={step:.1f} height={height} data-tip="{esc(tip)}"></rect>')
        if i in (0, len(shown) - 1):
            out.append(f'<text x={x + step * .3:.1f} y={height + 20} text-anchor={"middle" if i == 0 else "end"}>{esc(_day(game))}</text>')
    return ''.join(out) + '</svg></div>' + ('<p class=ln-sub>A faded bar means that number or more.</p>' if any(g[stat][1] is None for g in shown) else '')


def _search(names, name=''):
    return ('<form method=get action="/player" class=filters role=search><label>Player <input class=find name=name list=players value="' + esc(name)
            + '" placeholder="Darius Garland" autocomplete=off required></label><datalist id=players>' + ''.join(f'<option value="{esc(n)}">' for n in names)
            + '</datalist><button class=btn-primary type=submit>Show</button></form>')


def find(names, wanted):
    """The saved name for what was typed: an exact match first, then the only name that contains it."""
    key = plain_name(wanted)
    if not key:
        return None
    same = [n for n in names if plain_name(n) == key]
    part = {plain_name(n): n for n in names if key in plain_name(n)}
    return same[0] if same else next(iter(part.values())) if len(part) == 1 else None


def render_player(cfg, board, name='', stat=''):
    """(page heading, HTML). `board` is prop_board.gather_board()."""
    path = history_path(cfg)
    names = known_players(path)
    chosen = find(names, name)
    summary = player_histories([chosen], path).get(chosen) if chosen else None
    if not summary:
        note = ''
        if name:
            near = [n for n in names if plain_name(name) and plain_name(name) in plain_name(n)][:12]
            note = ('<div class=ln-note>More than one player matches. Pick one: ' + ', '.join(f'<a href="{esc(player_url(n))}">{esc(n)}</a>' for n in near) + '</div>'
                    if near else f'<div class=ln-note>No saved games for “{esc(name)}”.</div>')
        return 'Players', _search(names, name) + note + _tonight(board, path)
    stat = stat if stat in SHORT else 'PTS'
    about = ' · '.join(filter(None, [summary['team'], summary['position'], f'{summary["season_games"]} games with saved lines this season']))
    out = [f'<p class=intro>{esc(about)}</p>', _search(names), '<h2>Last 10 games against earlier this season</h2>', _compare(summary)]
    tonight = [r for r in board['rows'] if plain_name(r['player']) == plain_name(chosen)]
    if tonight:
        tonight.sort(key=lambda r: (list(STAT_NAMES).index(r['stat']), r['line']))
        out.append('<h2>Next game’s lines</h2>' + render_rows(tonight, one_player=True))
    else:
        out.append('<h2>Next game’s lines</h2><p>No open lines for this player right now.</p>')
    games = summary['games']
    out.append(f'<h2 id=games>Last {len(games)} games</h2><nav class=seg aria-label=Stat>' + ''.join(
        f'<a href="{esc(player_url(chosen, code))}#games"' + (' aria-current=true' if code == stat else '') + f'>{esc(label)}</a>' for code, label in SHORT.items()) + '</nav>' + _chart(games, stat))
    out.append('<div class=scroll><table><thead><tr><th>Date</th><th>Opponent</th>' + ''.join(f'<th>{esc(n)}</th>' for n in SHORT.values()) + '</tr></thead><tbody>'
               + ''.join(f'<tr><td class=keep>{esc(_day(g))}</td><td>{esc(_where(g))}</td>' + ''.join(f'<td class="num keep">{span(g[s])}</td>' for s in SHORT) + '</tr>' for g in games)
               + '</tbody></table></div>' + LIMITS)
    return chosen, ''.join(out)


def _tonight(board, path):
    """Players with a game coming up whose last ten games are clearly different from before."""
    players = list(dict.fromkeys(r['player'] for r in board['rows']))
    found = player_histories(players, path)
    rows = {'up': [], 'down': []}
    for player, summary in found.items():
        for stat in SHORT:
            kind = change(summary, stat)
            if kind in rows:
                now, before = summary['last10'][stat], summary['before_last10'][stat]
                rows[kind].append((abs(now['about'] - before['about']) / max(before['about'], 1), player, summary['team'], stat, now, before))
    out = []
    for kind, title in (('up', 'Clearly up lately'), ('down', 'Clearly down lately')):
        body = ''.join(f'<tr><td><a href="{esc(player_url(player, stat))}">{esc(player)}</a><br><span class=dim>{esc(team or "")}</span></td><td>{esc(SHORT[stat])}</td>'
                       f'<td class=num>about {before["about"]:g}</td><td class=num><b class={kind}>about {now["about"]:g}</b></td></tr>'
                       for _, player, team, stat, now, before in sorted(rows[kind], key=lambda r: (-r[0], r[1], r[3])))
        out.append(f'<h2>{title}</h2>' + (f'<div class=scroll><table><thead><tr><th>Player</th><th>Stat</th><th>Earlier this season</th><th>Last 10</th></tr></thead><tbody>{body}</tbody></table></div>'
                                          if body else f'<p>Nobody with a game coming up is clearly {kind}.</p>'))
    return ('<p>Players with a game coming up, comparing their last 10 games with the ones before. A change like this is usually in the price already.</p>'
            + ''.join(out) + LIMITS)
