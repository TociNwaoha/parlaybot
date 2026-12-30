import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from parlaybot import lines
from parlaybot.lines import collect, connect, due_games, parse_prop, quiet_until
from parlaybot.lines_page import move, render_lines, when
from parlaybot.pm_client import PMError

from .test_dashboard import _get, server  # noqa: F401

START = datetime(2026, 12, 29, 19, 2, tzinfo=timezone.utc)      # 2:02 PM ET
TIP = datetime(2026, 12, 30, 0, 0, tzinfo=timezone.utc)         # 7:00 PM ET on Dec 29


def quote(value):
    return None if value is None else {'value': str(value), 'currency': 'USD'}


def prop(slug='a', ask=.40, bid=.35, player='Josh Giddey', **extra):
    return {'slug': slug, 'title': f'{player} 20+ points', 'sportsMarketType': 'basketball_player_points', 'line': 20,
            'status': 'MARKET_STATUS_OPEN', 'closed': False, 'active': True, 'metadata': {'playerName': player},
            'bestAskQuote': quote(ask), 'bestBidQuote': quote(bid),
            'marketSides': [{'description': 'Yes', 'long': True, 'tradable': True},
                            {'description': 'No', 'long': False, 'tradable': True}], **extra}


class FakePM:
    def __init__(self, games):
        self.games = games          # slug -> (tip, markets or exception)
        self.calls = []
        self.list_error = None

    def _request(self, method, path, *, query=None, body=None, auth=False, retries=2):
        assert method == 'GET' and not auth and body is None
        self.calls.append(path)
        if path.startswith('/v2/leagues/'):
            if self.list_error:
                raise self.list_error
            return {'events': [{'slug': s, 'title': s.upper(), 'startTime': tip.isoformat(), 'marketCounts': {'numMarkets': 50}}
                               for s, (tip, _) in self.games.items()]}
        tip, markets = self.games[path.rsplit('/', 1)[1]]
        if isinstance(markets, Exception):
            raise markets
        if isinstance(markets, dict):
            return {'event': {'startTime': tip.isoformat(), **markets}}
        return {'event': {'startTime': tip.isoformat(), 'markets': markets}}


@pytest.fixture
def store(tmp_path):
    conn = connect(tmp_path / 'lines.db')
    yield conn
    conn.close()


def run(pm, conn, at):
    return collect(pm, 'nba', conn, now=at, sleep=lambda seconds: None)


def test_failed_game_keeps_the_others_and_backs_off(store):
    pm = FakePM({'bad': (TIP, PMError('GET: HTTP 503', 503)), 'good': (TIP, [prop()])})
    result = run(pm, store, START)
    assert result['games'] == 1 and result['props'] == 1 and len(result['failed']) == 1
    assert pm.calls.count('/v1/events/slug/bad') == 2       # one quick retry only
    run(pm, store, START + timedelta(minutes=5))
    run(pm, store, START + timedelta(minutes=10))
    # After the second failure the wait doubles, so the third pass leaves the bad game alone.
    assert pm.calls.count('/v1/events/slug/bad') == 4 and pm.calls.count('/v1/events/slug/good') == 3
    assert store.execute("SELECT COUNT(*) FROM line_checks WHERE error IS NOT NULL").fetchone()[0] == 2


def test_malformed_and_unexpected_replies_do_not_crash(store):
    pm = FakePM({'odd': (TIP, {'markets': 'nope'}), 'boom': (TIP, RuntimeError('x')), 'good': (TIP, [prop(), None, 'junk', {}])})
    result = run(pm, store, START)
    assert result['games'] == 1 and result['props'] == 1 and len(result['failed']) == 2


def test_known_games_survive_a_failed_list(store):
    pm = FakePM({'g': (TIP, [prop()])})
    run(pm, store, START)
    pm.list_error = PMError('GET: HTTP 500', 500)
    result = run(pm, store, START + timedelta(hours=1))
    assert result['games'] == 1 and result['failed'][0].startswith('game list')


def test_rate_limit_stops_the_pass_and_pauses(store):
    pm = FakePM({'a': (TIP, PMError('GET: HTTP 429', 429)), 'b': (TIP, [prop()])})
    result = run(pm, store, START)
    assert result['games'] == 0 and '/v1/events/slug/b' not in pm.calls and len(pm.calls) == 2
    assert run(pm, store, START + timedelta(minutes=5))['skipped'] == 'rate-limit pause'
    assert len(pm.calls) == 2
    pm.games['a'] = (TIP, [prop('x')])
    assert run(pm, store, START + timedelta(minutes=10))['games'] == 2


