"""Create a report for one completed slate, based on the v1.4 report helper."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')


def schedule_report(cfg, summary):
    """Keep only run/decision identifiers; each slate gets its own timer."""
    key = uuid.uuid4().hex
    pending = cfg.base_dir / 'data' / 'report-pending'
    pending.mkdir(parents=True, exist_ok=True)
    strategies = {}
    for variant, data in summary.get('strategies', {}).items():
        strategies[variant] = {'run_id': data.get('run_id'), 'mode': data.get('mode'),
            'picks': [{'id': p.get('id')} for p in data.get('picks', [])],
            'watchlist': [{'id': p.get('id')} for p in data.get('watchlist', [])]}
    payload = {'strategies': strategies, 'failure': summary.get('failure'),
               'completed_at': datetime.now(ET).isoformat(timespec='seconds')}
    path = pending / (key + '.json')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(payload, stream)
    try:
        subprocess.run(['systemctl', 'enable', '--now', 'parlaybot-report@' + key + '.timer'],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError('Could not schedule the slate report timer') from exc
    return key


def _value(value):
    return str(value if value is not None else '—').replace('|', '\\|').replace('\n', ' ')


def render_report(conn, slate, now):
    """Reuse the v1.4 helper's report layout, populated from this slate's runs."""
    strategies = slate.get('strategies', {})
    runids = [x['run_id'] for x in strategies.values() if x.get('run_id')]
    first = strategies.get('A', {}).get('run_id')
    evaluated = []
    if first:
        for row in conn.execute('SELECT details FROM strategy_leg_filters WHERE run_id=? ORDER BY id', (first,)):
            details = json.loads(row['details'])
            # Moneylines are not player-stat leg board rows.
            if details.get('candidate', {}).get('stat'):
                evaluated.append(details)
    colors = Counter(x.get('color') for x in evaluated)
    lines = ['# Parlaybot slate report', '', f'Generated {now.isoformat(timespec="seconds")} ET.',
             f'Slate completed: {_value(slate.get("completed_at"))}.', '', '## Filter results', '']
    if not first:
        lines.append('Leg counts unavailable: this slate did not record an A run.')
    else:
        lines.append('Purple: **%s**; Green: **%s**; Yellow: **%s**.' % tuple(colors.get(c, 0) for c in ('PURPLE', 'GREEN', 'YELLOW')))
    lines.extend(['', '### Purple legs', '', '| Game | Player | Team | Stat | Line | Price | L10 hits | L15 hits | CV | Top two |', '|---|---|---|---|---:|---:|---:|---:|---:|---|'])
    for item in evaluated:
        if item.get('color') != 'PURPLE':
            continue
        c, m = item.get('candidate', {}), item.get('measurements', {})
        lines.append('| ' + ' | '.join(_value(x) for x in (c.get('game'), c.get('player'), c.get('team'), c.get('stat'), c.get('line'), c.get('price'), m.get('hits_l10'), m.get('hits_l15'), m.get('cv'), ', '.join(m.get('top_two') or []))) + ' |')
    if not colors.get('PURPLE'):
        lines.append('| No purple legs recorded | | | | | | | | | |')
    lines.extend(['', '## Picks and watchlist by variant', ''])
    if slate.get('failure'):
        lines.extend(['Slate failed: ' + _value(slate['failure']), ''])
    if not strategies:
        lines.extend(['No strategy results recorded.', ''])
    for variant, data in strategies.items():
        lines.extend(['### ' + _value(variant) + ' (' + _value(data.get('mode')) + ')', ''])
        picks = [p.get('id') for p in data.get('picks', [])] + [p.get('id') for p in data.get('watchlist', [])]
        if not picks:
            lines.append('No picks or watchlist entries.')
        for pid in picks:
            p = conn.execute('SELECT * FROM parlays WHERE id=? AND run_id=?', (pid, data.get('run_id'))).fetchone()
            if not p:
                lines.append('- Recorded pick ' + _value(pid) + ' is unavailable.')
                continue
            lines.append(f'- #{pid} — {_value(p["status"])}; price {_value(p["indicative_price"])}, limit {_value(p["limit_price"])}, edge {_value(p["edge_est"])}.')
            for leg in conn.execute('SELECT * FROM legs WHERE parlay_id=? ORDER BY idx', (pid,)):
                lines.append('  - ' + ' / '.join(_value(leg[x]) for x in ('team', 'player', 'stat', 'line', 'side')) + '; ' + _value(leg['title']))
        lines.append('')
    lines.extend(['## Roster-grounding rejections', ''])
    rejected = []
    for run in runids:
        for row in conn.execute("SELECT agent,attempt,error FROM agent_outputs WHERE run_id=? AND lower(coalesce(error,'')) LIKE '%roster grounding%'", (run,)):
            rejected.append(f'- Run {run}, {_value(row[0])}, attempt {_value(row[1])}: {_value(row[2])}')
    lines.extend(rejected or (['Unavailable: the failed slate did not save run identifiers.'] if slate.get('failure') and not runids else ['None recorded.']))
    lines.extend(['', '## LLM errors', ''])
    errors = []
    for run in runids:
        for row in conn.execute('SELECT agent,attempt,error_type,message,http_status,response_body FROM llm_errors WHERE run_id=? ORDER BY id', (run,)):
            errors.append(f'- Run {run}, {_value(row[0])}, attempt {_value(row[1])}: {_value(row[2])}; {_value(row[3])}; HTTP {_value(row[4])}; body: {_value(row[5])}')
    lines.extend(errors or (['Unavailable: the failed slate did not save run identifiers.'] if slate.get('failure') and not runids else ['None recorded.']))
    return '\n'.join(lines) + '\n'


def write_scheduled_report(base, key, now=None):
    if not re.fullmatch(r'[0-9a-f]{32}', key):
        raise ValueError('Invalid slate report identifier')
    base = Path(base)
    slate = json.loads((base / 'data' / 'report-pending' / (key + '.json')).read_text())
    now = now or datetime.now(ET)
    dbpath = base / 'data' / 'parlaybot.db'
    with sqlite3.connect('file:' + str(dbpath) + '?mode=ro', uri=True) as conn:
        conn.row_factory = sqlite3.Row
        content = render_report(conn, slate, now)
    directory = base / 'data' / 'reports'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (now.strftime('%Y-%m-%d-%H%M%S-%f') + '.md')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as stream:
        stream.write(content)
    return path


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Expected a slate report identifier')
    write_scheduled_report(os.environ.get('PARLAYBOT_HOME', '/opt/parlaybot'), sys.argv[1])
