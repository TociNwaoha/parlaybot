"""The Strategies pages: the explanation, today's picks, and the Generate picks button."""
import base64
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest

from parlaybot import daily_picks as daily
from parlaybot import pick_engine as engine
from parlaybot.dashboard_explain import gather_status, strategies_body
from parlaybot.dashboard_today import gather_parlays, gather_today, render_parlay_card, render_parlays
from parlaybot.performance import gather_performance, render_performance
from parlaybot.strategy_page import daily_words, record_words, render_strategy
from .test_core import _insert
from .test_dashboard import server  # noqa: F401
from .test_picks import NOW, TIP, Reader, game, site  # noqa: F401


def page(db, code='A', now=NOW, **kw):
    return render_strategy(db.conn, code, 'tok"en', now=now, **kw)


@pytest.mark.parametrize('code,name,words', [('A', 'Same-game parlay', 'Two to five picks from one NBA game'), ('B', 'Game winners', 'One to three teams to win'), ('C', 'Prop parlay', 'Two to six player props')])
def test_each_strategy_is_explained_with_its_picks_and_a_button(site, db, code, name, words):  # noqa: F811
    daily.make_day(site, db, Reader(game(1), game(2)), NOW, 'evening')
    title, body, refresh = page(db, code)
    assert title == name and words in body and 'No AI makes these choices' in body and refresh > 60
    order = [body.index(x) for x in ('href="#generate"', '<h2>How it picks', '<h2>Picks for today', '<h2>Generate picks', '<h2>How it is doing', 'All of its rules')]
    assert order == sorted(order) and body.count('<article') >= 1 and 'Practice only: nothing is bet' in body
    assert f'action="/strategies/{code.lower()}/generate"' in body and 'value="tok&quot;en"' in body and 'disabled' not in body
    assert 'Has to hit' in body and 'Chance' in body and 'On average' in body and 'Not started' in body
    assert 'Tried on December’s games' in body and 'points is off for practice picks' in body and 'proves nothing yet' in body and ' he ' not in body and 'his ' not in re.sub(r'[Tt]his ', '', body)


def test_generated_picks_come_in_sets_newest_first(site, db):  # noqa: F811
    reader = Reader(game(1), game(2))
    daily.generate(site, db, reader, NOW, 'A')
    db.conn.execute("UPDATE parlays SET created_at=?", ((NOW - timedelta(minutes=30)).isoformat(),))
    daily.generate(site, db, reader, NOW, 'A')
    db.conn.execute("UPDATE parlays SET created_at=? WHERE run_id=(SELECT MAX(id) FROM runs)", (NOW.isoformat(),))
    body = page(db)[1]
    assert body.index('Made at 5:52 PM ET, for today') < body.index('<summary>Made at 5:22 PM ET, for today') and 'Generate 3 more' in body
    assert 'due at' not in body and 'Today’s picks are being made right now' in body


def test_the_button_says_what_is_happening(site, db):  # noqa: F811
    assert 'Making picks…' in page(db, busy=True)[1] and 'disabled' in page(db, busy=True)[1] and page(db, busy=True)[2] == 5
    assert 'did not work' in page(db, failed=True)[1]
    daily.generate(site, db, Reader(down=True), NOW, 'A')
    assert daily.NO_ANSWER in page(db)[1] and daily.NO_ANSWER not in page(db, now=NOW + timedelta(hours=1))[1]


def test_the_page_says_how_old_the_injury_list_is(site, db):  # noqa: F811
    saved = daily.injuries_as_of(site, NOW)
    assert saved == '2026-11-21T22:15:00+00:00' and daily.injuries_as_of(site, NOW + timedelta(days=3)) is None
    assert 'list saved Nov 21, 5:15 PM ET.' in page(db, injuries=saved)[1] and 'not in it yet' not in page(db, injuries=saved)[1]
    assert 'not in it yet' in page(db, injuries=saved, now=NOW + timedelta(hours=12))[1]
    assert 'player props are off' in page(db)[1] and 'njur' not in page(db, 'B')[1]
    daily.make_day(site, db, Reader(game(1)), NOW, 'evening')
    assert 'Injuries checked on the list saved Nov 21, 5:15 PM ET.' in page(db)[1] and 'njur' not in page(db, 'B')[1]


def test_unknown_games_are_not_counted_as_misses_in_the_words():
    leg = lambda known, hits15: engine.Leg('m', 'SIDE_BUY', 'g', 't', TIP, 'A', .8, .79, .8, 'Al Best', 'PTS', 15, {'hits10': 8, 'known10': 9, 'hits15': hits15, 'known15': known, 'average': 21.4})
    assert daily.leg_reason(leg(15, 12)) == 'Did it in 8 of the last 10 games and 12 of the last 15. Usually gets about 21.'
    assert daily.leg_reason(leg(13, 11)) == 'Did it in 11 of the 13 recent games we know the result of. Usually gets about 21.'


def test_a_day_without_picks_says_why(site, db):  # noqa: F811
    at = lambda hour, minute=0: datetime(2026, 11, 21, hour + 5, minute, tzinfo=timezone.utc)
    assert 'come at 5:52 PM ET' in daily_words(db.conn, 'A', at(9)) and 'picked at 11:30 AM ET' in daily_words(db.conn, 'A', at(9))
    assert 'being made right now' in daily_words(db.conn, 'A', at(17, 55)) and 'did not come' in daily_words(db.conn, 'A', at(18, 30))
    daily.make_day(site, db, Reader(), at(17, 52), 'evening')
    assert daily_words(db.conn, 'A', at(18, 30)) == 'Checked at 5:52 PM ET. No games are open for picks right now.'
    assert 'come at 5:52 PM ET' in daily_words(db.conn, 'A', at(9) + timedelta(days=1))
    assert daily_words(None, 'A', at(9))


