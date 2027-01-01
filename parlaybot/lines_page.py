"""The /lines page: saved prices and how they moved. NBA props come from data/lines.db;
other sports come from sports_data.py when that module and its data are there."""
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


def _row(market, history, earlier, end):
    status = market['status']
    # The player heads the group, so the row only needs the rest of the title.
    name = market['title'].removeprefix(market['player']).strip() or market['title']
    tag = {'open': '', 'closed': ' <span class=tag>Closed</span>'}.get(status, ' <span class=tag>Not listed now</span>')
    current = market['yes_price']
    first = market['yes_label'] if market['yes_label'] == 'Yes' else 'seen'     # team names are too long to repeat
    tone = lambda value: ' class=up' if '▲' in value else ' class=down' if '▼' in value else ''
    cell = lambda label, value: f'<div{tone(value)}><span class=ln-k>{label}</span><span class=num>{value}</span></div>'
    return (f'<div class=ln-row><div class=ln-name>{esc(name)}{tag}</div>'
            + _price_cell('Buy ' + market['yes_label'], current, market['yes_tradable'], status, f"{market['id']}y", main=True)
            + _price_cell('Buy ' + market['no_label'], market['no_price'], market['no_tradable'], status, f"{market['id']}n")
            + cell(f'First {esc(first)}', cents(market['first_yes']))
            + cell('Since first', move(current, market['first_yes']))
            + cell('Last hour', move(current, earlier))
            + f'<div><span class=ln-k>History</span>{sparkline(history, end)}</div></div>')


def _props(conn, game, wanted, now):
    markets = conn.execute('SELECT * FROM line_markets WHERE event_slug=?', (game['event_slug'],)).fetchall()
    if not markets:
        return '<div class=card>No player props are posted for this game yet.</div>'
    order = list(STATS.values())
    stats = sorted({m['stat'] for m in markets}, key=lambda s: _place(order, s))
    chosen = wanted if wanted == 'all' or wanted in stats else stats[0]
    shown = [m for m in markets if chosen in ('all', m['stat'])]
    histories = {}
    for row in conn.execute('SELECT s.market_id,s.observed_at,s.yes_price FROM line_snapshots s JOIN line_markets m '
                            'ON m.id=s.market_id WHERE m.event_slug=? ORDER BY s.market_id,s.observed_at',
                            (game['event_slug'],)):
        histories.setdefault(row[0], []).append((_parse_time(row[1]), row[2]))
    last_ok = _parse_time(game['last_ok_at'])
    baseline = hour_ago(conn, game['event_slug'], last_ok)
    out = [_stat_nav(stats, chosen, {'game': game['event_slug']}), PRICE_NOTE + 'Movement and history follow the Yes price.</p>']

    def row(market):
        history = histories.get(market['id'], [])
        return _row(market, history, price_at(history, baseline) if baseline else None, last_ok or now)
    return ''.join(out) + _groups(shown, order, row)


PRICE_NOTE = '<p class=ln-sub>Prices are what one contract that pays $1 costs to buy. '


def _place(order, stat):
    return order.index(stat) if stat in order else len(order), stat


def _stat_nav(stats, chosen, where):
    return ('<nav class="seg stats" aria-label="Stat">'
            + ''.join('<a href="/lines?' + esc(urlencode({**where, 'stat': value})) + '"'
                      + (' aria-current=true' if value == chosen else '') + f'>{esc(name)}</a>'
                      for value, name in [(s, s) for s in stats] + [('all', 'All')]) + '</nav>')


def _groups(markets, order, row):
    """One folding block per player, by name. Without `order`, groups and rows stay as given."""
    players = {}
    for market in markets:
        players.setdefault(market['player'], []).append(market)
    out = []
    for player in sorted(players, key=str.casefold) if order else players:
        rows = players[player]
        if order:
            rows = sorted(rows, key=lambda m: (_place(order, m['stat']), m['line'] or 0, m['title']))
        out.append(f'<details class=ln-player data-key="{esc(player)}" data-player="{esc(player)}" open><summary>{esc(player)}'
                   f'<small>{len(rows)} {"line" if len(rows) == 1 else "lines"}</small></summary>'
                   + (f'<p class=ln-recent><a href="/player?{esc(urlencode({"name": player}))}">Recent games</a></p>' if order else '')
                   + ''.join(row(m) for m in rows) + '</details>')
    out.append('<div class=card id=find-empty hidden>No player on this list matches your search.</div>')
    return ''.join(out)


def _rail(games, game, where, now):
    """Cards for every listed game; `where` is kept in each link."""
    out = ['<nav class=rail aria-label="Games">']
    for g in games:
        other = 'sport' in where
        number = g['market_count'] if other else g['prop_count']
        count = f"{number} {'lines' if other else 'props'}" if number else 'No lines yet' if other and g['last_ok_at'] else 'No props yet' if g['last_ok_at'] else 'Not checked yet'
        league = f'<span class=tag>{esc(g["league"])}</span>' if other and g['league'] != SPORT_NAMES.get(where['sport']) else ''
        out.append('<a class=game href="/lines?' + esc(urlencode({**where, 'game': g['event_slug']})) + '"'
                   + (' aria-current=true' if g is game else '') + f'><div class=meta><span>{when(g["tip_time"])}</span></div><b class=matchup>{esc(g["title"])}</b>'
                   f'<div class=foot><span>{(game_state(g, now)[0] + " · ") if g["last_ok_at"] else ""}{count}</span>{league}</div></a>')
    return ''.join(out) + '</nav>'


