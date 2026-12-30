"""The /lines page: saved player-prop prices and how they moved. Reads only data/lines.db."""
from __future__ import annotations

import html
import sqlite3
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from .lines import AFTER_TIP, ET, FAR, NEAR, STATS, _parse_time, lines_db_path, quiet_until, stamp

STALE_NEAR = timedelta(minutes=15)
STALE_QUIET = timedelta(minutes=35)     # covers a quiet window plus the pass after it
STALE_FAR = timedelta(hours=2, minutes=10)
BASELINE_GAP = timedelta(minutes=30)    # how old a check may be and still stand for "an hour ago"


def esc(value):
    return html.escape(str(value), quote=True)


def when(value, day=True):
    value = value if isinstance(value, datetime) else _parse_time(value)
    if value is None:
        return 'unknown'
    return value.astimezone(ET).strftime('%a %b %-d, %-I:%M %p ET' if day else '%-I:%M %p ET')


def cents(value):
    return '—' if value is None else f'{value * 100:.1f}'.removesuffix('.0') + '¢'


def move(current, earlier):
    """Difference in cents as text; a dash whenever either end is unknown."""
    if current is None or earlier is None:
        return '—'
    change = round((current - earlier) * 100, 1)
    if not change:
        return '0¢'
    return ('▲ +' if change > 0 else '▼ −') + f'{abs(change):.1f}'.removesuffix('.0') + '¢'


def price_at(history, moment):
    """Yes price in force at `moment`, from (time, price) rows in time order."""
    found = None
    for at, price in history:
        if at > moment:
            break
        found = price
    return found


def hour_ago(conn, event_slug, last_ok):
    """The check that stands for one hour before the last update, or None if there was none near it."""
    if last_ok is None:
        return None
    target = last_ok - timedelta(hours=1)
    row = conn.execute('SELECT MAX(observed_at) FROM line_checks WHERE event_slug=? AND error IS NULL '
                       'AND observed_at BETWEEN ? AND ?',
                       (event_slug, stamp(target - BASELINE_GAP), stamp(target + timedelta(minutes=2)))).fetchone()
    return _parse_time(row[0])


def sparkline(history, end):
    """Stepped line of the Yes price; gaps where no price was offered."""
    prices = [p for _, p in history if p is not None]
    if not prices:
        return '<span class=ln-off>—</span>'
    low, high = min(prices), max(prices)
    middle, span = (low + high) / 2, max(high - low, .04)
    start = history[0][0]
    if end <= start:        # a single check so far: draw it as a flat line
        end = start + timedelta(seconds=1)
    total = (end - start).total_seconds()
    path, drawing = [], False
    for index, (at, price) in enumerate(history):
        if price is None:
            drawing = False
            continue
        left = 130 * (at - start).total_seconds() / total
        until = history[index + 1][0] if index + 1 < len(history) else end
        right = max(130 * (until - start).total_seconds() / total, left)
        y = 15 - 24 * (price - middle) / span
        path.append(f"{'L' if drawing else 'M'}{left:.1f} {y:.1f}H{right:.1f}")
        drawing = True
    # Shade under the line only when it has no gaps; a gap has no price to shade.
    area = f'<path class=fill d="{"".join(path)}V30H0Z"/>' if all(p is not None for _, p in history) else ''
    label = f'Yes price since {when(start)}: low {cents(low)}, high {cents(high)}'
    return (f'<svg class=ln-spark viewBox="0 0 130 30" preserveAspectRatio=none role=img aria-label="{esc(label)}">'
            f'<title>{esc(label)}</title>{area}<path d="{"".join(path)}"/></svg>')


def game_state(game, now):
    """(short label, warning or None) for one game."""
    tip, last_ok = _parse_time(game['tip_time']), _parse_time(game['last_ok_at'])
    if game['closed']:
        return 'Closed', 'This game’s markets have closed. These are the last prices seen.'
    if tip < now - AFTER_TIP:
        return 'Ended', 'This game is over and no longer updating. These are the last prices seen.'
    if last_ok is None:
        return 'Waiting', 'Prices for this game have not been collected yet.'
    quiet = quiet_until(now) or quiet_until(now - timedelta(minutes=5))
    limit = STALE_FAR if tip > now + NEAR else STALE_QUIET if quiet else STALE_NEAR
    if now - last_ok > limit:
        return 'Out of date', f'These prices are out of date. The last good update was {when(last_ok)}.'
    if quiet_until(now):
        return ('Started' if tip <= now else 'Upcoming'), f'Updates are paused until {when(quiet_until(now), day=False)}.'
    return ('Started' if tip <= now else 'Upcoming'), None


