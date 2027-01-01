"""Plain-words parts of the dashboard: what is running now, what each strategy does and who the AI agents are.

Numbers and dates come from the databases. Only the descriptions are written here.
"""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .dashboard_shell import RETIRED, esc
from .lines import ET, _parse_time, lines_db_path

QUIET_AFTER = timedelta(days=3)     # no parlay for this long means picking has stopped


def day(value, clock=False):
    value = value if isinstance(value, datetime) else _parse_time(value)
    if value is None:
        return 'unknown date'
    return value.astimezone(ET).strftime('%b %-d, %-I:%M %p ET' if clock else '%b %-d')


def _one(conn, query, *args):
    """First row, or None when the table or column is not there."""
    try:
        return conn.execute(query, args).fetchone() if conn else None
    except sqlite3.Error:
        return None


def _light_purple(cfg):
    """Entries, results and last status of the Light purple test, or None."""
    path = Path(cfg.base_dir) / 'data' / 'light-purple' / 'light_purple.db'
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=5)
        try:
            entered, settled = conn.execute("SELECT COUNT(*),COUNT(settlement) FROM light_purple_entries WHERE kind='ENTRY'").fetchone()
            last = conn.execute("SELECT status FROM light_purple_runs WHERE kind='record' ORDER BY id DESC LIMIT 1").fetchone()
            return {'entered': entered, 'settled': settled, 'status': last[0] if last else None}
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def gather_status(cfg, conn, now=None):
    """What is on, off or stuck: [(tone, name, state, sentence)] for the "Right now" list. Tones: good, off, bad."""
    now = now or datetime.now(timezone.utc)
    out = []
    last = None
    if lines_db_path(cfg).exists():
        try:
            lines = sqlite3.connect(f'file:{lines_db_path(cfg)}?mode=ro', uri=True, timeout=5)
            try:
                last = _parse_time(lines.execute('SELECT MAX(last_ok_at) FROM line_games').fetchone()[0])
            finally:
                lines.close()
        except sqlite3.Error:
            pass
    fresh = last is not None and now - last < timedelta(minutes=45)
    out.append(('good' if fresh else 'bad', 'Polymarket prices', 'Updating' if fresh else 'Not updating',
                f'Last saved {day(last, True)}.' if last else 'Nothing saved yet.'))
    out.append(_picks_status(conn, now))
    test = _light_purple(cfg)
    if test:
        state = 'Getting ready' if test['status'] in (None, 'warming_up', 'no_report') and not test['entered'] else 'Running'
        out.append(('good', 'Light purple paper test', state, f"{test['settled']} of 200 results in. It must reach 200 before it counts."))
    row = _one(conn, "SELECT COUNT(*) FROM parlays WHERE mode='live' AND status IN ('FILLED','SETTLED','UNKNOWN')")
    bets = row[0] if row else 0
    out.append(('bad' if cfg.live_trading else 'off', 'Real-money betting', 'On' if cfg.live_trading else 'Off',
                f'{bets} real bets placed so far.' if bets else 'No real bet has ever been placed.'))
    return out


def _picks_status(conn, now):
    """Whether the daily picks of strategies A, B and C still come in."""
    from .daily_picks import DAILY, last_run
    try:
        runs = [run for code in 'ABC' if (run := last_run(conn, code, DAILY))] if conn else []
    except sqlite3.Error:
        runs = []
    if runs:
        newest = [run for run in runs if run['at'] == max(r['at'] for r in runs)]
        last, made, notes = _parse_time(newest[0]['at']), sum(run['made'] for run in newest), [run['note'] for run in newest if run['note']]
        if now - last < timedelta(hours=30):
            return 'good', 'Parlay picks', 'Running', f'{made} picked by the last run, {day(last, True)}.' if made else ' '.join([f'Last checked {day(last, True)}.', *notes[:1]])
        return 'bad', 'Parlay picks', 'Stopped', f'The daily run last worked {day(last, True)}.'
    return 'off', 'Parlay picks', 'Not started', 'The first daily picks have not been made yet.'


