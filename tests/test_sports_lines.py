import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from parlaybot import lines, lines_page, sports_data, sports_lines
from parlaybot.pm_client import PMError
from parlaybot.sports_data import available_sports, load_sport
from parlaybot.sports_lines import collect, connect, due_games, parse_market, sports_db_path

from .test_lines import FakePM as NbaPM, prop as nba_prop

NOW = datetime(2026, 12, 30, 19, 3, tzinfo=timezone.utc)        # 2:03 PM ET
SOON = NOW + timedelta(hours=2)
RAVENS, BENGALS = 'Baltimore Ravens', 'Cincinnati Bengals'
VILLA, LIVERPOOL = 'Aston Villa FC', 'Liverpool FC'


def quote(value):
    return None if value is None else {'value': str(value), 'currency': 'USD'}


def market(slug, kind, title, ask=.40, bid=.35, line=None, yes=('Yes', None), no=('No', None), player=None, **extra):
    side = lambda label, team, long: {'description': label, 'long': long, 'tradable': True, 'team': team and {'name': team}}
    return {'slug': slug, 'title': title, 'sportsMarketType': kind, 'line': line, 'status': 'MARKET_STATUS_OPEN',
            'closed': False, 'active': True, 'metadata': {'playerName': player} if player else {},
            'bestAskQuote': quote(ask), 'bestBidQuote': quote(bid),
            'marketSides': [side(*yes, True), side(*no, False)], **extra}


def nfl_markets(ask=.40):
    return [market('ml', 'football_team_full_game_winner', 'BAL Ravens vs CIN Bengals', yes=('Ravens', RAVENS), no=('Bengals', BENGALS)),
            market('sp', 'football_team_full_game_spread', f'{BENGALS} wins by over 6.5 points', line=6.5,
                   yes=('+6.50', RAVENS), no=('-6.50', BENGALS)),
            market('to', 'football_team_full_game_total', 'Over 44.5 total points', line=44.5, yes=('Over', None), no=('Under', None)),
            market('tt', 'football_team_points_full_game_total', f'{RAVENS} over 20.5 total points', line=20.5),
            market('py', 'football_player_passing_yards', 'Joe Burrow 250+ passing yards', ask=ask, line=250, player='Joe Burrow'),
            market('half', 'football_team_first_half_spread', 'first half', line=3.5),
            market('score', 'football_game_exact_margin', 'BAL Ravens by 15+')]


def soccer_markets():
    kind = 'soccer_team_full_time_winner'
    return [market('liv', kind, 'Liverpool FC (Reg. Time)', ask=.38, yes=('Yes', LIVERPOOL), no=('No', LIVERPOOL)),
            market('tie', kind, 'Tie (Reg. Time)', ask=.26),
            market('ast', kind, 'Aston Villa FC (Reg. Time)', ask=.39, yes=('Yes', VILLA), no=('No', VILLA)),
            market('ex', 'soccer_game_exact_score', 'AST wins 2-0')]


class FakePM:
    def __init__(self, nfl=None, soccer=None):
        self.lists = {'/v2/leagues/nfl/events': nfl or {}, '/v2/sports/soccer/events': soccer or {}}
        self.calls, self.list_errors = [], {}

    def _request(self, method, path, *, query=None, body=None, auth=False, retries=2):
        assert method == 'GET' and not auth and body is None and retries == 0
        self.calls.append(path)
        if path in self.lists:
            if path in self.list_errors:
                raise self.list_errors[path]
            everything = [{'slug': slug, 'title': 'Aston Villa FC vs. Liverpool FC' if slug.startswith('epl') else slug,
                           'startTime': start.isoformat(), 'marketCounts': {'numMarkets': 3}}
                          for slug, (start, _) in self.lists[path].items()]
            return {'events': everything[query['offset']:query['offset'] + query['limit']]}
        slug = path.removeprefix('/v1/events/slug/')
        start, markets = next(games[slug] for games in self.lists.values() if slug in games)
        if isinstance(markets, Exception):
            raise markets
        extra = markets if isinstance(markets, dict) else {'markets': markets}
        return {'event': {'startTime': start.isoformat(), **extra}}

    def details(self):
        return [path.rsplit('/', 1)[1] for path in self.calls if path.startswith('/v1/')]


@pytest.fixture
def store(cfg):
    conn = connect(sports_db_path(cfg))
    yield conn
    conn.close()


def run(pm, conn, at=NOW, **extra):
    return collect(pm, conn, now=at, sleep=lambda seconds: None, **extra)