def _price_cell(label, price, tradable, status, key, main=False):
    """`key` lets the page notice a changed price; `main` adds the bar for the Yes side."""
    blocked = price is not None and not tradable and status == 'open'
    bar = f'<span class=ln-bar><i style="width:{price * 100:.0f}%"></i></span>' if main and price is not None and not blocked and status == 'open' else ''
    return (f'<div{" class=ln-main" if main else ""}><span class=ln-k>{esc(label)}</span>'
            f'<span class="num{" ln-off" if blocked or status != "open" else ""}" data-price="{esc(key)}">{cents(price)}</span>'
            + ('<span class=ln-k>can’t buy now</span>' if blocked else '') + bar + '</div>')


def _row(market, history, baseline, end):
    status = market['status']
    # The player heads the group, so the row only needs the rest of the title.
    name = market['title'].removeprefix(market['player']).strip() or market['title']
    tag = {'open': '', 'closed': ' <span class=tag>Closed</span>'}.get(status, ' <span class=tag>Not listed now</span>')
    current = market['yes_price']
    earlier = price_at(history, baseline) if baseline else None
    tone = lambda value: ' class=up' if '▲' in value else ' class=down' if '▼' in value else ''
    cell = lambda label, value: f'<div{tone(value)}><span class=ln-k>{label}</span><span class=num>{value}</span></div>'
    return (f'<div class=ln-row><div class=ln-name>{esc(name)}{tag}</div>'
            + _price_cell('Buy ' + market['yes_label'], current, market['yes_tradable'], status, f"{market['id']}y", main=True)
            + _price_cell('Buy ' + market['no_label'], market['no_price'], market['no_tradable'], status, f"{market['id']}n")
            + cell(f'First {esc(market["yes_label"])}', cents(market['first_yes']))
            + cell('Since first', move(current, market['first_yes']))
            + cell('Last hour', move(current, earlier))
            + f'<div><span class=ln-k>History</span>{sparkline(history, end)}</div></div>')


def _props(conn, game, wanted, now):
    markets = conn.execute('SELECT * FROM line_markets WHERE event_slug=?', (game['event_slug'],)).fetchall()
    if not markets:
        return '<div class=card>No player props are posted for this game yet.</div>'
    order = list(STATS.values())
    stats = sorted({m['stat'] for m in markets}, key=lambda s: (order.index(s) if s in order else len(order), s))
    chosen = wanted if wanted == 'all' or wanted in stats else stats[0]
    links = ''.join('<a href="/lines?' + esc(urlencode({'game': game['event_slug'], 'stat': value})) + '"'
                    + (' aria-current=true' if value == chosen else '') + f'>{esc(name)}</a>'
                    for value, name in [(s, s) for s in stats] + [('all', 'All')])
    shown = [m for m in markets if chosen in ('all', m['stat'])]
    histories = {}
    for row in conn.execute('SELECT s.market_id,s.observed_at,s.yes_price FROM line_snapshots s JOIN line_markets m '
                            'ON m.id=s.market_id WHERE m.event_slug=? ORDER BY s.market_id,s.observed_at',
                            (game['event_slug'],)):
        histories.setdefault(row[0], []).append((_parse_time(row[1]), row[2]))
    last_ok = _parse_time(game['last_ok_at'])
    baseline = hour_ago(conn, game['event_slug'], last_ok)
    players = {}
    for market in shown:
        players.setdefault(market['player'], []).append(market)
    out = [f'<nav class=seg aria-label="Stat">{links}</nav>',
           '<p class=ln-sub>Prices are what one contract that pays $1 costs to buy. Movement and history follow the Yes price.</p>']
    for player in sorted(players, key=str.casefold):
        rows = sorted(players[player], key=lambda m: (order.index(m['stat']) if m['stat'] in order else len(order),
                                                      m['stat'], m['line'] or 0, m['title']))
        out.append(f'<details class=ln-player data-key="{esc(player)}" data-player="{esc(player)}" open><summary>{esc(player)}'
                   f'<small>{len(rows)} {"line" if len(rows) == 1 else "lines"}</small></summary>'
                   + ''.join(_row(m, histories.get(m['id'], []), baseline, last_ok or now) for m in rows) + '</details>')
    out.append('<div class=card id=find-empty hidden>No player on this list matches your search.</div>')
    return ''.join(out)


