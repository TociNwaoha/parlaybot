"""The Strategies pages: what each strategy does in plain words, its picks for the day, and the button that makes more.

`render_pick` draws one parlay from pick_engine.py. The Today and Parlays pages use it too.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

from .daily_picks import DAILY, EARLY, EVENING, EXTRA, MOST_A_DAY, ON_PAPER, PER_CLICK, STAKE, STAT_WORDS, day_bounds, last_run
from .dashboard_shell import esc
from .light_purple_rules import ET
from .links import event_url
from .pick_engine import ENGINE_VERSION
from .strategy_phase1 import strategies

FEW = 30                                # below this many results, counts are shown instead of percentages
NAMES = {'A': 'Same-game parlay', 'B': 'Game winners', 'C': 'Prop parlay'}
SHORT = {'A': '{legs} picks from one NBA game that all have to come true, with at least one star player in it.',
         'B': '{legs} teams to win, each from a different game. No player props.',
         'C': '{legs} player props from any of the night’s games, all on the safer side.'}
LONG = {'A': 'Everything comes from one game, so you only need to watch one. It always has at least one of a team’s two top scorers, and it can include the team to win.',
        'B': 'The simplest one. It only looks at who wins, and it makes one parlay a day.',
        'C': 'Every pick in it costs {low} or more, which means it is expected to happen most of the time. It can mix games, with at most {per_game} picks from the same one.'}
SHORT_STATS = {'PRA': 'pts + reb + ast'}
# December 1 to 30 at the prices of those days: picks, won, lost, average for $10 and its 95% range. Run once, after the
# settings were fixed on earlier games: docs/research/pick-engine-v1.md
PAST = {'A': (135, 85, 38, .96, -.39, 2.21), 'B': (27, 14, 13, -1.11, -4.30, 2.14), 'C': (81, 39, 35, -.31, -2.18, 1.57)}
PASSED_EDGE = {'A': 2, 'B': 0, 'C': 8}          # how many of those beat their cost by the strategy's min_edge
clock_words = lambda t: datetime.combine(datetime(2000, 1, 1), t).strftime('%-I:%M %p ET')


def cents(value):
    value *= 100
    return f'{value:.0f}¢' if abs(value - round(value)) < .4 else f'{value:.1f}¢'


def dollars(value, sign=False):
    return ('−' if value < 0 else '+' if sign else '') + f'${abs(value):,.2f}'


def _when(value):
    return datetime.fromisoformat(str(value)).astimezone(ET)


def _stamp(value):
    return _when(value).strftime('%b %-d, %-I:%M %p ET')


def _legs_words(s):
    words = ('zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight')
    return f'{words[s.min_legs].capitalize()} to {words[s.max_legs]}'


def short(s):
    return SHORT[s.code].format(legs=_legs_words(s))


# ---------------------------------------------------------------- one parlay
def _facts(leg):
    try:
        snapshot = json.loads(leg.get('filter_snapshot') or '{}')
    except ValueError:
        return {}
    return snapshot if isinstance(snapshot, dict) else {}


def _result(leg):
    """(word, css class) once the leg is settled."""
    value = leg.get('settlement')
    if value is None:
        return None
    value = value if leg.get('side') == 'SIDE_BUY' else 1 - value
    return ('Hit', 'good') if value >= .999 else ('Missed', 'bad') if value <= .001 else (f'Pays {value:.0%}', 'part')


def _status(p, now):
    """(words, pill class) for the whole parlay."""
    if p.get('status') == 'SETTLED':
        profit = p.get('pnl_usd') or 0
        return {'WON': (f'Won {dollars(profit, True)}', 'won'), 'LOST': (f'Lost {dollars(abs(profit))}', 'lost')}.get(
            p.get('outcome'), (f'Partly paid {dollars(profit, True)}', 'rej'))
    if _when(p['tip_time']) > now:
        return 'Not started', 'watch'
    done = sum(leg.get('settlement') is not None for leg in p['legs'])
    return (f'{done} of {len(p["legs"])} in' if done else 'Playing'), 'await'


def render_pick(p, now=None, heading='h3', scores=None):
    now, code = now or datetime.now(timezone.utc), p.get('strategy') or ''
    words, tone = _status(p, now)
    made, tip = _when(p['created_at']), _when(p['tip_time'])
    cost, chance = p.get('needs_to_hit') or 0, p.get('model_p_joint') or 0
    average = STAKE * (chance / cost - 1) if cost else 0
    games = ','.join(sorted({str(leg['event_slug']) for leg in p['legs'] if leg.get('event_slug')}))
    bucket = 'settled' if p.get('status') == 'SETTLED' else 'placed'
    out = [f'<article class="parlay pick" data-card data-strategy="{esc(code)}" data-status="{bucket}" data-games="{esc(games)}"><div class=p-head><div class=p-title>'
           f'<div class=strat>{esc(NAMES.get(code, code))} · {"generated" if p.get("variant") == EXTRA else "daily pick"}</div>'
           f'<{heading}>{esc(p.get("game_label") or "Parlay")}</{heading}></div><span class="pill {tone}">{esc(words)}</span></div>'
           f'<div class=picked>Picked <time datetime="{esc(p["created_at"])}">{esc(made.strftime("%a, %b %-d, %-I:%M %p ET"))}</time> · '
           f'{"first game" if len({leg.get("event_slug") for leg in p["legs"]}) > 1 else "game"} {esc(tip.strftime("%a %-I:%M %p ET"))}</div><div class=p-odds>']
    for label, value, note in ((f'${STAKE:.0f} pays', dollars(STAKE / cost) if cost else '—', ''), ('Has to hit', f'{cost:.1%}', 'to break even, fee included'),
                               ('Chance', f'{chance:.1%}', 'our best guess'), ('On average', dollars(average, True), f'for every ${STAKE:.0f}')):
        out.append(f'<div><div class=k>{esc(label)}</div><div class=v>{esc(value)}</div>' + (f'<div class=k>{esc(note)}</div>' if note else '') + '</div>')
    out.append('</div><ul class=legs>')
    for leg in p['legs']:
        stat, line, result = leg.get('stat'), leg.get('line'), _result(leg)
        name = leg.get('player') or leg.get('team') or leg.get('title') or ''
        want = f'{-int(-line // 1)}+' if isinstance(line, (int, float)) else 'To win'
        url, game = event_url(leg.get('event_slug')), (_facts(leg).get('candidate') or {}).get('game')
        about = ' · '.join(filter(None, [leg.get('team') if leg.get('player') else None, game if p.get('strategy') != 'A' else None]))
        score = (scores or {}).get(leg.get('event_slug')) if not leg.get('player') else None
        out.append(f'<li class=leg><span class=av aria-hidden=true>{esc("".join(word[0] for word in name.split()[:2]).upper())}</span><div class=who><b>{esc(name)}</b>'
                   + (f'<span>{esc(about)}</span>' if about else '')
                   + f'<span class=because>{esc(score or leg.get("why") or "")}</span></div><div class=line><b>{esc(want)}</b><span>{esc(SHORT_STATS.get(stat) or STAT_WORDS.get(stat, stat or ""))}</span>'
                   + (f'<span class="res {result[1]}">{esc(result[0])}</span>' if result else f'<span>{esc(cents(leg.get("market_price") or 0))}'
                      + (f' · <a href="{esc(url)}" rel="noopener noreferrer">Polymarket</a>' if url else '') + '</span>') + '</div></li>')
    out.append(f'</ul><details class=why data-key="why-{esc(p.get("id"))}"><summary>How the chance was worked out</summary><div class=council>')
    checked = None
    for leg in p['legs']:
        facts = _facts(leg)
        checked = checked or facts.get('injuries')
        if 'own' in facts and leg.get('model_p') is not None:
            out.append(f'<div class=voice><b>{leg["model_p"]:.0%}</b><p>{esc(leg.get("title"))}. Past games say {facts["own"]:.0%}, the market says {facts["market_says"]:.0%}.</p></div>')
    out.append(f'<p class=dim>{esc(p.get("rationale") or "")}' + (f' Injuries checked on the list saved {esc(_stamp(checked))}.' if checked else '') + '</p></div></details></article>')
    return ''.join(out)


# ---------------------------------------------------------------- reading
def _rows(conn, query, args=()):
    try:
        return [dict(row) for row in conn.execute(query, args)] if conn else []
    except sqlite3.Error:
        return []


def picks(conn, code, since):
    """This engine's parlays for games from `since` on, with their legs, in the order they were made."""
    found = _rows(conn, 'SELECT * FROM parlays WHERE strategy=? AND spec_version=? AND tip_time>=? ORDER BY id', (code, ENGINE_VERSION, since))
    for p in found:
        p['legs'] = _rows(conn, 'SELECT * FROM legs WHERE parlay_id=? ORDER BY idx', (p['id'],))
    return found


