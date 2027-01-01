"""Make, save and settle the parlays of strategies A, B and C. Paper only: nothing here has a login or can send an order.

  python -m parlaybot.daily_picks make early|evening    the day's picks (timers: 11:30 AM and 5:52 PM Eastern)
  python -m parlaybot.daily_picks generate A            more picks for one strategy, now (the button on its page)
  python -m parlaybot.daily_picks settle                results of finished picks (timer: every hour)
  python -m parlaybot.daily_picks try A                 print what a strategy would pick now, saving nothing

Decisions are in pick_engine.py.
"""
from __future__ import annotations

import json
import logging
import math
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, time as clock_time, timedelta, timezone
from pathlib import Path

import requests

from .config import load_config
from .db import DB, utcnow
from .light_purple_rules import ET, History, Roster
from .light_purple_test import PublicReader, SourceError, list_games, moment, number
from .pick_engine import ENGINE_VERSION, Form, choose, price_legs, read_slate
from .strategy_phase1 import strategies
from .team_ratings import win_chances

log = logging.getLogger('parlaybot')

DAILY, EXTRA = 'rules', 'extra'         # parlays.variant: made by the timer, or by the button
ON_PAPER = 'PRACTICE'                   # parlays.status until the games are settled
STAKE = 10.0                            # practice dollars on every pick
PER_CLICK = {'A': 3, 'B': 1, 'C': 3}
MOST_A_DAY = 30                         # generated picks per strategy and day
EARLY, EVENING = clock_time(11, 30), clock_time(17, 52)     # when the timers run, Eastern time
EARLY_UNTIL = clock_time(18, 0)         # the early run covers games that start before this
SCORES_EVERY = timedelta(hours=6)
TOO_LONG = 300                          # seconds before a stuck Generate picks run is stopped
NO_ANSWER = 'Polymarket did not answer. Try again in a few minutes.'
STAT_WORDS = {'PTS': 'points', 'REB': 'rebounds', 'AST': 'assists', 'PRA': 'points, rebounds and assists'}


class _Sessions(threading.local):
    """One connection per thread."""

    def __init__(self):
        self.session = requests.Session()

    def get(self, *args, **kwargs):
        return self.session.get(*args, **kwargs)


class FastReader(PublicReader):
    """Answers several requests at once, and never sends more than RATE a second. Polymarket allows 25."""
    RATE = 18

    def __init__(self):
        super().__init__(session=_Sessions(), gap=0)
        self.lock, self.next = threading.Lock(), 0.0

    def get(self, *args, **kwargs):
        with self.lock:
            at = self.next = max(self.next + 1 / self.RATE, time.monotonic())
        time.sleep(max(0.0, at - time.monotonic()))
        return super().get(*args, **kwargs)


# ---------------------------------------------------------------- what the picks are based on
def _light_purple(cfg):
    path = Path(cfg.base_dir) / 'data' / 'light-purple' / 'light_purple.db'
    if not path.exists():
        raise SourceError('no past results are saved yet')
    return sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=10)


def load_history(cfg):
    """Every settled line of the season."""
    conn = _light_purple(cfg)
    try:
        return History(conn.execute('SELECT slug,start_time,finished,away,home FROM light_purple_games WHERE final=1').fetchall(),
                       conn.execute('SELECT game_slug,player,team,stat,line,yes FROM light_purple_props').fetchall())
    finally:
        conn.close()


def _newest_list(cfg, now, what):
    conn = _light_purple(cfg)
    try:
        return conn.execute(f'SELECT {what} FROM light_purple_reports WHERE day>=? ORDER BY day DESC LIMIT 1',
                            ((now.astimezone(ET).date() - timedelta(days=1)).isoformat(),)).fetchone()
    finally:
        conn.close()


def injury_list(cfg, now):
    """(when it was saved, Roster) of the newest list, if it is from today or yesterday."""
    row = _newest_list(cfg, now, 'fetched_at,players')
    return (row[0], Roster(json.loads(row[1]))) if row else None


def injuries_as_of(cfg, now):
    """When that list was saved, or None."""
    try:
        row = _newest_list(cfg, now, 'fetched_at')
    except (sqlite3.Error, SourceError):
        return None
    return row[0] if row else None