def render_status(items):
    if not items:
        return ''
    return ('<section class=now aria-label="Right now"><div class=sec-h><h2>Right now</h2></div><div class=now-list>'
            + ''.join(f'<div class="now-item {tone}"><b>{esc(name)}</b><span class=state><i aria-hidden=true></i>{esc(state)}</span><p>{esc(text)}</p></div>'
                      for tone, name, state, text in items) + '</div></section>')


# ---------------------------------------------------------------- agents

AGENTS = (
    ('stats_scout', 'Stats scout', 'Reads each player’s last 15 games and says how likely each prop is to hit.'),
    ('lineup_scout', 'Lineup scout', 'Checks who is out or coming back, and who gets more or fewer shots because of it.'),
    ('matchup_scout', 'Matchup scout', 'Looks at the game itself: pace, defense and the risk of a blowout.'),
    ('offense_scout', 'Offense scout', 'Works out who each team runs its offense through, and whether a prop fits that player’s job.'),
    ('parlay_builder', 'Parlay builder', 'Combines the props the scouts liked into parlays.'),
    ('skeptic', 'Skeptic', 'Tries to break every parlay and throws out the weak ones.'),
    ('judge', 'Judge', 'Picks the final parlays from what is left.'),
)


def _agent_history(conn):
    """{agent: {'last','answered','thrown_out'}} and the newest provider error."""
    history = {}
    try:
        rows = conn.execute('SELECT o.agent,MAX(CASE WHEN o.raw!=\'\' THEN r.created_at END),SUM(o.raw!=\'\' AND COALESCE(o.error,\'\')=\'\'),SUM(o.raw!=\'\' AND o.error!=\'\') '
                            'FROM agent_outputs o JOIN runs r ON r.id=o.run_id WHERE o.attempt>0 GROUP BY o.agent').fetchall() if conn else []
        history = {row[0]: {'last': row[1], 'answered': row[2] or 0, 'thrown_out': row[3] or 0} for row in rows}
    except sqlite3.Error:
        pass
    return history, _one(conn, 'SELECT created_at,message,response_body FROM llm_errors ORDER BY created_at DESC,id DESC LIMIT 1')


def agents_body(base, conn=None, now=None):
    now = now or datetime.now(timezone.utc)
    history, error = _agent_history(conn)
    times = [t for h in history.values() if (t := _parse_time(h['last']))]
    newest = max(times, default=None)
    working = newest is not None and now - newest < QUIET_AFTER
    retired = 'council' in RETIRED
    out = ['<p>The agents are seven AI helpers that work in a line. Four scouts study tonight’s games, one builds parlays, one attacks them and one makes the final call. '
           'Together they are called the council.</p>',
           f'<div class="ln-note{" good" if working else ""}">' + (f'The council last answered {day(newest, True)}.' if working else
           ('The council is retired. ' if retired else 'The council is not working right now. ') + (f'Its last answer was {day(newest)}.' if newest else 'It has not answered yet.')
           + ' It only runs when the picker runs, and the picker is stopped.'), '</div>']
    if error and 'insufficient balance' in f'{error[1]} {error[2]}'.lower():
        out.append(f'<p>DeepSeek, the AI service it uses, refused a request on {day(error[0], True)} because the account was out of credit. Adding credit alone will not bring them back: '
                   'the picker also has to get its player stats again, and the check for made-up player names throws out real ones.</p>')
    single = _one(conn, "SELECT variant,created_at FROM parlays WHERE mode!='test' ORDER BY id DESC LIMIT 1")
    if single and (single[0] or 'single') == 'single':
        out.append(f'<p>The bot can also use a single AI that does all seven jobs in one go. That is what made the most recent parlays, on {day(single[1])}.</p>')
    out.append('<ol class=agents>')
    for key, name, job in AGENTS:
        seen = history.get(key)
        facts = 'No saved answers yet' if not seen or not seen['answered'] + seen['thrown_out'] else (
            f"Last answered {day(seen['last'])} · answers used: {seen['answered']}" + (f" · thrown out by the checks: {seen['thrown_out']}" if seen['thrown_out'] else ''))
        out.append(f'<li class=card><h3>{esc(name)}</h3><p>{esc(job)}</p><p class=dim>{esc(facts)}</p>{_instructions(base, key)}</li>')
    out.append('</ol><h2>The playbook</h2><p>Every agent reads this first. It holds your own rules for picking.</p>' + _instructions(base, 'PLAYBOOK', 'Read the playbook'))
    return ''.join(out)