def record(conn, code, variant=None, old=False):
    """Finished and open picks: {'done','won','lost','open','profit','bet','last'}."""
    query = ("SELECT COUNT(outcome) done,COALESCE(SUM(outcome='WON'),0) won,COALESCE(SUM(outcome='LOST'),0) lost,COUNT(*)-COUNT(outcome) open,"
             "COALESCE(SUM(pnl_usd),0) profit,COALESCE(SUM(CASE WHEN outcome IS NOT NULL THEN cost_usd END),0) bet,MAX(created_at) last,COUNT(*) made FROM parlays WHERE mode!='test' AND strategy=? AND "
             + ('COALESCE(spec_version,0)<?' if old else 'spec_version=?') + (' AND variant=?' if variant else ''))
    rows = _rows(conn, query, (code, ENGINE_VERSION, *([variant] if variant else [])))
    return rows[0] if rows else dict.fromkeys(('done', 'won', 'lost', 'open', 'profit', 'bet', 'made'), 0) | {'last': None}


def final_scores(conn, found):
    slugs = {leg['event_slug'] for p in found for leg in p['legs'] if leg.get('event_slug') and not leg.get('player')}
    return {row['slug']: f"Final: {row['away']} {row['away_points']}, {row['home']} {row['home_points']}" for row in
            _rows(conn, f"SELECT * FROM season_scores WHERE slug IN ({','.join('?' * len(slugs))})", tuple(slugs))} if slugs else {}