def refresh_scores(db, reader, now):
    """Final scores of the season's games, for the team ratings. The first call reads the whole season, later ones a few days."""
    row = db.conn.execute("SELECT value FROM app_meta WHERE key='season_scores_at'").fetchone()
    last = moment(row[0]) if row else None
    if last and now - last < SCORES_EVERY:
        return
    season = datetime(now.year if now.month >= 9 else now.year - 1, 10, 20, tzinfo=timezone.utc)     # leaves out preseason games
    start = max(season, last - timedelta(days=4)) if last else season
    while start < now:
        end = start + timedelta(days=5)
        for slug, event in list_games(reader, start, end).items():
            names, points = [t.get('name') for t in event.get('teams') or []], str(event.get('score') or '').split('-')
            if event.get('ended') and len(names) == 2 and len(points) == 2 and all(p.isdecimal() for p in points) and points[0] != points[1]:
                db.conn.execute('INSERT OR REPLACE INTO season_scores(slug,tip,away,home,away_points,home_points) VALUES(?,?,?,?,?,?)',
                                (slug, event['startTime'], *names, *map(int, points)))
        start = end
    db.conn.execute("INSERT OR REPLACE INTO app_meta VALUES('season_scores_at',?)", (now.isoformat(timespec='seconds'),))


def rate_game(db):
    """event, tip -> {team: chance to win} from this season's scores."""
    games = [tuple(row) for row in db.conn.execute('SELECT tip,away,home,away_points,home_points FROM season_scores ORDER BY tip')]

    def chances(event, tip):
        names = [t.get('name') for t in event.get('teams') or []]
        return win_chances(games, *names, tip) if len(names) == 2 else None
    return chances


# ---------------------------------------------------------------- words
def leg_title(leg):
    return f'{leg.player} {math.ceil(leg.line)}+ {STAT_WORDS[leg.stat]}' if leg.player else f'{leg.team} to win'


def leg_reason(leg):
    f = leg.facts
    if leg.player:
        # A past game counts only when Polymarket had a line close enough to tell. Say so when some are missing.
        did = (f"Did it in {f['hits10']} of the last 10 games and {f['hits15']} of the last 15." if f['known15'] == 15 else
               f"Did it in {f['hits15']} of the {f['known15']} recent games we know the result of.")
        return f"{did} Usually gets about {f['average']:.0f}."
    if not f.get('rated'):
        return 'Not enough results yet for our own rating of these teams.'
    return f'Our rating from this season’s scores gives them {leg.own:.0%}. The market says {leg.ask:.0%}.'


def summary(parlay):
    weakest = min(parlay.legs, key=lambda leg: leg.chance)
    return ((f'Weakest leg: {leg_title(weakest)}, {weakest.chance:.0%}. ' if len(parlay.legs) > 1 else '')
            + f'It costs {parlay.cost * 100:.1f}¢ with the fee, so it has to hit {parlay.cost:.1%} of the time. We give it {parlay.chance:.1%}.')


# ---------------------------------------------------------------- saving
def day_bounds(day):
    start = datetime.combine(day, clock_time(0), ET)
    return [t.astimezone(timezone.utc).isoformat() for t in (start, start + timedelta(days=1))]


def made_for(conn, code, day):
    """[(variant, leg keys)] of this engine's picks on one day of games."""
    found = {}
    for row in conn.execute('SELECT p.id,p.variant,l.market_slug,l.side FROM parlays p JOIN legs l ON l.parlay_id=p.id '
                            'WHERE p.strategy=? AND p.spec_version=? AND p.tip_time>=? AND p.tip_time<?', (code, ENGINE_VERSION, *day_bounds(day))):
        found.setdefault(row[0], (row[1], set()))[1].add((row[2], row[3]))
    return list(found.values())


def save(db, slate, strategy, variant, parlays):
    run_id = db.new_run(slate.day.isoformat(), 'paper', ', '.join(g['title'] for g in slate.games)[:500])
    db.conn.execute('UPDATE runs SET strategy=?,spec_version=?,variant=? WHERE id=?', (strategy.code, ENGINE_VERSION, variant, run_id))
    ids = []
    for parlay in parlays:
        titles = list(dict.fromkeys(leg.title for leg in parlay.legs))
        ids.append(db.insert_parlay(run_id, {
            'mode': 'paper', 'game_label': titles[0] if len(titles) == 1 else f'{len(titles)} games', 'tip_time': parlay.tip.astimezone(timezone.utc).isoformat(),
            'model_p_joint': round(parlay.chance, 4), 'market_p_indep': round(math.prod(leg.ask for leg in parlay.legs), 4), 'p_used': round(parlay.chance, 4),
            'indicative_price': round(parlay.price, 4), 'fee_est': round(parlay.fee, 4), 'edge_est': round(parlay.edge, 4), 'needs_to_hit': round(parlay.cost, 4),
            'rationale': summary(parlay), 'status': ON_PAPER, 'stake_usd': STAKE, 'fill_price': round(parlay.price, 4), 'fill_qty': round(STAKE / parlay.cost, 2),
            'cost_usd': STAKE, 'strategy': strategy.code, 'spec_version': ENGINE_VERSION, 'model': 'pick engine v1', 'variant': variant,
        }, [{
            'market_slug': leg.market, 'side': leg.side, 'title': leg_title(leg), 'model_p': round(leg.chance, 4), 'market_price': round(leg.price, 4), 'event_slug': leg.game,
            'why': leg_reason(leg), 'player': leg.player, 'stat': leg.stat, 'line': leg.line, 'team': leg.team,
            'filter_snapshot': json.dumps({'engine': ENGINE_VERSION, 'own': round(leg.own, 4), 'market_says': leg.ask, 'injuries': slate.injuries if leg.player else None,
                                           'candidate': {'game': leg.title}, 'facts': leg.facts}),
        } for leg in parlay.legs]))
    return ids