def _heading(game, start, now):
    label, warning = game_state(game, now)
    updated = f'Last updated {when(game["last_ok_at"])}' if game['last_ok_at'] else 'Not updated yet'
    return (f'<div class=sec-h><h2>{esc(game["title"])}</h2><span class=sub>{start} {when(game["tip_time"])} · {label} · {updated}</span></div>'
            + (f'<div class=ln-note>{esc(warning)}</div>' if warning else ''))


def render_lines(conn, game_slug='', stat='', now=None, sports=()):
    now = now or datetime.now(timezone.utc)
    if conn is None:
        return _open(sports=sports) + '<div class=card>No lines have been collected yet.</div></div>' + _tail()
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
        return _open(sports=sports) + ''.join(out) + '</div>' + _tail()
    game = (next((g for g in games if g['event_slug'] == game_slug), None)
            or next((g for g in games if g['prop_count'] and not g['closed'] and _parse_time(g['tip_time']) >= now - AFTER_TIP), None)
            or games[0])
    out.append(_rail(games, game, {'stat': stat} if stat else {}, now) + _heading(game, 'Tip-off', now))
    if game['last_ok_at']:
        out.append(_props(conn, game, stat, now))
    return _open(find=True, sports=sports) + ''.join(out) + '</div>' + _tail()


SPORT_NAMES = {'nba': 'NBA', 'nfl': 'NFL', 'soccer': 'Soccer'}


def _sport_row(market, end):
    """One line of another sport. Its sides can be team names, which a spread already spells out in the title."""
    if market['kind'] == 'spread' and market['line']:       # a level spread keeps the names: "Buy 0" says nothing
        market = {**market, 'yes_label': market['yes_label'].rsplit(' ', 1)[-1], 'no_label': market['no_label'].rsplit(' ', 1)[-1]}
    return _row(market, market['history'], market['hour_ago_yes'], end)


def render_sport(data, sports, now=None):
    """The page for a sport other than the NBA, from sports_data.load_sport()."""
    now = now or datetime.now(timezone.utc)
    sport, game = data['sport'], data['game']
    start = _open(find=bool(game), sports=sports, sport=sport)
    out = []
    if data['error']:
        out.append(f'<div class=ln-note>The saved {esc(data["name"])} lines could not be read ({esc(data["error"])}). '
                   'This page will try again in a minute.</div>')
    elif data['list_stale']:
        checked = data['list_ok_at']
        out.append('<div class=ln-note>The game schedule is out of date. '
                   + (f'It was last checked {when(checked)}.' if checked else 'It has not been checked yet.') + '</div>')
    if game:
        out.append(_rail(data['games'], game, {'sport': sport}, now) + _heading(game, 'Kickoff', now))
        if data['markets']:
            end = _parse_time(game['last_ok_at']) or now
            out.append(_stat_nav(data['stats'], data['stat'], {'sport': sport, 'game': game['event_slug']}))
            out.append(PRICE_NOTE + 'Movement and history follow the first price in each row.</p>')
            out.append(_groups([m for m in data['markets'] if data['stat'] in ('all', m['stat'])], None, lambda m: _sport_row(m, end)))
        elif game['last_ok_at']:
            out.append('<div class=card>No lines are posted for this game yet.</div>')
    elif not data['error']:
        out.append(f'<div class=card>No {esc(data["name"])} games are listed on Polymarket right now.</div>')
    return start + ''.join(out) + '</div>' + _tail()


def _open(find=False, sports=(), sport='nba'):
    box = '<input class=find id=find-player type=search placeholder="Find a player" aria-label="Find a player" autocomplete=off>' if find else ''
    links = ''.join(f'<a href="/lines{"" if s["code"] == "nba" else "?sport=" + esc(s["code"])}"' + (' aria-current=true' if s['code'] == sport else '')
                    + f'>{esc(s["name"])}</a>' for s in sports) if len(sports) > 1 else ''
    return (f'<div class=ln-top><h1>Lines</h1>{box}</div><div id=lines data-live data-sport={esc(sport)}>'
            + (f'<nav class="seg sports" aria-label="Sport">{links}</nav>' if links else ''))


def _tail():
    return '<div id=ln-offline class=ln-note hidden>This page could not refresh. It will try again in a minute.</div>'


def _other_sports(cfg):
    """(sports_data module or None, sports to offer). Any problem there leaves the NBA page as it was."""
    try:
        from . import sports_data
        return sports_data, sports_data.available_sports(cfg)
    except (ImportError, sqlite3.Error, OSError):
        return None, []


def lines_body(cfg, query):
    """HTML for the dashboard's /lines route; `query` is the parse_qs dictionary."""
    game, stat, sport = (query.get(name, [''])[0] for name in ('game', 'stat', 'sport'))
    module, sports = _other_sports(cfg)
    if sport != 'nba' and any(s['code'] == sport for s in sports):
        return render_sport(module.load_sport(cfg, sport, game, stat), sports)
    path = lines_db_path(cfg)
    if not path.exists():
        return render_lines(None, sports=sports)
    conn = None
    try:
        conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        return render_lines(conn, game, stat, sports=sports)
    except sqlite3.Error as exc:
        return (_open(sports=sports) + '<div class=ln-note>The saved lines could not be read '
                f'({type(exc).__name__}). This page will try again in a minute.</div></div>' + _tail())
    finally:
        if conn:
            conn.close()