# ---------------------------------------------------------------- sentences
def record_words(r):
    if not r['made']:
        return 'none yet'
    parts = []
    if r['done']:
        rate = f" ({r['won'] / r['done']:.0%})" if r['done'] >= FEW else ''
        other = r['done'] - r['won'] - r['lost']
        parts.append(f"{r['won']} won{rate}, {r['lost']} lost" + (f', {other} partly paid' if other else '') + f": {dollars(r['profit'], True)} on ${r['bet']:,.0f} of practice bets")
    if r['open']:
        parts.append(f"{r['open']} still open")
    return ' · '.join(parts)


def daily_words(conn, code, now):
    """Why there is no daily pick for today yet, in one or two sentences."""
    state, here = last_run(conn, code, DAILY) if conn else None, now.astimezone(ET)
    due = datetime.combine(here.date(), EVENING, ET)
    if state and state['day'] == here.date().isoformat() and state['note'] and not state['later'] and (here >= due or not state['made']):
        return f"Checked at {_when(state['at']).strftime('%-I:%M %p ET')}. {state['note']}"
    if here < due:
        return (f'Today’s picks come at {clock_words(EVENING)}, right after the day’s injury list. If there are games before 6 PM, those are picked at {clock_words(EARLY)}. '
                'You don’t have to wait: generate some below.')
    if here < due + timedelta(minutes=10):
        return 'Today’s picks are being made right now. Give it a few minutes.'
    return f'Today’s picks were due at {clock_words(EVENING)} and did not come. Something is wrong with the timer. You can still generate some below.'


def _day_name(day, now):
    today = now.astimezone(ET).date()
    return {0: 'today', 1: 'tomorrow'}.get((day - today).days, day.strftime('%A'))


# ---------------------------------------------------------------- pages
def _nav(code=None):
    links = [('/strategies', 'All strategies', code is None)] + [(f'/strategies/{key.lower()}', f'{key} · {name}', key == code) for key, name in NAMES.items()]
    return '<nav class=seg aria-label="Strategies">' + ''.join(f'<a href="{url}"' + (' aria-current=page' if on else '') + f'>{esc(label)}</a>' for url, label, on in links) + '</nav>'


def render_cards(conn, now=None):
    """The three strategies as links, for the top of the Strategies page."""
    now, out = now or datetime.now(timezone.utc), ['<div class=strats>']
    for s in sorted(strategies(False), key=lambda s: s.code):
        today = [p for p in picks(conn, s.code, day_bounds(now.astimezone(ET).date())[0]) if _when(p['tip_time']).date() == now.astimezone(ET).date()]
        done = record(conn, s.code)
        out.append(f'<a class="card strat" href="/strategies/{s.code.lower()}"><span class=strat-code>Strategy {s.code}</span><b>{esc(NAMES[s.code])}</b><p>{esc(short(s))}</p>'
                   f'<span class="state {"good" if today else "off"}"><i aria-hidden=true></i>{f"{len(today)} pick" + ("s" if len(today) != 1 else "") + " for today" if today else "No picks for today yet"}</span>'
                   f'<p class=dim>Since Dec 31: {esc(record_words(done))}</p><span class=strat-go>See and generate picks</span></a>')
    return ''.join(out) + '</div>'


