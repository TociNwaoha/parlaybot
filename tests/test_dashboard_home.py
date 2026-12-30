"""The shared page frame, the home page's market section, and how it behaves without ESPN."""
import base64
import re
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest

from parlaybot import lines
from parlaybot.dashboard_home import gather_home, next_game, render_ticker, render_top
from parlaybot.dashboard_shell import CSS, NAV, SCRIPT
from parlaybot.dashboard_today import gather_today, render_parlay_card, render_today
from .test_dashboard import server  # noqa: F401

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def add_game(conn, slug, title, tip, props=0, last_ok=NOW, closed=0):
    conn.execute('INSERT INTO line_games(event_slug,title,tip_time,closed,prop_count,first_seen_at,last_ok_at) VALUES(?,?,?,?,?,?,?)',
                 (slug, title, lines.stamp(tip), closed, props, lines.stamp(NOW), lines.stamp(last_ok) if last_ok else None))


def add_line(conn, slug, name, first, price, player='Sample Player', status='open'):
    conn.execute('INSERT INTO line_markets(market_slug,event_slug,player,stat,line,title,yes_label,no_label,first_seen_at,first_yes,'
                 'last_seen_at,yes_price,no_price,yes_tradable,no_tradable,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,1,1,?)',
                 (name, slug, player, 'Points', 19.5, player + ' 20+ points', 'Yes', 'No', 'x', first, 'x', price, .5, status))


@pytest.fixture
def store(cfg):
    conn = lines.connect(lines.lines_db_path(cfg))
    yield conn
    conn.close()


def test_no_recorded_prices_is_an_empty_state(cfg):
    home = gather_home(cfg, NOW)
    assert home == {'games': [], 'moves': []}
    assert 'No games listed yet' in render_top(home, {}, NOW)


def test_unreadable_price_file_does_not_break_the_home_page(cfg):
    path = lines.lines_db_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('not a database')
    assert gather_home(cfg, NOW) == {'games': [], 'moves': []}


def test_next_game_skips_started_and_closed_games(cfg, store):
    add_game(store, 'started', 'A vs. B', NOW - timedelta(hours=1))
    add_game(store, 'closed', 'C vs. D', NOW + timedelta(hours=1), closed=1)
    add_game(store, 'next', 'LAL Lakers vs. PHX Suns', NOW + timedelta(hours=2), props=5)
    store.commit()
    home = gather_home(cfg, NOW)
    assert next_game(home, {}, NOW)['slug'] == 'next'
    page = render_top(home, {}, NOW)
    assert '<span>Lakers</span>' in page and '5 player props posted' in page
    assert f'data-countdown="{lines.stamp(NOW + timedelta(hours=2))}"' in page


def test_moves_leave_out_stale_closed_and_unmoved_prices(cfg, store):
    add_game(store, 'fresh', 'A vs. B', NOW + timedelta(hours=2), 9)
    add_game(store, 'stale', 'C vs. D', NOW + timedelta(hours=2), 9, last_ok=NOW - timedelta(hours=5))
    add_line(store, 'fresh', 'small', .50, .52)
    add_line(store, 'fresh', 'big', .50, .30)
    add_line(store, 'fresh', 'one-cent', .40, .41)
    add_line(store, 'fresh', 'flat', .50, .50)
    add_line(store, 'fresh', 'no-price', .50, None)
    add_line(store, 'fresh', 'shut', .50, .90, status='closed')
    add_line(store, 'stale', 'old', .10, .90)
    store.commit()
    home = gather_home(cfg, NOW)
    assert [(m['first_yes'], m['yes_price']) for m in home['moves']] == [(.50, .30), (.50, .52), (.40, .41)]
    assert render_ticker(home) == ''                    # three moves do not fill the strip
    page = render_ticker({'moves': home['moves'] * 2})
    assert '▼ −20¢' in page and '▲ +2¢' in page and 'Pause</button>' in page


def test_market_text_is_escaped(cfg, store):
    bad = '<img src=x onerror=bad>'
    add_game(store, 'g"><b', bad + ' vs. ' + bad, NOW + timedelta(minutes=5), 9)
    for number in range(4):
        add_line(store, 'g"><b', str(number), .2, .5, player=bad)
    store.commit()
    page = render_top(gather_home(cfg, NOW), {}, NOW)
    assert '<img' not in page and '&lt;img' in page and 'g"><b' not in page


def test_polymarket_games_stand_in_when_espn_fails(cfg, db, store):
    add_game(store, 'nba-lal-phx', 'LAL Lakers vs. PHX Suns', NOW + timedelta(minutes=1), 7)
    store.commit()
    day = (NOW + timedelta(minutes=1)).astimezone(lines.ET).date().isoformat()
    data = gather_today(db.conn)
    data.update(home=gather_home(cfg, NOW), selected_date=day,
                schedule={day: {'games': [], 'error': 'ESPN schedule unavailable (HTTP 403)'}})
    page = render_today(data, CSS, {'mode': 'PAPER'})
    card = page[page.index(f'<a class=game data-date="{day}"'):]
    assert 'LAL Lakers<br>PHX Suns' in card and '7 props posted' in card and '· 1 game<' in page
    data['home'] = {'games': [], 'moves': []}
    assert 'ESPN schedule unavailable (HTTP 403)' in render_today(data, CSS, {'mode': 'PAPER'})


def test_statuses_read_as_words_and_keep_the_code():
    card = render_parlay_card({'id': 3, 'status': 'PRICER_REJECTED', 'mode': 'paper', 'legs': [{'title': 'x', 'side': 'SIDE_SELL'}]})
    assert 'title="PRICER_REJECTED">Rejected on price · paper' in card and '<span>No</span>' in card


def test_every_page_shares_the_frame_and_the_honesty_note(server):  # noqa: F811
    auth = 'Basic ' + base64.b64encode(b'admin:correct-horse-battery').decode()
    for name, url in NAV:
        page = urllib.request.urlopen(urllib.request.Request(server + url, headers={'Authorization': auth}), timeout=5).read().decode()
        assert f'aria-current="page">{name}</a>' in page, url
        assert 'No strategy here has been shown to make a profit' in page and 'Paper mode' in page
        assert len(re.findall('<main', page)) == 1


def test_script_never_builds_html_from_text_and_motion_can_be_turned_off():
    assert not re.search(r'insertAdjacentHTML|document\.write|\.(inner|outer)HTML\s*=[^=]', SCRIPT)
    assert 'prefers-reduced-motion:reduce' in CSS and 'prefers-reduced-motion: reduce' in SCRIPT