def both(**extra):
    return FakePM({'nfl-bal-cin': (SOON, nfl_markets())}, {'epl-ast-liv': (SOON, soccer_markets())}, **extra)


# --- reading markets

def test_market_kinds_and_what_is_left_out():
    parsed = [parse_market('nfl', m) for m in nfl_markets()]
    assert [p and p['kind'] for p in parsed] == ['moneyline', 'spread', 'total', 'total', 'prop', None, None]
    assert parsed[0]['yes_label'] == 'Ravens' and parsed[0]['no_label'] == 'Bengals'
    assert parsed[0]['yes_price'] == .40 and parsed[0]['no_price'] == .65
    assert (parsed[4]['player'], parsed[4]['stat'], parsed[4]['line']) == ('Joe Burrow', 'Passing yards', 250)


def test_spread_names_the_side_yes_really_buys():
    spread = parse_market('nfl', nfl_markets()[1])       # Polymarket's own title names the Bengals here
    assert spread['yes_label'] == 'Baltimore Ravens +6.5'
    assert spread['no_label'] == 'Cincinnati Bengals −6.5'
    assert spread['title'].startswith('Baltimore Ravens +6.5')


def test_soccer_draw_is_its_own_row():
    rows = [parse_market('soccer', m) for m in soccer_markets()]
    assert [r and r['title'] for r in rows] == ['Liverpool FC win (90 min)', 'Draw (90 min)', 'Aston Villa FC win (90 min)', None]


def test_unknown_player_stat_and_odd_names_are_kept():
    new = parse_market('nfl', market('x', 'football_player_punt_yards', 'A B 40+ punt yards', player='A B'))
    assert new['stat'] == 'Punt yards'
    assert parse_market('nfl', market('n', 'football_player_first_touchdown', 'No Touchdown Scored'))['player'] == 'No touchdown'
    assert parse_market('soccer', market('g', 'soccer_player_first_goal', 'Ronald Araújo', player='Ronald Araújo'))['title'] == 'Ronald Araújo first goal'
    assert parse_market('nfl', {'slug': 'b'}) is None and parse_market('nfl', 'junk') is None


# --- collecting

def test_collects_both_sports_and_saves_changes_only(store):
    pm = both()
    first = run(pm, store)
    assert (first['requests'], first['games'], first['markets'], first['snapshots'], first['failed']) == (4, 2, 8, 8, [])
    assert run(pm, store, NOW + timedelta(minutes=5))['snapshots'] == 0
    pm.lists['/v2/leagues/nfl/events']['nfl-bal-cin'] = (SOON, nfl_markets(ask=.45))
    assert run(pm, store, NOW + timedelta(minutes=10))['snapshots'] == 1
    row = store.execute("SELECT first_yes,yes_price FROM line_markets WHERE market_slug='py'").fetchone()
    assert tuple(row) == (.40, .45)
    assert tuple(store.execute("SELECT prop_count,market_count FROM line_games WHERE sport='nfl'").fetchone()) == (1, 5)


def test_only_followed_soccer_leagues(store):
    pm = FakePM(soccer={'epl-ast-liv': (SOON, soccer_markets()), 'thai1-a-b': (SOON, soccer_markets())})
    run(pm, store)
    assert pm.details() == ['epl-ast-liv']


def test_one_failure_does_not_cost_the_rest(store):
    pm = both()
    pm.list_errors['/v2/leagues/nfl/events'] = PMError('down', 503)
    result = run(pm, store)
    assert result['games'] == 1 and 'nfl game list' in result['failed'][0]
    pm.list_errors.clear()
    pm.lists['/v2/sports/soccer/events']['epl-ast-liv'] = (SOON, PMError('broken', 500))
    result = run(pm, store, NOW + timedelta(minutes=5))
    assert result['games'] == 1 and result['failed'][0].startswith('epl-ast-liv')
    game = store.execute("SELECT failures,next_due_at FROM line_games WHERE sport='soccer'").fetchone()
    assert game['failures'] == 1 and game['next_due_at'] > lines.stamp(NOW + timedelta(minutes=5))


def test_empty_reply_keeps_saved_markets(store):
    pm = both()
    run(pm, store)
    pm.lists['/v2/leagues/nfl/events']['nfl-bal-cin'] = (SOON, [])
    assert 'markets missing' in run(pm, store, NOW + timedelta(minutes=5))['failed'][0]
    assert store.execute("SELECT COUNT(*) FROM line_markets WHERE status='open'").fetchone()[0] == 8