def render_strategy(conn, code, csrf, busy=False, failed=False, now=None, injuries=None):
    """(title, body, seconds until refresh) of one strategy's page. `injuries` is when the newest injury list was saved."""
    now = now or datetime.now(timezone.utc)
    s, today = next(x for x in strategies(False) if x.code == code), now.astimezone(ET).date()
    found = picks(conn, code, day_bounds(today)[0])
    scores = final_scores(conn, found)
    daily, extra = [p for p in found if p['variant'] == DAILY], [p for p in found if p['variant'] == EXTRA]
    out = [_nav(code), f'<h1>{esc(NAMES[code])}</h1><p class=intro>{esc(short(s))} {esc(LONG[code].format(low=cents(s.min_leg_price), per_game=s.max_legs_per_game))}</p>',
           f'<p class=jump><a class=btn-primary href="#generate">Generate picks</a> <a class=btn-ghost href="#picks">Picks for today{f" ({len(daily)})" if daily else ""}</a> '
           '<a class=btn-ghost href="#results">How it is doing</a></p>', _steps(s), '<div id=picks data-live>', f'<div class=sec-h><h2>Picks for today</h2><span class=sub>{esc(today.strftime("%A, %B %-d"))}</span></div>']
    if daily:
        out.append(f'<p class=ln-sub>{esc(_daily_intro(daily))}</p><div class=parlays>' + ''.join(render_pick(p, now, scores=scores) for p in daily) + '</div>')
    else:
        out.append(f'<div class="card quiet"><p>{esc(daily_words(conn, code, now))}</p></div>')
    out += [_generate(conn, s, csrf, busy, failed, extra, scores, now, injuries), '</div>', _results(conn, s), _rules(s)]
    return NAMES[code], ''.join(out), 5 if busy else 120


def _daily_intro(daily):
    times = sorted({_when(p['created_at']).strftime('%-I:%M %p ET') for p in daily})
    return ('The one this strategy likes best' if len(daily) == 1 else f'The {len(daily)} this strategy likes best') + f', picked at {" and ".join(times)}. Practice only: nothing is bet.'


def _generate(conn, s, csrf, busy, failed, extra, scores, now, injuries):
    n = PER_CLICK[s.code]
    many = f'{n} picks' if n > 1 else 'a pick'
    out = ['<section id=generate><div class=sec-h><h2>Generate picks</h2></div>'
           f'<div class="card gen"><p>Reads the prices as they are right now and makes {"up to " if n > 1 else ""}{many} with the same rules. Every click gives you '
           f'{"new ones" if n > 1 else "a new one"}, never a repeat. The best ones come first, so later clicks get a little worse.</p>{_injury_words(s, injuries, now)}'
           f'<form method=post action="/strategies/{s.code.lower()}/generate"><input type=hidden name=csrf value="{esc(csrf)}">'
           f'<button class=btn-primary type=submit{" disabled" if busy else ""}>{"Making picks…" if busy else f"Generate {many}" if not extra else f"Generate {n} more" if n > 1 else "Generate another"}</button></form>']
    state = last_run(conn, s.code, EXTRA) if conn else None
    if busy:
        out.append('<p class=dim role=status>This takes about 10 seconds. The page updates by itself.</p>')
    elif failed:
        out.append('<p class=wrong role=status>That did not work. Try again in a minute.</p>')
    elif state and state['note'] and now - _when(state['at']) < timedelta(minutes=30):
        out.append(f'<p class=wrong role=status>{esc(state["note"])}</p>')
    out.append('</div>')
    sets = {}
    for p in extra:
        sets.setdefault(p['run_id'], []).append(p)
    for i, group in enumerate(reversed(list(sets.values()))):
        day = _when(group[0]['tip_time']).date()
        title = f'Made at {_when(group[0]["created_at"]).strftime("%-I:%M %p ET")}, for {_day_name(day, now)}'
        cards = '<div class=parlays>' + ''.join(render_pick(p, now, scores=scores) for p in group) + '</div>'
        out.append(f'<h3 class=set-h>{esc(title)}</h3>{cards}' if i == 0 else
                   f'<details class="fold set" data-key="set-{group[0]["run_id"]}"><summary>{esc(title)}</summary>{cards}</details>')
    return ''.join(out) + '</section>'


def _injury_words(s, saved, now):
    if s.code == 'B':
        return ''
    if not saved:
        return '<p class=wrong>There is no injury list from the last day, so player props are off until the next one is saved around 5:30 PM ET.</p>'
    fresh = _when(saved).date() == now.astimezone(ET).date()
    return (f'<p class=dim>Injuries come from the list saved {esc(_stamp(saved))}.' + ('' if fresh else
            ' The next one is saved around 5:30 PM ET, so news from today is not in it yet. Check that your players are playing.') + '</p>')


