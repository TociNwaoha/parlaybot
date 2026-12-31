"""Plain-words parts of the dashboard: what is running now, what each strategy does and who the AI agents are.

Numbers and dates come from the databases. Only the descriptions are written here.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict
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


def gather_status(cfg, conn, now=None, blocked=False):
    """What is on, off or stuck. `blocked` says ESPN is refusing this server right now. [(tone, name, state, sentence)] for the "Right now" list. Tones: good, off, bad."""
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
    row = _one(conn, "SELECT MAX(created_at) FROM parlays WHERE mode!='test'")
    picked = _parse_time(row[0]) if row else None
    if picked and now - picked < QUIET_AFTER:
        out.append(('good', 'Parlay picks', 'Running', f'Last picks {day(picked, True)}.'))
    else:
        out.append(('off', 'Parlay picks', 'Stopped', (f'No new parlays since {day(picked)}. ' if picked else 'No parlays yet. ')
                    + ('The picker needs player stats from ESPN, and ESPN is blocking this server.' if blocked else 'The picker is not running.')))
    test = _light_purple(cfg)
    if test:
        state = 'Getting ready' if test['status'] in (None, 'warming_up', 'no_report') and not test['entered'] else 'Running'
        out.append(('good', 'Light purple paper test', state, f"{test['settled']} of 200 results in. It must reach 200 before it counts."))
    row = _one(conn, "SELECT COUNT(*) FROM parlays WHERE mode='live' AND status IN ('FILLED','SETTLED','UNKNOWN')")
    bets = row[0] if row else 0
    out.append(('bad' if cfg.live_trading else 'off', 'Real-money betting', 'On' if cfg.live_trading else 'Off',
                f'{bets} real bets placed so far.' if bets else 'No real bet has ever been placed.'))
    return out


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

def _record(conn, code):
    """One sentence on what the strategy's saved single-AI and council parlays did."""
    row = _one(conn, "SELECT COUNT(*),SUM(outcome='WON'),SUM(outcome='LOST'),SUM(cost_usd IS NOT NULL AND outcome IS NOT NULL) FROM parlays "
                     "WHERE mode!='test' AND strategy=?", code)
    if not row or not row[0]:
        return 'It has never made a parlay.'
    total, won, lost, bet = (value or 0 for value in row)
    if bet:
        return f'{total} parlays built, {bet} of them bet. Counting them all, {won} won and {lost} lost.'
    return f'{total} parlays built and none bet. ' + (f'They would have gone {won} won and {lost} lost.' if won + lost else '')


def _state(conn, s, now):
    row = _one(conn, "SELECT MAX(created_at) FROM parlays WHERE mode!='test' AND strategy=?", s.code)
    last = _parse_time(row[0]) if row else None
    if last and now - last < QUIET_AFTER:
        return 'good', 'Real money' if s.mode == 'live' else 'Running on paper', f'Last parlay {day(last)}.'
    return 'off', 'Off' if last else 'Never worked', f'Last parlay {day(last)}.' if last else ''


def _strategy(title, tone, state, text, record, extra=''):
    return (f'<section class="card strat-card"><h3>{esc(title)}</h3><span class="state {tone}"><i aria-hidden=true></i>{esc(state)}</span>'
            f'<p>{esc(text)}</p><p class=dim>{esc(record)}</p>{extra}</section>')