def render_lines(conn, game_slug='', stat='', now=None):
    now = now or datetime.now(timezone.utc)
    if conn is None:
        return _open() + '<div class=card>No lines have been collected yet.</div></div>' + _tail()
    midnight = now.astimezone(ET).replace(hour=0, minute=0, second=0, microsecond=0)
    # Late games run past midnight Eastern, so the day's start alone would drop them mid-game.
    since = min(midnight.astimezone(timezone.utc), now - AFTER_TIP)
    games = conn.execute('SELECT * FROM line_games WHERE tip_time BETWEEN ? AND ? ORDER BY tip_time,event_slug',
                         (stamp(since), stamp(now + FAR))).fetchall()
    row = conn.execute("SELECT value FROM line_meta WHERE key='list_ok_at'").fetchone()
    checked = _parse_time(row[0]) if row else None
    out = []
    if checked is None or now - checked > STALE_FAR:
        out.append('<div class=ln-note>The game schedule is out of date. '
                   + (f'It was last checked {when(checked)}.' if checked else 'It has not been checked yet.') + '</div>')
    if not games:
        out.append('<div class=card>No NBA games are listed on Polymarket for the next three days.</div>')
        return _open() + ''.join(out) + '</div>' + _tail()
    game = (next((g for g in games if g['event_slug'] == game_slug), None)
            or next((g for g in games if g['prop_count'] and not g['closed'] and _parse_time(g['tip_time']) >= now - AFTER_TIP), None)
            or games[0])
    out.append('<nav class=rail aria-label="Games">')
    for g in games:
        count = f"{g['prop_count']} props" if g['prop_count'] else 'No props yet' if g['last_ok_at'] else 'Not checked yet'
        out.append('<a class=game href="/lines?' + esc(urlencode({'game': g['event_slug'], **({'stat': stat} if stat else {})})) + '"'
                   + (' aria-current=true' if g is game else '') + f'><div class=meta><span>{when(g["tip_time"])}</span></div><b class=matchup>{esc(g["title"])}</b>'
                   f'<div class=foot><span>{(game_state(g, now)[0] + ' · ') if g['last_ok_at'] else ''}{count}</span></div></a>')
    label, warning = game_state(game, now)
    updated = f'Last updated {when(game["last_ok_at"])}' if game['last_ok_at'] else 'Not updated yet'
    out.append(f'</nav><div class=sec-h><h2>{esc(game["title"])}</h2><span class=sub>Tip-off {when(game["tip_time"])} · '
               f'{label} · {updated}</span></div>')
    if warning:
        out.append(f'<div class=ln-note>{esc(warning)}</div>')
    if game['last_ok_at']:
        out.append(_props(conn, game, stat, now))
    return _open(find=True) + ''.join(out) + '</div>' + _tail()


def _open(find=False):
    box = '<input class=find id=find-player type=search placeholder="Find a player" aria-label="Find a player" autocomplete=off>' if find else ''
    return f'<div class=ln-top><h1>Lines</h1>{box}</div><div id=lines data-live>'


def _tail():
    return '<div id=ln-offline class=ln-note hidden>This page could not refresh. It will try again in a minute.</div>'


def lines_body(cfg, query):
    """HTML for the dashboard's /lines route; `query` is the parse_qs dictionary."""
    path = lines_db_path(cfg)
    if not path.exists():
        return render_lines(None)
    conn = None
    try:
        conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        return render_lines(conn, query.get('game', [''])[0], query.get('stat', [''])[0])
    except sqlite3.Error as exc:
        return (_open() + '<div class=ln-note>The saved lines could not be read '
                f'({type(exc).__name__}). This page will try again in a minute.</div></div>' + _tail())
    finally:
        if conn:
            conn.close()