def test_results_are_counted_since_the_rebuild_and_apart_from_the_old_picks(site, db):  # noqa: F811
    old = _insert(db, site, status='PRICER_REJECTED')
    db.update(old, strategy='A', outcome='LOST', variant='single', spec_version=14)
    daily.make_day(site, db, Reader(game(1)), NOW, 'evening')
    first = next(p for p in db.by_status('PRACTICE') if p['strategy'] == 'A')
    slugs = [leg['market_slug'] for leg in db.legs(first['id'])]
    daily.settle(db, Reader(settled={slugs[0]: 0}), NOW + timedelta(hours=5))
    body = page(db, now=NOW + timedelta(hours=5))[1]
    assert re.search(r'0 won, \d lost: −\$\d0\.00 on \$\d0 of practice bets', body) and '1 parlay, 0 would have won and 1 would have lost' in body
    assert 'Missed' in body and 'pill lost' in body and '%)' not in body                      # no percentages on a handful of results
    table = render_performance(gather_performance(db.conn, 'paper', variant='rules'))
    assert ' · missed' in table and 'result unavailable' not in table and 'Final score unavailable' not in table
    assert record_words({'made': 40, 'done': 40, 'won': 20, 'lost': 19, 'open': 0, 'profit': -3.5, 'bet': 400}) == '20 won (50%), 19 lost, 1 partly paid: −$3.50 on $400 of practice bets'
    assert record_words({'made': 0}) == 'none yet'


def test_the_same_card_is_used_on_the_other_pages_and_names_are_escaped(site, db):  # noqa: F811
    daily.make_day(site, db, Reader(game(1)), NOW, 'evening')
    db.conn.execute("UPDATE legs SET player='<b>Al</b>' WHERE player='Al Best'")
    card = render_parlay_card(gather_today(db.conn, NOW)['today_parlays'][0])
    assert 'Has to hit' in card and 'AI' not in card and 'Telegram' not in card and '<b>Al</b>' not in card
    found, total = gather_parlays(db.conn, variant='rules', status='placed', limit=40, now=NOW)
    listed = render_parlays(found, variant='rules')
    assert total == len(found) == db.conn.execute('SELECT COUNT(*) FROM parlays').fetchone()[0] and '<option value="rules" selected>Daily picks' in listed and 'Council' not in listed
    results = render_performance(gather_performance(db.conn, 'paper', variant='rules'))
    assert 'Generated' in results and 'Old AI picks' in results and 'Council</a>' not in results and 'OPEN' in results


def test_overview_and_status_line(site, db):  # noqa: F811
    states = lambda now=NOW: {name: (tone, state, text) for tone, name, state, text in gather_status(site, db.conn, now)}['Parlay picks']
    assert states()[1] == 'Not started' and 'No picks for today yet' in strategies_body(db.conn, site, NOW)
    daily.make_day(site, db, Reader(game(1)), NOW, 'evening')
    made = len(db.by_status('PRACTICE'))
    assert states() == ('good', 'Running', f'{made} picked by the last run, Nov 21, 5:52 PM ET.') and states(NOW + timedelta(days=2))[:2] == ('bad', 'Stopped')
    daily.make_day(site, db, Reader(down=True), NOW + timedelta(days=1), 'evening', lambda s: None)
    assert states(NOW + timedelta(days=1))[1:] == ('Running', f'Last checked Nov 22, 5:52 PM ET. {daily.NO_ANSWER}')
    body = strategies_body(db.conn, site, NOW)
    assert all(f'href="/strategies/{code}"' in body for code in 'abc') and '1 pick for today' in body and body.index('Light purple') > body.index('Prop parlay')
    assert strategies_body(None, None, NOW)


def test_the_button_needs_the_pages_own_token(server, monkeypatch):  # noqa: F811
    pressed = []
    monkeypatch.setattr('parlaybot.daily_picks.Button.press', lambda self, code: pressed.append(code))
    login = {'Authorization': 'Basic ' + base64.b64encode(b'admin:correct-horse-battery').decode()}

    def ask(path, token=None, headers=login):
        data = urllib.parse.urlencode({'csrf': token}).encode() if token else None
        try:
            return urllib.request.urlopen(urllib.request.Request(server + path, data=data, headers=headers), timeout=5)
        except urllib.error.HTTPError as error:
            return error
    assert ask('/strategies/a/generate', 'bad', {}).status == 401 and ask('/strategies/a/generate', 'bad').status == 403
    assert ask('/strategies/d').status == ask('/strategies/d/generate', 'bad').status == ask('/run', 'bad').status == 404 and pressed == []
    html = ask('/strategies/c').read().decode()
    reply = ask('/strategies/c/generate', re.search(r'name=csrf value="([^"]+)"', html).group(1))
    assert reply.status == 200 and reply.url.split('#')[0].endswith('/strategies/c') and pressed == ['C']
    assert 'aria-current="page">Strategies' in html and 'Run picker' not in html