def test_rate_limit_stops_and_pauses(store):
    pm = both()
    pm.lists['/v2/leagues/nfl/events']['nfl-bal-cin'] = (SOON - timedelta(hours=1), PMError('slow down', 429))
    result = run(pm, store)
    assert result['failed'] == ['rate limited: pass stopped'] and pm.details() == ['nfl-bal-cin']
    assert run(pm, store, NOW + timedelta(minutes=5))['skipped'] == 'rate-limit pause'


@pytest.mark.parametrize('hour,minute,quiet', [(17, 9, False), (17, 10, True), (17, 29, True), (17, 30, False),
                                               (22, 39, False), (22, 40, True), (22, 59, True), (23, 0, False)])
def test_quiet_windows(store, hour, minute, quiet):
    pm = both()
    result = run(pm, store, datetime(2026, 12, 30, hour, minute, tzinfo=timezone.utc))
    assert (result['skipped'] == 'quiet window') is quiet and bool(pm.calls) is not quiet


def test_checks_less_often_when_no_game_is_near(store):
    pm = FakePM({'nfl-near': (NOW + timedelta(hours=2), nfl_markets()), 'nfl-later': (NOW + timedelta(hours=20), soccer_markets()),
                 'nfl-far': (NOW + timedelta(days=5), []), 'nfl-beyond': (NOW + timedelta(days=9), [])},
                {'epl-far': (NOW + timedelta(days=5), [])})
    run(pm, store)
    assert sorted(pm.details()) == ['nfl-far', 'nfl-later', 'nfl-near']
    due = lambda minutes: sorted(g['event_slug'] for g in due_games(store, NOW + timedelta(minutes=minutes)))
    assert due(5) == ['nfl-near'] and due(10) == ['nfl-later', 'nfl-near'] and due(60) == ['nfl-far', 'nfl-later', 'nfl-near']


def test_slow_pass_does_not_push_a_game_past_its_turn(store):
    pm = FakePM({'nfl-later': (NOW + timedelta(hours=20), nfl_markets())})
    run(pm, store)
    game = store.execute('SELECT * FROM line_games').fetchone()
    late = NOW + timedelta(minutes=2)
    sports_lines.save_detail(store, game, {'markets': nfl_markets()}, late, NOW)
    assert len(due_games(store, NOW + timedelta(minutes=10))) == 1


def test_finished_game_closes_and_is_left_alone(store):
    pm = FakePM({'nfl-bal-cin': (SOON, nfl_markets())})
    run(pm, store)
    pm.lists['/v2/leagues/nfl/events']['nfl-bal-cin'] = (SOON, {'markets': [], 'ended': True})
    run(pm, store, NOW + timedelta(hours=5, minutes=30))
    assert {r[0] for r in store.execute('SELECT status FROM line_markets')} == {'closed'}
    assert due_games(store, NOW + timedelta(hours=6)) == []


def test_time_budget(store):
    ticks = iter([0, 0, 999, 999, 999])
    result = run(both(), store, clock=lambda: next(ticks))
    assert result['games'] == 1 and 'time budget' in result['failed'][0]


# --- what the page reads

def test_new_sports_show_only_with_prices(cfg, store):
    assert [s['code'] for s in available_sports(cfg, NOW)] == ['nba']
    run(FakePM(soccer={'epl-ast-liv': (SOON, soccer_markets())}), store)
    assert available_sports(cfg, NOW) == [{'code': 'nba', 'name': 'NBA'}, {'code': 'soccer', 'name': 'Soccer'}]


def test_sport_with_game_lines_but_no_props(cfg, store):
    run(both(), store)
    data = load_sport(cfg, 'soccer', now=NOW)
    assert data['game']['prop_count'] == 0 and data['game']['market_count'] == 3
    assert (data['game']['league'], data['game']['state'], data['game']['stale']) == ('Premier League', 'Upcoming', False)
    assert [m['title'] for m in data['markets']] == ['Aston Villa FC win (90 min)', 'Draw (90 min)', 'Liverpool FC win (90 min)']
    assert data['stats'] == ['Result'] == [data['stat']]


