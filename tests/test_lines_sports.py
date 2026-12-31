"""Other sports on the /lines page. Names and prices are invented; the shape is sports_data.load_sport()'s."""
import sys
from datetime import timedelta
from types import ModuleType, SimpleNamespace

import pytest

import parlaybot
from parlaybot import lines
from parlaybot.lines_page import lines_body, render_sport
from .test_lines import START as NOW

SPORTS = [{'code': 'nba', 'name': 'NBA'}, {'code': 'nfl', 'name': 'NFL'}, {'code': 'soccer', 'name': 'Soccer'}]


def market(number, stat, title, kind='prop', player='Game lines', yes='Yes', no='No', price=.4, **extra):
    return {'id': number, 'kind': kind, 'market_slug': f'm{number}', 'player': player, 'stat': stat, 'line': None, 'title': title,
            'yes_label': yes, 'no_label': no, 'first_yes': .3, 'yes_price': price, 'no_price': .62, 'yes_tradable': 1, 'no_tradable': 1,
            'status': 'open', 'history': [(NOW - timedelta(hours=2), .3), (NOW, price)], 'hour_ago_yes': .35, **extra}


def load(sport='nfl', stat='', markets=(), **extra):
    game = {'event_slug': 'g1', 'title': 'AAA Hawks vs. BBB Bears', 'tip_time': lines.stamp(NOW + timedelta(hours=3)), 'closed': 0,
            'prop_count': 0, 'market_count': len(markets), 'last_ok_at': lines.stamp(NOW), 'league': 'NFL' if sport == 'nfl' else 'Test League'}
    stats = list(dict.fromkeys(m['stat'] for m in markets))
    return {'sport': sport, 'name': 'NFL' if sport == 'nfl' else 'Soccer', 'stat_order': stats, 'list_ok_at': NOW, 'list_stale': False,
            'games': [game], 'game': game, 'stats': stats, 'stat': stat or (stats[0] if stats else ''), 'markets': list(markets),
            'hour_ago_at': None, 'error': None, **extra}


def test_game_lines_use_team_names_and_kickoff():
    page = render_sport(load(stat='all', markets=[
        market(1, 'Moneyline', 'AAA Hawks vs BBB Bears', 'moneyline', yes='Hawks', no='Bears'),
        market(2, 'Spread', 'Ayville Hawks −3.5 or Beeville Bears +3.5', 'spread', yes='Ayville Hawks −3.5', no='Beeville Bears +3.5', line=-3.5),
        market(3, 'Spread', 'Ayville Hawks 0 or Beeville Bears 0', 'spread', yes='Ayville Hawks 0', no='Beeville Bears 0', line=0)]), SPORTS, NOW)
    assert 'Buy Hawks<' in page and 'Buy Bears<' in page and 'Kickoff' in page and 'Tip-off' not in page
    assert '>Buy −3.5<' in page and '>Buy +3.5<' in page and 'Ayville Hawks −3.5 or' in page
    assert '3 lines' in page and '>Buy Ayville Hawks 0<' in page and '▲ +10¢' in page and '▲ +5¢' in page
    assert 'sport=nfl' in page


def test_soccer_result_keeps_its_given_order_and_names_the_league():
    rows = [market(i, 'Result', t, 'moneyline') for i, t in enumerate(('Zed City win', 'Draw', 'Alpha Town win'), 1)]
    page = render_sport(load('soccer', markets=rows), SPORTS, NOW)
    assert page.index('>Zed City win') < page.index('>Draw') < page.index('>Alpha Town win')
    assert 'Test League' in page and 'data-sport=soccer' in page


def test_empty_broken_and_hostile_data():
    assert 'No lines are posted' in render_sport(load(), SPORTS, NOW)
    none = {'games': [], 'game': None}
    assert 'No NFL games are listed' in render_sport(load(**none), SPORTS, NOW)
    assert 'could not be read' in render_sport(load(**none, error='DatabaseError'), SPORTS, NOW)
    assert 'out of date' in render_sport(load(list_stale=True, list_ok_at=None), SPORTS, NOW)
    assert '<b>x' not in render_sport(load(markets=[market(1, '<b>x', '<b>x', player='<b>x', yes='<b>x')]), SPORTS, NOW)


@pytest.fixture
def cfg(tmp_path):
    return SimpleNamespace(db_path=tmp_path / 'parlaybot.db', base_dir=tmp_path)


def use(monkeypatch, sports):
    module = ModuleType('parlaybot.sports_data')
    module.available_sports = lambda cfg: sports
    module.load_sport = lambda cfg, sport, game='', stat='': load(sport, markets=[market(1, 'Moneyline', 'A vs B', 'moneyline')])
    monkeypatch.setitem(sys.modules, 'parlaybot.sports_data', module)
    monkeypatch.setattr(parlaybot, 'sports_data', module, raising=False)


def test_switcher_only_offers_sports_with_games(monkeypatch, cfg):
    use(monkeypatch, SPORTS)
    page = lines_body(cfg, {'sport': ['nfl']})
    assert 'aria-label="Sport"' in page and 'aria-current=true>NFL</a>' in page
    assert 'aria-current=true>NBA</a>' in lines_body(cfg, {})
    use(monkeypatch, SPORTS[:1])
    page = lines_body(cfg, {'sport': ['nfl']})
    assert 'aria-label="Sport"' not in page and 'data-sport=nba' in page


def test_nba_page_works_without_the_sports_module(monkeypatch, cfg):
    monkeypatch.setitem(sys.modules, 'parlaybot.sports_data', None)
    monkeypatch.delattr(parlaybot, 'sports_data', raising=False)
    page = lines_body(cfg, {'sport': ['nfl']})
    assert 'No lines have been collected yet' in page and 'aria-label="Sport"' not in page