def remember(db, code, variant, now, day=None, made=0, note='', later=0):
    """What the last run did, for the strategy's page."""
    db.conn.execute('INSERT OR REPLACE INTO app_meta VALUES(?,?)', (f'picks:{code}:{variant}', json.dumps(
        {'at': now.isoformat(timespec='seconds'), 'day': day and day.isoformat(), 'made': made, 'note': note, 'later': later})))


def last_run(conn, code, variant):
    row = conn.execute('SELECT value FROM app_meta WHERE key=?', (f'picks:{code}:{variant}',)).fetchone()
    return json.loads(row[0]) if row else None


def nothing_fits(slate, already):
    """Why no parlay came out, in one sentence."""
    if not slate.games:
        return 'No games are open for picks right now.'
    if slate.problems:
        return slate.problems[0]
    if not any(game['props'] for game in slate.games):
        return 'Polymarket has not posted player props for these games yet.'
    return 'Every parlay that fits the rules has been picked already.' if already else 'Nothing in these games fits this strategy’s rules right now.'


# ---------------------------------------------------------------- making
def read_prices(cfg, db, reader, now, day=None, until=None):
    history = load_history(cfg)
    return read_slate(reader, lambda check: Form(history, check), injury_list(cfg, now), now, day, rate_game(db), until)