def _steps(s):
    player = s.code != 'B'
    steps = [('Reads the prices', f'Every open {"player prop" if s.code == "C" else "game winner" if s.code == "B" else "player prop and game winner"} for the day, straight from Polymarket.'),
             ('Throws out what breaks your rules', 'A player must have done it in 8 of the last 10 games and 11 of the last 15, be healthy, and have room to spare.' if player
              else f'A team must cost {cents(s.min_leg_price)} to {cents(s.max_leg_price)}: a favorite, but not a price that pays almost nothing.'),
             ('Works out a chance', 'For each one left. The market’s price counts for most of it, and the ' + ('player’s past games' if player else 'team’s results this season')
              + ' for a little: on this season’s games so far, the market was the better judge.'),
             ('Tries every combination', f'And keeps the ones that give back the most for what they cost, fee included. The whole parlay has to cost {cents(s.min_combo_price)} to {cents(s.max_combo_price)} before the fee.')]
    return ('<section aria-label="How it picks"><div class=sec-h><h2>How it picks</h2></div><ol class=steps>' + ''.join(f'<li><b>{esc(a)}</b><p>{esc(b)}</p></li>' for a, b in steps)
            + '</ol><p class=dim>It is plain code following your rules. No AI makes these choices.</p></section>')


def _results(conn, s):
    old = record(conn, s.code, old=True)
    lines = [('Daily picks', record_words(record(conn, s.code, DAILY))), ('Picks you generated', record_words(record(conn, s.code, EXTRA)))]
    out = ['<section id=results><div class=sec-h><h2>How it is doing</h2><span class=sub>Since it was rebuilt on December 31</span></div><div class=card>']
    out += [f'<p><b>{esc(a)}:</b> {esc(b)}</p>' for a, b in lines]
    n, won, lost, average, low, high = PAST[s.code]
    out.append(f'<p><b>Tried on December’s games:</b> {n} picks at the prices of those days, {won} won, {lost} lost' + (f', {n - won - lost} partly paid because a player sat out' if n > won + lost else '')
               + f'. That is {dollars(average, True)} for every $10. With this few picks the true number could be anywhere from {dollars(low, True)} to {dollars(high, True)}, so it proves nothing yet.</p>')
    if old['made']:
        out.append(f'<p class=dim>Before that, an AI made these picks: {old["made"]} parlay{"s" if old["made"] != 1 else ""}, {old["won"]} would have won and {old["lost"]} would have lost. They are kept apart because it was a different way of picking.</p>')
    else:
        out.append('<p class=dim>Before that, this strategy never made a single pick.</p>')
    return ''.join(out) + f'<p><a href="/parlays?strategy={s.code}">See every parlay it has made</a></p></div></section>'


def _rules(s):
    rules = [f'The whole parlay costs {cents(s.min_combo_price)} to {cents(s.max_combo_price)} before the fee, with {_legs_words(s).lower()} picks in it. At most {s.max_picks} daily pick{"s" if s.max_picks != 1 else ""}.',
             f'Each {"team" if s.code == "B" else "pick"} costs {cents(s.min_leg_price)} to {cents(s.max_leg_price)}.']
    if s.code == 'B':
        rules.append('One team per game, and only from games that have not started.')
    else:
        rules += ['The player did it in at least 8 of the last 10 games and 11 of the last 15.',
                  'The number is at most 85% of what the player usually gets.',
                  'The player is not on the injury list and played in at least 4 of the team’s last 5 games.',
                  'Points only for main scorers (15 or more a game). Rebounds only for big men and strong rebounders. Assists only for players who really pass.',
                  'If a teammate who does the same job is just back after missing a game, the player is skipped.',
                  'If a star’s team is favored by 9 or more, the number has to be even lower, because stars often sit out the end of an easy win.']
        rules += (['At least one star, at most one bench player, and no two teammates’ rebounds or assists together.', 'In a close game (4 points or less) the team to win is left out.'] if s.code == 'A'
                  else [f'At most {s.max_legs_per_game} picks from one game.'])
    rules += [f'Your rule that a pick must beat its cost by {s.min_edge * 100:.0f} points is off for practice picks. With it on, {PASSED_EDGE[s.code] or "none"} of the '
              f'{PAST[s.code][0]} picks tried on December’s games would be left.',
              'Prices are what a real $10 costs. The price shown on Polymarket is often for a few cents only, so it can be a little lower.', f'Generating is capped at {MOST_A_DAY} picks a day.']
    return ('<details class=fold data-key=rules><summary>All of its rules</summary><ul>' + ''.join(f'<li>{esc(rule)}</li>' for rule in rules) + '</ul></details>')