def test_empty_slate(store):
    pm = FakePM({})
    assert run(pm, store, START)['failed'] == []
    run(pm, store, START + timedelta(minutes=5))
    assert len(pm.calls) == 1        # no games: the list is asked for hourly, not every pass
    assert 'No NBA games are listed' in render_lines(store, now=START)
    assert 'No lines have been collected yet' in render_lines(None)


def test_polling_slows_for_distant_games(store):
    pm = FakePM({'near': (TIP, [prop('n')]), 'far': (START + timedelta(hours=40), [prop('f')]), 'later': (START + timedelta(days=5), [])})
    for minutes in range(0, 60, 5):
        run(pm, store, START + timedelta(minutes=minutes))
    assert pm.calls.count('/v1/events/slug/near') == 12
    assert pm.calls.count('/v1/events/slug/far') == 1
    assert '/v1/events/slug/later' not in pm.calls
    store.execute("UPDATE line_games SET listed_markets=1,next_due_at=NULL")
    assert [g['event_slug'] for g in due_games(store, START)] == ['near']


def test_prices_for_each_side_and_missing_prices(store):
    both = parse_prop(prop(ask=.4, bid=.35))
    assert both['yes_price'] == .4 and both['no_price'] == .65
    assert parse_prop(prop(bid=None))['no_price'] is None
    assert parse_prop(prop(ask='bad'))['yes_price'] is None
    assert parse_prop({'slug': 'x', 'sportsMarketType': 'basketball_team_full_game_spread'}) is None
    pm = FakePM({'g': (TIP, [prop(ask=None, bid=None)])})
    run(pm, store, START)
    assert '—' in render_lines(store, now=START)
    pm.games['g'] = (TIP, [prop(ask=.3)])
    run(pm, store, START + timedelta(minutes=5))
    row = store.execute('SELECT first_yes,first_yes_at FROM line_markets').fetchone()
    assert row['first_yes'] == .3 and row['first_yes_at'] > lines.stamp(START)


def test_history_is_drawn_from_the_first_check(store):
    run(FakePM({'g': (TIP, [prop()])}), store, START)
    assert 'd="M0.0 15.0H130.0"' in render_lines(store, now=START)


def test_only_changes_are_stored(store):
    pm = FakePM({'g': (TIP, [prop()])})
    for minutes in (0, 5, 10):
        run(pm, store, START + timedelta(minutes=minutes))
    assert store.execute('SELECT COUNT(*) FROM line_snapshots').fetchone()[0] == 1
    assert store.execute('SELECT COUNT(*) FROM line_checks').fetchone()[0] == 3
    pm.games['g'] = (TIP, [prop(bid=.36)])
    run(pm, store, START + timedelta(minutes=15))
    assert store.execute('SELECT COUNT(*) FROM line_snapshots').fetchone()[0] == 2


def test_movement_since_first_and_over_the_last_hour(store):
    pm = FakePM({'g': (TIP, [prop(ask=.40)])})
    at = START
    for minutes in range(0, 125, 5):
        ask = .40 if minutes < 30 else .46 if minutes < 100 else .43
        pm.games['g'] = (TIP, [prop(ask=ask)])
        at = START + timedelta(minutes=minutes)
        run(pm, store, at)
        if minutes == 30:
            early = render_lines(store, now=at)
    assert 'Last hour</span><span class=num>—' in early             # less than an hour of data
    page = render_lines(store, now=at)
    assert 'Since first</span><span class=num>▲ +3¢' in page        # 40 to 43
    assert 'Last hour</span><span class=num>▼ −3¢' in page          # 46 to 43
    assert 'low 40¢, high 46¢' in page
    assert move(.29, .29) == '0¢' and move(None, .2) == '—' and move(.335, .33) == '▲ +0.5¢'


def test_no_hourly_change_after_an_outage(store):
    pm = FakePM({'g': (TIP, [prop(ask=.40)])})
    run(pm, store, START)
    pm.games['g'] = (TIP, [prop(ask=.50)])
    later = START + timedelta(hours=3)
    run(pm, store, later)
    page = render_lines(store, now=later)
    assert 'Last hour</span><span class=num>—' in page and 'Since first</span><span class=num>▲ +10¢' in page


def test_evening_games_use_the_eastern_date(store):
    assert when(TIP) == 'Tue Dec 29, 7:00 PM ET'
    late = datetime(2026, 12, 30, 3, 30, tzinfo=timezone.utc)
    pm = FakePM({'late': (late, [prop()])})
    run(pm, store, START)
    # 12:30 AM ET on the 30th: the game that tipped at 10:30 PM on the 29th is still shown.
    now = datetime(2026, 12, 30, 5, 30, tzinfo=timezone.utc)
    run(pm, store, now)
    page = render_lines(store, now=now)
    assert 'Tue Dec 29, 10:30 PM ET' in page and 'Started' in page