def strategies_body(items, conn=None, cfg=None, now=None):
    now = now or datetime.now(timezone.utc)
    cents = lambda v: f'{v * 100:.0f}¢'
    out = ['<p class=intro>A strategy is a set of rules for what to bet. None of these has been shown to make money.</p>']
    test = _light_purple(cfg) if cfg else None
    out.append('<h2>Being tested now</h2>' + _strategy(
        'Light purple', 'good' if test else 'off', 'Running on paper' if test else 'Not started',
        'Buys single props that a player has been clearing comfortably, using Polymarket’s own settled lines and a daily injury report.',
        f"{test['settled']} of 200 results in. It passes only if it is clearly ahead after fees at 200." if test else 'No results yet.',
        '<p><a href="/light-purple">See the test</a></p>'))
    names = {'A': ('Same-game parlay', lambda s: f'{s.min_legs} to {s.max_legs} picks from one NBA game with at least one star, such as the favorite to win plus star props.'),
             'C': ('Prop parlay', lambda s: f'{s.min_legs} to {s.max_legs} player props from any of the night’s games.'),
             'B': ('Game winners', lambda s: f'{s.min_legs} to {s.max_legs} teams to win, only when the pick is very strong.')}
    trouble = {'A': 'The AI copied the market’s price as its own estimate, so no parlay could ever look like a good deal.',
               'B': 'It needs the full council to agree, but it was run with a single AI, so every try was skipped.'}
    trouble['C'] = trouble['A']
    cards = []
    for s in sorted(items, key=lambda s: s.code):
        name, text = names.get(s.code, ('', lambda s: ''))
        tone, state, last = _state(conn, s, now)
        rules = [f'The whole parlay costs {cents(s.min_combo_price)} to {cents(s.max_combo_price)}.',
                 f'The AI must rate its chance at least {s.min_edge * 100:.0f} points above the cost after fees.', f'At most {s.max_picks} a day.']
        if s.code in 'AC':
            rules.insert(0, f'Each prop was cleared in at least {s.min_hits_l10} of the last 10 games and {s.min_hits_l15} of the last 15.')
        cards.append((s.code, _strategy(f'Strategy {s.code} · {name}', tone, state, text(s), f'{last} {_record(conn, s.code)}'.strip(),
                             (f'<p class=wrong><b>What is wrong:</b> {esc(trouble[s.code])}</p>' if tone == 'off' and s.code in trouble else '')
                             + f'<details class=more data-key="{esc(s.code)}"><summary>Its rules</summary><ul>{"".join(f"<li>{esc(r)}</li>" for r in rules)}</ul>'
                             f'<pre>{esc(json.dumps(asdict(s), indent=2))}</pre></details>')))
    cards.append(('D', _strategy('Strategy D · Role-player unders', 'off', 'Never connected', 'Bets that a role player stays under a number outside their usual job, such as a center’s assists.',
                         'The rules were written, but nothing runs them. 0 parlays.')))
    cards.append(('purple', _strategy('Purple', 'off', 'Never started', 'Single props set well under a player’s usual numbers, with minutes and injury checks.',
                         'It needed a paid stats key. Light purple replaced it.', '<p><a href="/purple-test">See the page</a></p>')))
    cards.append(('hit count', _strategy('Hit count', 'bad', 'Failed its test', 'Single props a player cleared in 9 of the last 10 and 13 of the last 15 games.',
                         'On 2,623 past props it lost about 0.4¢ on each one after fees.')))
    cards.append(('council', _strategy('AI council', 'off', 'Did not work', 'Seven AI agents that picked the same parlays together, in place of a single AI.',
                                       'Most tries ended early, because a check for made-up player names threw out real ones or because answers were cut off.',
                                       '<p><a href="/agents">Meet the agents</a></p>')))
    cards.append(('swing', _strategy('Swing', 'off', 'Recording scores only', 'Buys a favorite that falls 6 to 14 points behind in the first half and sells it on the comeback.',
                         'No trades scored yet. An earlier version based on price lost.')))
    current, retired = [c for key, c in cards if key not in RETIRED], [c for key, c in cards if key in RETIRED]
    out.append('<h2>Not betting right now</h2>' + ''.join(current))
    if retired:
        out.append('<details class=fold data-key=retired><summary>Retired ideas</summary><div><p>These never worked, failed or were replaced. Everything they saved is kept.</p>'
                   + ''.join(retired) + '</div></details>')
    return ''.join(out)
