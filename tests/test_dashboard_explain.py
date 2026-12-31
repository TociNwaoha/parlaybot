"""The prop board from saved prices, and the plain-words status, strategy and agent pages."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

from parlaybot import light_purple_test as lp, lines
from parlaybot.dashboard import render_leg_board
from parlaybot.dashboard_explain import agents_body, gather_status, strategies_body
from parlaybot.dashboard_shell import subnav
from parlaybot.dashboard_today import recent_parlays, render_parlay_card
from parlaybot.prop_board import choose, gather_board, render_board
from parlaybot.strategy_phase1 import strategies
from .test_core import _insert

NOW = datetime(2026, 12, 31, 15, tzinfo=timezone.utc)
stamp = lambda moment: moment.isoformat(timespec='seconds').replace('+00:00', 'Z')


def _lines(cfg, props):
    conn = lines.connect(lines.lines_db_path(cfg))
    with conn:
        conn.execute("INSERT INTO line_games VALUES('g','LAL Lakers vs. PHX Suns',?,3,0,3,?,?,NULL,0,NULL)", (stamp(NOW + timedelta(hours=4)), stamp(NOW), stamp(NOW)))
        for i, (player, stat, line, price) in enumerate(props):
            conn.execute("INSERT INTO line_markets VALUES(?,?,'g',?,?,?,?,'Yes','No',?,?,?,?,?,?,1,1,'open')",
                         (i + 1, f'm{i}', player, stat, line, 'title', stamp(NOW), price, stamp(NOW), stamp(NOW), price, 1 - price))
    conn.close()


def _history(cfg, results, injured=()):
    """results: {player: [True, False or None for each game, newest first]} on points 15+."""
    path = cfg.base_dir / 'data' / 'light-purple' / 'light_purple.db'
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = lp.connect(path)
    with conn:
        for player, games in results.items():
            for i, hit in enumerate(games):
                at = NOW - timedelta(days=i + 1)
                conn.execute("INSERT OR IGNORE INTO light_purple_games VALUES(?,?,?,?,'A','B',1)", (f'g{i}', 'x', stamp(at), stamp(at)))
                line, yes = (15, float(hit)) if hit is not None else (10, 1.0)
                conn.execute("INSERT INTO light_purple_props VALUES(?,?,?,'Suns','PTS',?,?)", (f'{player}{i}', f'g{i}', player, line, yes))
        conn.execute("INSERT INTO light_purple_reports VALUES('2026-12-31','x',?)", (json.dumps([[name, 'PHX', 'G', 'Questionable'] for name in injured]),))
    conn.close()


def test_board_counts_recent_results_and_ranks_only_known_ones(cfg):
    _lines(cfg, [('Al <b>Cold</b>', 'Points', 15, .7), ('Jo Hot Jr.', 'Points', 15, .8), ('New Guy', 'Points', 15, .6), ('Jo Hot Jr.', 'Threes', 3, .6), ('Jo Hot Jr.', 'Points', 15, .97)])
    _history(cfg, {'Al <b>Cold</b>': [True] * 3 + [None] * 7, 'Jo Hot': [True] * 9 + [False] + [True] * 4 + [None] * 3}, injured=['Jo Hot'])
    data = gather_board(cfg, NOW)
    assert data['problem'] is None and [r['player'] for r in data['rows']][:2] == ['Jo Hot Jr.', 'Jo Hot Jr.'] and len(data['rows']) == 4
    hot = data['rows'][0]
    assert (hot['hits10'], hot['known10'], hot['hits15'], hot['known15'], hot['hits'], hot['status']) == (9, 10, 13, 14, 13, 'Questionable')
    cold = next(r for r in data['rows'] if 'Cold' in r['player'])
    assert (cold['hits10'], cold['known10']) == (3, 3)
    assert len(choose(data['rows'])) == 3 and len(choose(data['rows'], price='all')) == 4
    page = render_board(data)
    assert '9 of 10' in page and '13 of 14' in page and '3 of 3' in page and 'No saved results for this player' in page
    assert '15+ points' in page and '97¢' not in page and '<b>Cold' not in page and 'not a list of picks' in page


def test_board_says_what_is_missing(cfg):
    assert 'No prices have been collected yet' in render_board(gather_board(cfg, NOW))
    _lines(cfg, [('Jo Hot', 'Points', 15, .8)])
    data = gather_board(cfg, NOW)
    assert 'only prices are shown' in data['problem'] and '80¢' in render_board(data)
    assert gather_board(cfg, NOW + timedelta(hours=6))['rows'] == []       # started games leave the board


def test_prop_board_page_keeps_the_old_graded_board_under_its_date(cfg, db):
    db.save_board_rows('2026-12-02', [{'event_slug': 'e', 'market_slug': 'm', 'side': 'SIDE_BUY', 'report': {'color': 'PURPLE', 'candidate': {'player': 'Old'}, 'measurements': {}}}])
    page = render_leg_board(db.conn, cfg=cfg, params={'page': ['x'], 'game': ['<b>']})
    assert 'own graded props · Dec 2, 2026' in page and 'badge prem' in page and '<b>"' not in page


def test_unbet_parlays_say_so_and_every_card_has_its_date():
    card = render_parlay_card({'id': 1, 'status': 'PRICER_REJECTED', 'mode': 'live', 'outcome': 'WON', 'created_at': '2026-12-02T17:23:00+00:00', 'legs': []})
    assert 'Not bet · would have won<' in card and 'Tue' not in card and 'Wed, Dec 2, 12:23 PM ET' in card and 'Why the AI picked it' in card
    assert 'Pick date not saved' in render_parlay_card({'id': 1, 'status': 'SETTLED', 'legs': []})


def test_home_parlays_fall_back_to_the_newest_when_the_latest_run_is_old(db, cfg):
    old, new = _insert(db, cfg, status='EXPIRED'), _insert(db, cfg, status='PRICER_REJECTED')
    db.update(old, created_at='2026-11-18T17:00:00+00:00')
    db.update(new, created_at='2026-12-02T17:00:00+00:00')
    stale = [{'id': old, 'created_at': '2026-11-18T17:00:00+00:00'}]
    assert [p['id'] for p in recent_parlays(db.conn, stale, now=NOW)] == [new, old]
    fresh = [{'id': 9, 'created_at': '2026-12-31T12:00:00+00:00'}]
    assert recent_parlays(db.conn, fresh, now=NOW) == fresh


def test_status_says_what_is_stopped_and_why(cfg, db):
    db.update(_insert(db, cfg, status='PRICER_REJECTED'), created_at='2026-12-02T17:00:00+00:00')
    states = {name: (state, text) for _, name, state, text in gather_status(cfg, db.conn, NOW, blocked=True)}
    assert states['Parlay picks'][0] == 'Stopped' and 'since Dec 2' in states['Parlay picks'][1] and 'ESPN is blocking' in states['Parlay picks'][1]
    assert states['Polymarket prices'][0] == 'Not updating' and states['Real-money betting'] == ('Off', 'No real bet has ever been placed.')
    assert 'ESPN' not in str(gather_status(cfg, db.conn, NOW)) and gather_status(cfg, None, NOW)


def test_retired_ideas_are_folded_away_and_can_come_back(cfg, db, monkeypatch):
    page = strategies_body(strategies(False), db.conn, cfg, NOW)
    live, retired = page.split('Retired ideas')
    assert 'Strategy A' in live and 'Strategy C' in live and 'Light purple' in live
    assert all(name in retired and name + ' ·' not in live for name in ('Strategy B', 'Strategy D', 'Hit count', 'AI council'))
    assert 'AI agents' not in subnav('Strategies') and 'AI agents' in subnav('AI agents') and subnav('Light purple') == ''
    monkeypatch.setattr('parlaybot.dashboard_explain.RETIRED', set())
    assert 'Retired ideas' not in strategies_body(strategies(False), db.conn, cfg, NOW)


def test_agents_page_shows_last_answers_and_the_credit_problem(cfg, db):
    run = db.new_run('2026-12-02', 'paper')
    db.conn.execute("UPDATE runs SET created_at='2026-12-02T17:00:00+00:00' WHERE id=?", (run,))
    db.conn.execute("INSERT INTO agent_outputs(run_id,agent,attempt,file_hash,raw,error) VALUES(?,'judge',1,'h','{}',NULL),(?,'judge',2,'h','{}','bad')", (run, run))
    db.conn.execute("INSERT INTO llm_errors(run_id,agent,attempt,error_type,message,http_status,response_body,created_at) VALUES(?,'judge',1,'HTTP','Insufficient Balance',402,'','2026-12-02T17:23:00+00:00')", (run,))
    page = agents_body(cfg.base_dir, db.conn, NOW)
    assert 'Last answered Dec 2 · answers used: 1 · thrown out by the checks: 1' in page and 'out of credit' in page and 'Dec 2, 12:23 PM ET' in page
    assert page.count('<li class=card>') == 7 and agents_body(cfg.base_dir, sqlite3.connect(':memory:'), NOW)


def test_a_run_page_shows_its_own_results_and_stays_fast(db):
    import time
    from parlaybot.dashboard import render_run
    run = db.new_run('2026-12-02', 'paper')
    db.save_run_inputs(run, [{'id': 1, 'market_slug': 'm1', 'side': 'SIDE_BUY', 'title': 'One'}, {'id': 2, 'market_slug': 'm2', 'side': 'SIDE_BUY', 'title': 'Two'}], {}, '', [])
    with db.conn:
        db.conn.execute("INSERT INTO strategy_leg_filters(run_id,strategy,event_slug,market_slug,side,passed,details) VALUES(?,'A','e','m1','SIDE_BUY',1,'{}')", (run,))
        db.conn.executemany("INSERT INTO strategy_leg_filters(run_id,strategy,event_slug,market_slug,side,passed,details) VALUES(?,'A','e',?,'SIDE_BUY',1,'{}')", [(run + 1, f'x{i}') for i in range(6000)])
        db.conn.executemany("INSERT INTO evaluated_legs(observed_at,event_slug,market_slug,side,tip_time,actual,margin,settled_at) VALUES('t','e',?,'SIDE_BUY','t',?,2,'t')",
                            [('m1', 21), ('m2', 99)] + [(f'x{i}', 5) for i in range(6000)])
    start = time.monotonic()
    page = render_run(db.conn, run)
    assert time.monotonic() - start < 2 and 'actual 21' in page and 'actual 99' not in page