def test_stale_closed_and_unlisted_are_labelled(store):
    pm = FakePM({'g': (TIP, [prop('a'), prop('b', player='Coby White')])})
    run(pm, store, START)
    assert 'out of date' not in render_lines(store, now=START + timedelta(minutes=10))
    assert 'These prices are out of date' in render_lines(store, now=START + timedelta(minutes=20))
    pm.games['g'] = (TIP, [prop('a')])
    run(pm, store, START + timedelta(minutes=5))
    assert 'Not listed now' in render_lines(store, now=START + timedelta(minutes=5))
    pm.games['g'] = (TIP, [])                       # an empty reply is distrusted, not taken as "all gone"
    assert run(pm, store, START + timedelta(minutes=10))['failed']
    pm.games['g'] = (TIP, {'markets': [prop('a', status='MARKET_STATUS_CLOSED')], 'closed': True})
    run(pm, store, START + timedelta(minutes=20))
    page = render_lines(store, now=START + timedelta(minutes=20))
    assert 'markets have closed' in page and '>Closed</span>' in page
    before = len(pm.calls)
    run(pm, store, START + timedelta(minutes=25))
    assert len(pm.calls) == before                  # a finished game is not asked about again


def test_untradable_side_is_marked(store):
    sides = [{'description': 'Yes', 'long': True, 'tradable': True}, {'description': 'No', 'long': False, 'tradable': False}]
    run(FakePM({'g': (TIP, [prop(marketSides=sides)])}), store, START)
    assert render_lines(store, now=START).count('can’t buy now') == 1


def test_quiet_windows_make_no_requests(store):
    pm = FakePM({'g': (TIP, [prop()])})
    for hour, minute, quiet in ((17, 9, False), (17, 10, True), (17, 29, True), (17, 30, False), (22, 40, True), (23, 0, False)):
        assert bool(quiet_until(datetime(2026, 12, 29, hour, minute, tzinfo=timezone.utc))) is quiet
    assert run(pm, store, datetime(2026, 12, 29, 17, 12, tzinfo=timezone.utc))['skipped'] == 'quiet window'
    assert pm.calls == []


def test_page_escapes_everything_from_polymarket(store):
    bad = '<img src=x onerror=alert(1)>"'
    pm = FakePM({'g"><b': (TIP, [prop(player=bad)])})
    run(pm, store, START)
    page = render_lines(store, game_slug='"><script>', stat='"><script>', now=START)
    assert '<img' not in page and '"><script>' not in page and 'g"><b' not in page
    assert '&lt;img src=x' in page


def test_route_needs_login_and_reads_only_the_lines_file(server, cfg):  # noqa: F811
    with pytest.raises(urllib.error.HTTPError) as error:
        _get(server + '/lines')
    assert error.value.code == 401
    login = ('admin', 'correct-horse-battery')
    page = _get(server + '/lines', *login).read().decode()
    assert 'No lines have been collected yet' in page and 'aria-current="page">Lines</a>' in page
    assert not lines.lines_db_path(cfg).exists()        # viewing never creates the file
    lines.lines_db_path(cfg).write_bytes(b'')           # caught before its tables exist
    assert 'could not be read' in _get(server + '/lines', *login).read().decode()
    conn = connect(lines.lines_db_path(cfg))
    now = datetime.now(timezone.utc)
    lines.save_games(conn, [{'slug': 'g', 'title': 'CHI vs ATL', 'startTime': (now + timedelta(hours=5)).isoformat()}], now)
    lines.save_detail(conn, conn.execute('SELECT * FROM line_games').fetchone(), {'markets': [prop()]}, now)
    conn.commit()
    conn.close()
    page = _get(server + '/lines?game=g', *login).read().decode()
    assert 'Josh Giddey' in page and '>20+ points<' in page


def test_collector_carries_no_credentials(monkeypatch, cfg):
    seen = {}
    monkeypatch.setattr(lines, 'collect', lambda pm, *args: seen.update(pm=pm) or {'failed': [], 'games': 0})
    monkeypatch.setenv('POLYMARKET_KEY_ID', 'id')
    monkeypatch.setenv('POLYMARKET_SECRET_KEY', 'secret')
    monkeypatch.setattr('parlaybot.config.load_config', lambda: cfg)
    assert lines.main() == 0
    assert seen['pm'].key_id == '' and seen['pm'].secret_key == ''