def test_history_last_hour_and_order(cfg, store):
    pm = FakePM({'nfl-bal-cin': (SOON, nfl_markets(ask=.40))})
    run(pm, store)
    pm.lists['/v2/leagues/nfl/events']['nfl-bal-cin'] = (SOON, nfl_markets(ask=.48))
    later = NOW + timedelta(hours=1)
    run(pm, store, later)
    data = load_sport(cfg, 'nfl', 'nfl-bal-cin', 'Passing yards', later)
    assert data['stats'] == ['Moneyline', 'Spread', 'Total', 'Team total', 'Passing yards']
    yards = data['markets'][-1]
    assert yards['history'] == [(NOW, .40), (later, .48)] and yards['hour_ago_yes'] == .40 and data['hour_ago_at'] == NOW
    assert data['markets'][0]['history'] == []          # only the chosen stat carries its history
    assert all(m['history'] for m in load_sport(cfg, 'nfl', stat='all', now=later)['markets'])


def test_old_prices_are_marked(cfg, store):
    run(both(), store)
    game = load_sport(cfg, 'nfl', now=NOW + timedelta(minutes=40))['game']
    assert game['stale'] and game['state'] == 'Out of date' and 'last good update' in game['warning']


def test_same_club_spelled_two_ways(cfg, store):
    pm = FakePM(soccer={'epl-ast-liv': (SOON, [market('a', 'soccer_team_full_time_winner', 'x', yes=('Yes', 'Áston Villa FC')),
                                              market('t', 'soccer_team_full_time_winner', 'Tie')])})
    run(pm, store)
    assert load_sport(cfg, 'soccer', now=NOW)['markets'][0]['title'].startswith('Áston')


@pytest.mark.parametrize('problem', ['missing', 'empty', 'damaged', 'locked'])
def test_database_trouble_leaves_nba_alone(cfg, problem):
    path = sports_db_path(cfg)
    lock = None
    if problem == 'empty':
        path.write_bytes(b'')
    elif problem == 'damaged':
        path.write_bytes(b'not a database' * 500)
    elif problem == 'locked':
        connect(path).close()
        lock = sqlite3.connect(path, isolation_level=None)
        lock.execute('PRAGMA journal_mode=DELETE')
        lock.execute('BEGIN EXCLUSIVE')
    nba = lines.connect(lines.lines_db_path(cfg))
    lines.collect(NbaPM({'nba-a': (SOON, [nba_prop()])}), 'nba', nba, now=NOW, sleep=lambda seconds: None)
    nba.close()
    assert available_sports(cfg, NOW) == [{'code': 'nba', 'name': 'NBA'}]
    data = load_sport(cfg, 'nfl', now=NOW)
    assert data['games'] == data['markets'] == [] and (data['error'] is None) is (problem == 'missing')
    assert load_sport(cfg, 'nba', now=NOW)['markets'][0]['player'] == 'Josh Giddey'
    if lock:
        lock.close()


def test_nothing_saved_yet_is_not_an_error(cfg):
    data = load_sport(cfg, 'nba', now=NOW)
    assert data['games'] == [] and data['error'] is None
    assert load_sport(cfg, 'cricket', now=NOW)['sport'] == 'nba'


# --- NBA stays as it was

def test_nba_rows_and_page_do_not_change(cfg):
    path = lines.lines_db_path(cfg)
    conn = lines.connect(path)
    pm = NbaPM({'nba-a': (SOON, [nba_prop(), nba_prop('b', ask=.6, player='Coby White')])})
    lines.collect(pm, 'nba', conn, now=NOW, sleep=lambda seconds: None)
    dump = lambda: list(conn.iterdump())
    rows, page = dump(), lines_page.lines_body(cfg, {})
    render = lambda: lines_page.render_lines(conn, now=NOW)
    fixed = render()
    sports = connect(sports_db_path(cfg))
    run(both(), sports)
    sports.close()
    load_sport(cfg, 'nba', now=NOW)
    available_sports(cfg, NOW)
    assert dump() == rows and render() == fixed and 'Josh Giddey' in fixed and page
    assert sports_db_path(cfg) != path
    data = load_sport(cfg, 'nba', now=NOW)
    assert {m['title'] for m in data['markets']} == {'Josh Giddey 20+ points', 'Coby White 20+ points'}
    assert all(m['kind'] == 'prop' for m in data['markets']) and data['game']['market_count'] == 2
    conn.close()


def test_no_order_code_in_the_new_modules():
    for module in (sports_lines, sports_data):
        source = Path(module.__file__).read_text()
        assert not any(word in source for word in ("'POST'", 'create_rfq', 'accept_quote', 'create_combo', 'auth=True'))
    assert "PolymarketUS('', ''" in Path(sports_lines.__file__).read_text()
