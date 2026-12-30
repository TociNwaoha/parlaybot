from datetime import timedelta

from parlaybot.dashboard import render_runs
from parlaybot.propwatch import collect, is_player_stat_market
from .conftest import NOW
from .test_slate import _pm


def test_counts_only_player_stat_market_types():
    assert is_player_stat_market({'sportsMarketType':'basketball_player_points', 'title':'Player points'})
    assert is_player_stat_market({'sportsMarketTypeV2':'SPORTS_MARKET_TYPE_PROP', 'title':'Player rebounds', 'metadata':{'playerName':'A'}})
    assert not is_player_stat_market({'sportsMarketTypeV2':'SPORTS_MARKET_TYPE_PROP', 'sportsMarketType':'basketball_game_race_to_points', 'title':'first to 110 points'})
    assert is_player_stat_market({'sportsMarketType':'basketball_player_blocks', 'title':'blocks'})


def test_collect_window_counts_and_missing_details(cfg, db):
    pm = _pm()
    pm.events.append({'slug':'late','title':'Too late','startTime':(NOW + timedelta(hours=37)).isoformat()})
    pm.events.append({'slug':'broken','title':'<script>','startTime':(NOW + timedelta(hours=1)).isoformat()})
    pm.details['broken'] = {}
    result = collect(pm, 'nba', db.conn, now=NOW)
    assert result == {'events':3,'detail_failures':1,'player_stat_markets':2}
    rows = db.conn.execute('select * from prop_availability order by id').fetchall()
    assert [r['prop_count'] for r in rows] == [1,1,None]
    assert rows[-1]['error'] == 'detail unavailable'
    page = render_runs(db.conn)
    assert '&lt;script&gt;' in page and '<script>' not in page
    assert 'first observed' in page and 'minutes before tip' in page
    assert 'details unavailable' in page


def test_first_seen_not_first_zero_observation(cfg, db):
    pm = _pm()
    now = NOW
    for detail in pm.details.values():
        detail['markets'] = [m for m in detail['markets'] if 'player' not in m.get('sportsMarketType','')]
    collect(pm, 'nba', db.conn, now=now)
    updated = _pm()
    collect(updated, 'nba', db.conn, now=now + timedelta(minutes=30))
    page = render_runs(db.conn)
    assert '330 minutes before tip' in page