def room(strategy, slate, variant, made):
    """How many more picks this run may make."""
    if variant == EXTRA:
        return min(PER_CLICK[strategy.code], MOST_A_DAY - made)
    most = strategy.max_picks
    if slate.later:                     # leave the evening games their share of the day's picks
        most = 0 if most == 1 else max(1, most * len(slate.games) // (len(slate.games) + slate.later))
    return most - made


def make(cfg, db, reader, slate, code, variant):
    """Make and save picks for one strategy. Returns what `remember` stored."""
    strategy, before = next(s for s in strategies(False) if s.code == code), made_for(db.conn, code, slate.day)
    want = room(strategy, slate, variant, sum(v == variant for v, _ in before))
    # Daily picks ignore generated ones, so clicking the button never changes the strategy's own record.
    taken = [keys for v, keys in before if variant == EXTRA or v == DAILY]
    parlays, note = [], ''
    if cfg.killed:
        note = 'The kill switch is on, so no picks are made.'
    elif want <= 0 and variant == DAILY:        # its picks are in, or the evening run makes them: leave the last answer alone
        return {'at': slate.read_at.isoformat(timespec='seconds'), 'day': slate.day.isoformat(), 'made': 0, 'note': '', 'later': slate.later}
    elif want <= 0:
        note = f'That is the limit: {MOST_A_DAY} generated picks a day for one strategy.'
    else:
        price_legs(reader, strategy, slate)
        parlays = choose(strategy, slate.legs, taken, want)
        note = '' if parlays else nothing_fits(slate, taken)
    if parlays:
        save(db, slate, strategy, variant, parlays)
    remember(db, code, variant, slate.read_at, slate.day, len(parlays), note, slate.later)
    return last_run(db.conn, code, variant)


class Button:
    """Runs `generate` in its own process, so the dashboard answers at once and keeps none of the season's results in memory."""

    def __init__(self, cfg, start=subprocess.Popen, clock=time.monotonic):
        self.cfg, self._start, self.clock, self.runs = cfg, start, clock, {}

    def press(self, code):
        if not self.busy(code):
            self.runs[code] = self._start([sys.executable, '-m', 'parlaybot.daily_picks', 'generate', code], cwd=self.cfg.base_dir,
                                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL), self.clock()

    def busy(self, code):
        run, since = self.runs.get(code, (None, 0))
        if run is None or run.poll() is not None:
            return False
        if self.clock() - since > TOO_LONG:
            run.kill()
            run.wait()
            return False
        return True

    def failed(self, code):
        """The last press ended without an answer. A run that could not reach Polymarket saves its own note and is not counted here."""
        run, _ = self.runs.get(code, (None, 0))
        return run is not None and run.poll() not in (None, 0)


# ---------------------------------------------------------------- results
def settle(db, reader, now):
    """Fill in leg results and close the parlays they decide. Fractions happen when a player does not play."""
    since = (now - timedelta(days=5)).isoformat()
    legs = db.conn.execute('SELECT l.id,l.market_slug FROM legs l JOIN parlays p ON p.id=l.parlay_id WHERE l.settlement IS NULL AND p.spec_version=? '
                           'AND p.tip_time<? AND (p.status=? OR p.tip_time>?)', (ENGINE_VERSION, (now - timedelta(hours=2)).isoformat(), ON_PAPER, since)).fetchall()
    known, problem = {}, None
    for leg_id, slug in legs:
        if slug not in known:
            try:
                known[slug] = number((reader.polymarket(f'/v1/markets/{slug}/settlement') or {}).get('settlement'))
            except SourceError as exc:
                if exc.status != 404:
                    problem = str(exc)
                    break
                known[slug] = None
        if known[slug] is not None and 0 <= known[slug] <= 1:
            db.set_leg_settlement(leg_id, known[slug])
    closed = 0
    for p in db.by_status(ON_PAPER):
        values = [None if leg['settlement'] is None else leg['settlement'] if leg['side'] == 'SIDE_BUY' else 1 - leg['settlement'] for leg in db.legs(p['id'])]
        if 0 not in values and None in values:
            continue
        paid = 0.0 if 0 in values else math.prod(values)
        outcome = 'WON' if paid >= .999 else 'LOST' if paid <= .001 else 'VOID'
        payout = round(p['fill_qty'] * paid, 2)
        closed += db.transition(p['id'], [ON_PAPER], 'SETTLED', outcome, outcome=outcome, payout_usd=payout, pnl_usd=round(payout - p['cost_usd'], 2), settled_at=utcnow())
    return {'legs': sum(v is not None for v in known.values()), 'closed': closed, 'problem': problem}


def make_day(cfg, db, reader, now, part, sleep=time.sleep):
    """The timers' run: `part` is 'early' or 'evening'. Tries three times, then says on each page that it failed."""
    today, done = now.astimezone(ET).date(), {}
    until = datetime.combine(today, EARLY_UNTIL, ET) if part == 'early' else None
    codes = [s.code for s in strategies(False)]
    for attempt in range(3):
        try:
            slate = read_prices(cfg, db, reader, now, today, until)
            for code in codes:
                if code not in done:
                    done[code] = make(cfg, db, reader, slate, code, DAILY)
            break
        except SourceError as exc:
            log.warning('daily picks: %s', exc)
            sleep(30)
    for code in codes:
        if code not in done:
            remember(db, code, DAILY, now, today, 0, NO_ANSWER, until is not None)
    return done


def generate(cfg, db, reader, now, code):
    try:
        return make(cfg, db, reader, read_prices(cfg, db, reader, now), code, EXTRA)
    except SourceError as exc:
        log.warning('generate picks: %s', exc)
        remember(db, code, EXTRA, now, note=NO_ANSWER)
        return last_run(db.conn, code, EXTRA)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    command, rest = (argv[0], argv[1:]) if argv else ('', [])
    if (command, len(rest)) not in (('settle', 0), ('make', 1), ('generate', 1), ('try', 1)) or command == 'make' and rest[0] not in ('early', 'evening') \
            or command in ('generate', 'try') and rest[0] not in ('A', 'B', 'C'):
        print(__doc__)
        return 2
    cfg, now, reader = load_config(), datetime.now(timezone.utc), FastReader()
    db = DB(cfg.db_path)
    if command == 'settle':
        result = settle(db, reader, now)
        refresh_scores(db, reader, now)
        print(json.dumps(result))
        return 1 if result['problem'] else 0
    if command == 'make':
        result = make_day(cfg, db, reader, now, rest[0])
        print(json.dumps(result))
        return 0 if len(result) == 3 else 1
    if command == 'generate':
        print(json.dumps(generate(cfg, db, reader, now, rest[0])))
        return 0
    slate, strategy = read_prices(cfg, db, reader, now), next(s for s in strategies(False) if s.code == rest[0])
    print(slate.day, [g['title'] for g in slate.games], dict(slate.dropped.most_common()), slate.problems)
    price_legs(reader, strategy, slate)
    for parlay in choose(strategy, slate.legs, [keys for _, keys in made_for(db.conn, strategy.code, slate.day)], strategy.max_picks):
        print(f'cost {parlay.cost:.3f} chance {parlay.chance:.3f} own {parlay.own:.3f}', [f'{leg_title(leg)} {leg.price:.3f} (shown {leg.ask:.2f}) {leg_reason(leg)}' for leg in parlay.legs])
    return 0


if __name__ == '__main__':
    sys.exit(main())
