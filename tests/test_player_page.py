"""The player page: ranges stay ranges, and a change is only called clear when it must be one."""
from datetime import timedelta

from parlaybot.dashboard_shell import subnav
from parlaybot.player_page import change, find, render_player, span
from parlaybot.prop_board import gather_board, render_board
from .test_dashboard_explain import NOW, _history, _lines


def test_ranges_read_plainly():
    assert [span(v) for v in ((15, 19), (20, None), (4, 4), None)] == ['15–19', '20+', '4', '?']


def test_a_change_is_clear_only_when_the_ranges_cannot_overlap():
    side = lambda low, high, games=10: {'PTS': {'games': games, 'low': low, 'high': high, 'about': low, 'open_games': 0}}
    judge = lambda now, before: change({'last10': now, 'before_last10': before}, 'PTS')
    assert judge(side(13.7, 18.1), side(19.1, 22.2)) == 'down' and judge(side(20, None), side(12, 15)) == 'up'
    assert judge(side(14, 20), side(19, 22)) == 'same' and judge(side(20, 25), side(12, None)) == 'same'
    assert judge(side(20, 25), None) is None and judge(side(20, 25, 3), side(1, 2)) is None


def test_player_page_shows_games_and_tonights_line(cfg):
    _lines(cfg, [('Jo Hot', 'Points', 15, .8), ('New Guy', 'Points', 15, .6)])
    _history(cfg, {'Jo Hot': [True] * 10 + [False] * 10, 'Jo <b>Cold</b>': [False] * 6})
    board = gather_board(cfg, NOW)
    assert '/player?name=Jo+Hot' in render_board(board) and '/player?name=New+Guy' not in render_board(board)
    title, page = render_player(cfg, board, 'jo hot', 'nonsense')
    assert title == 'Jo Hot' and 'Last 20 games' in page and '15+' in page and '80¢' in page and 'Clearly up' in page and page.count('data-tip=') == 20
    title, page = render_player(cfg, board, 'jo')
    assert title == 'Players' and 'More than one player matches' in page and 'Jo &lt;b&gt;Cold' in page and '<b>Cold' not in page
    assert 'No open lines' in render_player(cfg, {'rows': []}, 'Jo Hot')[1]
    assert 'Clearly up lately' in page and 'about 15' in page
    assert 'No saved games for “&lt;i&gt;”' in render_player(cfg, board, '<i>')[1]
    assert find(['Jo Hot', 'Al Cold'], 'cold') == 'Al Cold' and find(['Jo Hot'], '') is None


def test_player_page_without_data_and_in_the_menu(cfg):
    title, page = render_player(cfg, gather_board(cfg, NOW), 'Anyone')
    assert title == 'Players' and 'No saved games' in page
    assert 'Players' in subnav('Prop board') and 'aria-current=page>Players' in subnav('Players')