def _instructions(base, key, label='Read its full instructions'):
    try:
        content = (Path(base) / 'agents' / (key + '.md')).read_bytes()
        body = content.decode('utf-8')
    except (OSError, UnicodeDecodeError):
        return '<p>Instructions unavailable</p>'
    return (f'<details class=more data-key="{esc(key)}"><summary>{label}</summary><pre>{esc(body)}</pre>'
            f'<p class=dim>SHA-256 {hashlib.sha256(content).hexdigest()}</p></details>')


# ---------------------------------------------------------------- strategies

def _strategy(title, tone, state, text, record, extra=''):
    return (f'<section class="card strat-card"><h3>{esc(title)}</h3><span class="state {tone}"><i aria-hidden=true></i>{esc(state)}</span>'
            f'<p>{esc(text)}</p><p class=dim>{esc(record)}</p>{extra}</section>')


def strategies_body(conn=None, cfg=None, now=None):
    from .strategy_page import render_cards
    test = _light_purple(cfg) if cfg else None
    cards = [('light purple', _strategy(
        'Light purple', 'good' if test else 'off', 'Running on paper' if test else 'Not started',
        'Buys single props that a player has been clearing comfortably, using Polymarket’s own settled lines and a daily injury report.',
        f"{test['settled']} of 200 results in. It passes only if it is clearly ahead after fees at 200." if test else 'No results yet.',
        '<p><a href="/light-purple">See the test</a></p>'))]
    cards.append(('swing', _strategy('Swing', 'off', 'Recording scores only', 'Buys a favorite that falls 6 to 14 points behind in the first half and sells it on the comeback.',
                         'No trades scored yet. An earlier version based on price lost.')))
    cards.append(('D', _strategy('Strategy D · Role-player unders', 'off', 'Never connected', 'Bets that a role player stays under a number outside their usual job, such as a center’s assists.',
                         'The rules were written, but nothing runs them. 0 parlays.')))
    cards.append(('purple', _strategy('Purple', 'off', 'Never started', 'Single props set well under a player’s usual numbers, with minutes and injury checks.',
                         'It needed a paid stats key. Light purple replaced it.', '<p><a href="/purple-test">See the page</a></p>')))
    cards.append(('hit count', _strategy('Hit count', 'bad', 'Failed its test', 'Single props a player cleared in 9 of the last 10 and 13 of the last 15 games.',
                         'On 2,623 past props it lost about 0.4¢ on each one after fees.')))
    cards.append(('council', _strategy('AI council', 'off', 'Did not work', 'Seven AI agents that picked the same parlays together, in place of a single AI.',
                                       'Most tries ended early, because a check for made-up player names threw out real ones or because answers were cut off.',
                                       '<p><a href="/agents">Meet the agents</a></p>')))
    current, retired = [c for key, c in cards if key not in RETIRED], [c for key, c in cards if key in RETIRED]
    out = [render_cards(conn, now), '<h2>Other ideas being tested</h2>', *current]
    if retired:
        out.append('<details class=fold data-key=retired><summary>Retired ideas</summary><div><p>These never worked, failed or were replaced. Everything they saved is kept.</p>'
                   + ''.join(retired) + '</div></details>')
    return ''.join(out)
