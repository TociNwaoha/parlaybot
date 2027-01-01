"""How strategies A, B and C decide, and how their picks are saved and settled. No test touches the network."""
import json
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from parlaybot import daily_picks as daily, light_purple_test as paper, pick_engine as engine
from parlaybot.chances import Estimator, fee
from parlaybot.light_purple_rules import Roster
from parlaybot.pick_engine import Form, Leg, Parlay, broken_rule, choose, judge_game, pair_ok, read_slate, relation, together
from parlaybot.strategy_phase1 import strategies
from parlaybot.team_ratings import ratings, win_chances

NOW = datetime(2026, 11, 21, 22, 52, tzinfo=timezone.utc)      # 5:52 PM ET
TIP = NOW + timedelta(hours=2)
RULES = {s.code: s for s in strategies(False)}


# ------------------------------------------------------------------ chances
def test_estimate_follows_past_ranges_and_newer_games_count_more():
    steady = Estimator('PTS', [(20, 24)] * 15)
    assert 19 < steady.average < 24 and steady.games == 15
    chances = [steady.at_least(n) for n in (0, 5, 10, 15, 20, 25, 30, 200)]
    assert chances == sorted(chances, reverse=True) and chances[0] == 1 and chances[-1] == 0
    assert steady.at_least(14.5) == steady.at_least(15)
    rising, falling = [(25, 29)] * 10 + [(10, 14)] * 10, [(10, 14)] * 10 + [(25, 29)] * 10
    assert Estimator('PTS', rising).average > Estimator('PTS', falling).average
    assert Estimator('PTS', [(0, math.inf)] * 9).games == 0        # nothing known is not counted as a game


def test_fee_is_the_published_formula():
    assert fee(.5, 1) == pytest.approx(.0275)
    assert fee(.5, 3) == pytest.approx(.5 * (.11 * .5 + .06 * .5 ** 4) + .6 * .5 ** 9 * .5)
    assert .029 < fee(.5, 2) < .031 and fee(.99, 2) < .02


def test_team_ratings_use_only_earlier_games():
    teams = [f'T{i}' for i in range(6)]
    games = [(f'2026-11-{day:02d}T00:00:00Z', a, b, 100 + 4 * i, 100 + 4 * j + 3) for day in range(1, 11)
             for i, a in enumerate(teams) for j, b in enumerate(teams) if (i + j + day) % 5 == 0 and i != j]
    tip = datetime(2026, 11, 20, tzinfo=timezone.utc)
    rating, edge, count = ratings(games, tip)
    assert sorted(rating, key=rating.get) == teams and edge > 0 and min(count.values()) >= 8
    chances = win_chances(games, 'T5', 'T0', tip)
    assert chances['T5'] > .75 and sum(chances.values()) == pytest.approx(1)
    assert win_chances(games, 'T3', 'T2', tip)['T3'] < win_chances(games, 'T2', 'T3', tip)['T3']      # the same teams, the other home court
    assert win_chances(games, 'T5', 'T0', datetime(2026, 11, 3, tzinfo=timezone.utc)) is None
    assert win_chances(games + [('2026-11-25T00:00:00Z', 'T0', 'T5', 200, 50)], 'T5', 'T0', tip) == chances


# ------------------------------------------------------------------ legs
FACTS = {'games': 20, 'hits10': 9, 'known10': 10, 'hits15': 13, 'known15': 15, 'recent': (5, 5), 'average': 24.0, 'top_two': ['PTS', 'PRA'], 'star': True}


@pytest.mark.parametrize('change,stat,line,favorite,margin,reason', [
    ({}, 'PTS', 15, 'Other', 4, None),
    ({'games': 9}, 'PTS', 15, 'Other', 4, 'too few games with a known result'),
    ({'hits10': 7}, 'PTS', 15, 'Other', 4, 'not cleared often enough lately'),
    ({'hits15': 10}, 'PTS', 15, 'Other', 4, 'not cleared often enough lately'),
    ({'recent': (3, 5)}, 'PTS', 15, 'Other', 4, 'missed recent team games'),
    ({'average': 17.0}, 'PTS', 15, 'Other', 4, 'line too close to the usual number'),
    ({'average': 14.0}, 'PTS', 10, 'Other', 4, 'not a main scorer'),
    ({'average': 5.0}, 'REB', 4, 'Other', 4, 'rebounds are not this player’s job'),
    ({'average': 3.0}, 'AST', 2, 'Other', 4, 'assists are not this player’s job'),
    ({'average': 8.0}, 'REB', 6, 'Other', 4, 'not one of the player’s two main stats'),
    ({}, 'PTS', 15, None, None, 'spread unknown'),
    ({}, 'PTS', 20, 'Mine', 9, 'team is a big favorite, so the star may sit late'),
    ({}, 'PTS', 15, 'Mine', 9, None),
    ({'star': False}, 'PTS', 20, 'Mine', 12, None),
    ({'back': ['Al Best']}, 'PTS', 15, 'Other', 4, 'a teammate who does the same job is just back'),
])
def test_each_rule_on_a_prop(change, stat, line, favorite, margin, reason):
    assert broken_rule({**FACTS, **change}, stat, line, 'Mine', 'forward', favorite, margin) == reason


def leg(market, ask=.80, player=None, stat='PTS', team='A', game='g1', star=True, starter=True, spread=.01):
    return Leg(market, 'SIDE_BUY', game, f'{game} title', TIP, team, ask, ask - spread, ask - spread / 2, player, stat if player else None, 15 if player else None,
               {'star': star, 'starter': starter, 'hits10': 9, 'known10': 10, 'hits15': 13, 'known15': 15, 'average': 22.0} if player else {'rated': True})


def test_a_parlay_never_costs_less_than_its_legs_and_related_legs_count():
    win, own, other = leg('w'), leg('p1', player='Al Best'), leg('p2', player='Bo Case', team='B')
    assert relation(win, own) > 0 > relation(win, other) and relation(own, other) == 0
    good, bad = Parlay('A', [win, own]), Parlay('A', [win, other])
    assert good.price > .64 and bad.price == pytest.approx(.64) and good.chance > bad.chance
    assert together([own, leg('p3', player='Al Best', stat='REB')]) > 1 == together([own, leg('p4', player='Cy Dunn', game='g2')])
    assert good.cost == pytest.approx(good.price + good.fee) and good.edge == pytest.approx(good.chance - good.cost)


def test_which_legs_may_sit_together():
    al, al_pra, bo = leg('1', player='Al Best'), leg('2', player='Al Best', stat='PRA'), leg('3', player='Bo Case', star=False, starter=False)
    assert not pair_ok('C', al, al_pra) and pair_ok('C', al, leg('4', player='Al Best', stat='AST'))
    assert not pair_ok('A', al, leg('5', player='Zed', game='g2')) and pair_ok('C', al, leg('5', player='Zed', game='g2'))
    assert not pair_ok('A', al, bo) and pair_ok('A', al, leg('6', player='Star Two')) and pair_ok('C', al, bo)
    assert not pair_ok('A', leg('7', player='Al Best', stat='REB'), leg('8', player='Bo Case', stat='REB'))
    assert not pair_ok('A', leg('w1'), leg('w2', team='B')) and not pair_ok('B', leg('w1'), leg('w1'))


# ------------------------------------------------------------------ choosing
def many(games=4, players=5):
    legs = [leg(f'w{g}', .70, game=f'g{g}') for g in range(games)]
    return legs + [leg(f'p{g}-{n}', .78 + n * .02, player=f'P{chr(97 + g)} {chr(97 + n) * 3}', stat=('PTS', 'PRA', 'REB', 'AST', 'PTS')[n], game=f'g{g}', team='A' if n % 2 else 'B')
                   for g in range(games) for n in range(players)]


@pytest.mark.parametrize('code', 'ABC')
def test_choices_follow_the_strategy_and_never_repeat(code):
    s, legs, made, seen = RULES[code], many(), [], set()
    first = choose(s, legs, made, s.max_picks)
    assert 0 < len(first) <= s.max_picks
    for _ in range(4):
        found = choose(s, legs, made, 3)
        for p in found:
            assert s.min_legs <= len(p.legs) <= s.max_legs and s.min_combo_price <= p.price <= s.max_combo_price + 1e-9
            assert p.keys not in seen and all(s.min_leg_price <= x.ask <= s.max_leg_price for x in p.legs)
            seen.add(p.keys)
            made.append(p.keys)
            games = [x.game for x in p.legs]
            if code == 'A':
                assert len(set(games)) == 1 and any(x.player and x.facts['star'] for x in p.legs)
            if code == 'B':
                assert len(set(games)) == len(games) and not any(x.player for x in p.legs)
            if code == 'C':
                assert all(x.player for x in p.legs) and max(map(games.count, games)) <= s.max_legs_per_game
    assert choose(s, [], made, 3) == [] and choose(s, legs, made, 0) == []


def test_same_game_picks_are_spread_over_the_games_and_use_a_winner_once():
    found = choose(RULES['A'], many(), (), 12)
    winners = [x.key for p in found for x in p.legs if x.player is None]
    assert len({p.legs[0].game for p in found[:4]}) == 4 and len(found) > 4 and winners and len(winners) == len(set(winners))


# ------------------------------------------------------------------ reading a day
GAMES = [(f'g{i}', f'2026-11-{i:02d}T00:30:00Z', f'2026-11-{i:02d}T03:00:00Z', 'Aces', 'Bears') for i in range(1, 19)]


def around(game, player, team, stat, low, high):
    return [(game, player, team, stat, low, 1), (game, player, team, stat, high + 1, 0)]


PROPS = sum([around(g[0], 'Al Best', 'Aces', 'PTS', 22, 26) + around(g[0], 'Al Best', 'Aces', 'REB', 3, 4) + around(g[0], 'Al Best', 'Aces', 'AST', 6, 7)
             + around(g[0], 'Bo Case', 'Bears', 'PTS', 20, 24) + around(g[0], 'Bo Case', 'Bears', 'REB', 9, 11) for g in GAMES], [])


def market(slug, kind, ask, bid, sides, **more):
    return {'slug': slug, 'sportsMarketType': kind, 'status': 'MARKET_STATUS_OPEN', 'active': True, 'closed': False, 'comboEnabled': True,
            'bestAskQuote': {'value': str(ask)}, 'bestBidQuote': {'value': str(bid)}, 'marketSides': sides, **more}


def prop(slug, player, team, stat, line, ask, **more):
    kind = {'PTS': 'points', 'REB': 'rebounds', 'AST': 'assists', 'PRA': 'points_rebounds_assists'}[stat]
    return market(slug, 'basketball_player_' + kind, ask, round(ask - .01, 2), [{'long': True, 'team': {'name': team}, 'tradable': True}],
                  line=line, title=f'{player} {line}+ {kind}', metadata={'playerName': player}, **more)


def event(slug, tip, **more):
    sides = [{'long': True, 'team': {'name': 'Aces'}, 'tradable': True}, {'long': False, 'team': {'name': 'Bears'}, 'tradable': True}]
    spread = {**market(slug + '-sp', 'basketball_team_full_game_spread', .5, .49, [{'description': '-3.5', 'team': {'name': 'Aces'}, 'quote': '.5'},
                                                                                 {'description': '+3.5', 'team': {'name': 'Bears'}, 'quote': '.51'}])}
    return {'slug': slug, 'title': 'Aces vs. Bears', 'startTime': tip.strftime('%Y-%m-%dT%H:%M:%SZ'), 'teams': [{'name': 'Aces'}, {'name': 'Bears'}],
            'markets': [market(slug + '-ml', 'basketball_team_full_game_winner', .62, .61, sides), spread,
                        prop(slug + '-1', 'Al Best', 'Aces', 'PTS', 15, .85), prop(slug + '-2', 'Al Best', 'Aces', 'AST', 4, .82), prop(slug + '-3', 'Bo Case', 'Bears', 'REB', 7, .80),
                        prop(slug + '-4', 'Bo Case', 'Bears', 'PTS', 15, .84), prop(slug + '-5', 'Al Best', 'Aces', 'PTS', 25, .40), prop(slug + '-6', 'New Guy', 'Aces', 'PTS', 5, .80),
                        prop(slug + '-7', 'Al Best', 'Aces', 'PTS', 14, .86, status='MARKET_STATUS_SUSPENDED')], **more}


class Reader:
    """Stands in for Polymarket's public pages. `books` replaces the order book of a market: (offers, bids)."""

    def __init__(self, *events, settled=None, down=False, books=None):
        self.events, self.settled, self.down, self.books = {e['slug']: e for e in events}, settled or {}, down, books or {}

    def polymarket(self, path, **params):
        if self.down:
            raise paper.SourceError('https://gateway.polymarket.us' + path + ': HTTP 503', 503)
        if path == '/v1/events':
            return {'events': [e for e in self.events.values() if params['startTimeMin'] <= e['startTime'] <= params['startTimeMax']] if params['offset'] == 0 else []}
        slug, kind = re.fullmatch(r'/v1/markets/(.+)/(settlement|book)', path).groups()
        if kind == 'book':
            shown = {m['slug']: m for e in self.events.values() for m in e['markets']}
            offers, bids = self.books.get(slug) or ([(shown[slug]['bestAskQuote']['value'], 100)], [(shown[slug]['bestBidQuote']['value'], 100)])
            level = lambda rows: [{'px': {'value': str(p)}, 'qty': str(q)} for p, q in rows]
            return {'marketData': {'offers': level(offers), 'bids': level(bids)}}
        if slug not in self.settled:
            raise paper.SourceError(slug, 404)
        return {'settlement': self.settled[slug]}

    def event(self, slug):
        return self.events[slug]


def game(n, tip=TIP, **more):
    return event(f'nba-{chr(96 + n) * 3}-bbb-2026-11-21', tip, **more)


@pytest.fixture
def site(cfg, db):
    """A data folder with the season so far and today's injury list."""
    path = Path(cfg.base_dir) / 'data' / 'light-purple' / 'light_purple.db'
    path.parent.mkdir(parents=True)
    conn = paper.connect(path)
    with conn:
        conn.executemany('INSERT INTO light_purple_games(slug,start_time,finished,away,home,final) VALUES(?,?,?,?,?,1)', GAMES)
        conn.executemany('INSERT INTO light_purple_props VALUES(?,?,?,?,?,?,?)', [(f'm{i}', *row) for i, row in enumerate(PROPS)])
        conn.execute('INSERT INTO light_purple_reports VALUES(?,?,?)', ('2026-11-21', '2026-11-21T22:15:00+00:00', json.dumps(
            [['Al Best', 'Aces', 'PG', None], ['Bo Case', 'Bears', 'C', None], ['New Guy', 'Aces', 'SF', None]])))
    conn.close()
    return cfg


def test_one_game_is_judged_from_past_results_only(site):
    form, page = Form(daily.load_history(site), NOW), game(1)
    roster = daily.injury_list(site, NOW)[1]
    judge = lambda **kw: judge_game('g', 't', TIP, list(engine.open_props(page)), list(engine.open_winners(page)), form, **{'roster': roster, 'favorite': 'Aces', 'margin': 3.5, **kw})
    legs = {x.market.rsplit('-', 1)[1]: x for x in judge()}
    assert set(legs) == {'ml', '1', '2', '3', '4'}
    assert legs['1'].facts['hits10'] == 10 and legs['1'].facts['star'] and .8 < legs['1'].own < 1
    same, cheap = judge()[1].own, game(1)
    for m in cheap['markets']:
        m['bestAskQuote'], m['bestBidQuote'] = {'value': '.60'}, {'value': '.58'}
    page = cheap
    assert judge()[1].own == same                                   # the price never changes our own number
    hurt = Roster([['Al Best', 'Aces', 'PG', 'Questionable'], ['Bo Case', 'Bears', 'C', None]])
    assert {x.player for x in judge(roster=hurt)} == {None, 'Bo Case'}


def test_only_open_games_of_the_day_are_read(site):
    early, late = NOW.replace(hour=17), NOW + timedelta(hours=3)
    reader = Reader(game(1), game(2, late), game(3, NOW + timedelta(minutes=5)), game(4, live=True), game(5, NOW + timedelta(days=1)), game(6, NOW - timedelta(hours=3), ended=True))
    history = daily.load_history(site)
    read = lambda now, **kw: read_slate(reader, lambda check: Form(history, check), daily.injury_list(site, now), now, **kw)
    slate = read(NOW)
    assert [g['slug'][4:7] for g in slate.games] == ['aaa', 'bbb'] and slate.day.isoformat() == '2026-11-21' and not slate.problems and slate.later == 0
    assert slate.dropped['too few games with a known result'] == 2 and slate.dropped['price outside 55¢ to 93¢'] == 2
    slate = read(early, day=slate.day, until=NOW + timedelta(minutes=8))
    assert [g['slug'][4:7] for g in slate.games] == ['ccc'] and slate.later == 2
    slate = read(NOW + timedelta(days=5))
    assert slate.games == [] and daily.nothing_fits(slate, []) == 'No games are open for picks right now.'


def test_without_a_fresh_injury_list_there_are_no_player_props(site):
    later = NOW + timedelta(days=2)
    assert daily.injury_list(site, NOW + timedelta(days=1)) and daily.injury_list(site, later) is None
    slate = daily.read_prices(site, daily.DB(site.db_path), Reader(event('nba-aaa-bbb-2026-11-23', later + timedelta(hours=1))), later)
    assert all(x.player is None for x in slate.legs) and 'injury list' in daily.nothing_fits(slate, [])


def test_a_leg_costs_what_twenty_contracts_really_cost():
    reader = Reader(game(1), books={'thin': ([(.80, .3), (.90, 40)], [(.79, 5)]), 'empty': ([(.80, 19)], [(.79, 500)]), 'ml': ([(.62, 500)], [(.61, 10), (.60, 100)])})
    line = lambda market, side='SIDE_BUY': Leg(market, side, 'g', 't', TIP, 'A', .80, .79, .9)
    assert engine.real_price(reader, line('thin')) == pytest.approx((.80, (.3 * .80 + 19.7 * .90) / 20))
    assert engine.real_price(reader, line('empty')) is None                           # one short of twenty
    assert engine.real_price(reader, line('ml', 'SIDE_SELL')) == pytest.approx((.39, (10 * .39 + 10 * .40) / 20))
    leg = line('thin')
    assert leg.price == .80
    leg.pay = .898
    assert leg.price == .898 and leg.value == pytest.approx(leg.chance / .898)


def test_picks_use_the_real_price_and_skip_what_is_not_for_sale(site, db):
    page = game(1)
    dust, gone, normal = (f"{page['slug']}-{n}" for n in (1, 2, 3))
    reader = Reader(page, books={dust: ([(.85, .01), (.95, 500)], [(.84, 500)]), gone: ([(.82, 2)], [(.81, 500)])})
    slate = daily.read_prices(site, db, reader, NOW)
    assert {dust, gone, normal} <= {x.market for x in slate.legs}
    engine.price_legs(reader, RULES['C'], slate)
    left = {x.market: x.pay for x in slate.legs if x.player}
    assert gone not in left and slate.dropped['not enough for sale'] == 1 and left[dust] == pytest.approx(.95, abs=.001) and left[normal] == pytest.approx(.80)
    assert not {dust, gone} & {x.market for x in engine.pool(RULES['C'], slate.legs)}          # 95 cents is over the 93 cent limit
    daily.make_day(site, db, reader, NOW, 'evening')
    used = {x['market_slug']: x['market_price'] for r in db.by_status('PRACTICE') for x in db.legs(r['id'])}
    assert used and not {dust, gone} & set(used)


def test_a_price_that_moved_since_the_page_was_read_is_not_a_bargain(site, db):
    page = game(1)
    moved = page['slug'] + '-1'                                                       # 85 cents on the page
    slate = daily.read_prices(site, db, Reader(page), NOW)
    engine.price_legs(Reader(page, books={moved: ([(.75, 500)], [(.74, 500)])}), RULES['C'], slate)
    leg = next(x for x in slate.legs if x.market == moved)
    assert leg.ask == leg.pay == .75 and leg.chance < .85 and leg.value == pytest.approx(leg.chance / .75)


def test_requests_are_spaced_out_even_with_several_threads(monkeypatch):
    now, sent = [100.0], []
    monkeypatch.setattr(daily.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(daily.time, 'sleep', lambda s: sent.append(round(s, 3)))
    monkeypatch.setattr(paper.PublicReader, 'get', lambda self, *a, **k: {})
    reader = daily.FastReader()
    for _ in range(4):
        reader.get('x')
    assert sent == [0, .056, .111, .167] and daily.FastReader.RATE < 25


def test_legs_are_dropped_when_a_teammate_with_the_same_job_is_just_back():
    def legs(missed, tip=TIP):
        rows = [(g, p, t, st, line, yes) for g, p, t, st, line, yes in PROPS if p == 'Al Best']
        for g in GAMES:
            if g[0] not in missed:
                rows += around(g[0], 'Cy Dunn', 'Aces', 'PTS', 17, 21) + around(g[0], 'Cy Dunn', 'Aces', 'REB', 8, 10) + around(g[0], 'Cy Dunn', 'Aces', 'AST', 1, 2)
        dropped = Counter()
        found = engine.judge_game('g', 'Aces vs. Bears', tip, [('m1', 'PTS', 15, 'Al Best', 'Aces', .85, .84), ('m2', 'AST', 4, 'Al Best', 'Aces', .85, .84), ('m3', 'PTS', 15, 'Cy Dunn', 'Aces', .85, .84)],
                                  [], Form(paper.History(GAMES, rows), NOW), None, 'Bears', 6, None, dropped)
        return {x.market for x in found}, dropped['a teammate who does the same job is just back']
    assert legs(()) == ({'m1', 'm2', 'm3'}, 0)
    assert legs(('g18',)) == ({'m2', 'm3'}, 1)                       # points are both players' job, assists are not Cy Dunn's
    assert legs(('g17',)) == ({'m2', 'm3'}, 1) and legs(('g10',)) == ({'m1', 'm2', 'm3'}, 0)
    assert legs(('g18',), TIP + timedelta(days=3)) == ({'m1', 'm2', 'm3'}, 0)


def test_a_close_game_leaves_the_winner_out_of_the_same_game_parlay():
    price = lambda ask, margin: engine.judge_game('g', 't', TIP, [], [('w', 'SIDE_BUY', 'Aces', ask, ask - .01)], Form(paper.History([], []), NOW), None, 'Aces', margin)
    assert engine.pool(RULES['A'], price(.60, 4)) == [] != engine.pool(RULES['A'], price(.66, 4.5)) and len(engine.pool(RULES['B'], price(.60, 4))) == 1
    assert price(.91, 12) == [] != price(.90, 12)


# ------------------------------------------------------------------ saving, clicking, settling
def test_daily_picks_are_saved_as_practice_and_the_bot_leaves_them_alone(site, db):
    reader = Reader(game(1), game(2))
    runs = daily.make_day(site, db, reader, NOW, 'evening').values()
    rows = [dict(r) for r in db.conn.execute('SELECT * FROM parlays')]
    assert sum(r['made'] for r in runs) == len(rows) and {r['strategy'] for r in rows} == {'A', 'B', 'C'}
    assert all((r['status'], r['mode'], r['variant'], r['cost_usd']) == ('PRACTICE', 'paper', 'rules', 10) and r['fill_qty'] == pytest.approx(10 / r['needs_to_hit'], abs=.01) for r in rows)
    assert db.by_status('PENDING', 'APPROVED', 'FILLED') == [] and db.open_count() == 0 and db.stake_since('2000') == 0
    al = next(x for r in rows for x in db.legs(r['id']) if x['title'] == 'Al Best 4+ assists')
    assert 'Did it in 10 of the last 10 games' in al['why'] and json.loads(al['filter_snapshot'])['engine'] == engine.ENGINE_VERSION and al['event_slug'].startswith('nba-')
    again = daily.make_day(site, db, reader, NOW + timedelta(minutes=5), 'evening')
    assert len({tuple(sorted((x['market_slug'], x['side']) for x in db.legs(r['id']))) + (r['strategy'],) for r in db.by_status('PRACTICE')}) == len(db.by_status('PRACTICE'))
    assert again['A']['made'] <= RULES['A'].max_picks


def test_generated_picks_never_repeat_and_do_not_touch_the_daily_record(site, db):
    reader, made = Reader(game(1), game(2)), []
    for _ in range(3):
        state = daily.generate(site, db, reader, NOW, 'A')
        made.append(state['made'])
    keys = [frozenset((x['market_slug'], x['side']) for x in db.legs(r['id'])) for r in db.by_status('PRACTICE')]
    assert sum(made) == len(keys) == len(set(keys)) > 0
    clean = daily.make_day(site, db, reader, NOW, 'evening')['A']['made']
    first = {frozenset((x['market_slug'], x['side']) for x in db.legs(r['id'])) for r in db.by_status('PRACTICE') if r['variant'] == 'rules' and r['strategy'] == 'A'}
    assert clean == len(first) and first & set(keys)               # the daily picks are the same ones as without any clicks
    while state['made']:
        state = daily.generate(site, db, reader, NOW, 'A')
    assert state['note'] in ('Every parlay that fits the rules has been picked already.', f'That is the limit: {daily.MOST_A_DAY} generated picks a day for one strategy.')


def test_the_early_run_leaves_picks_for_the_evening(site, db):
    noon = NOW.replace(hour=16, minute=30)
    games = [game(1, NOW.replace(hour=20)), game(2, NOW.replace(hour=20, minute=30)), *(game(n, TIP) for n in range(3, 9))]
    early = daily.make_day(site, db, Reader(*games), noon, 'early')
    assert {code: r['made'] for code, r in early.items()} == {'A': 1, 'C': 1, 'B': 0} and all(r['later'] == 6 for r in early.values())
    late = daily.make_day(site, db, Reader(*games), NOW, 'evening')
    assert {code: r['made'] for code, r in late.items()} == {'A': 4, 'C': 2, 'B': 1}


def test_a_source_that_does_not_answer_is_reported(site, db):
    waits = []
    assert daily.make_day(site, db, Reader(down=True), NOW, 'evening', waits.append) == {} and len(waits) == 3
    assert daily.last_run(db.conn, 'A', 'rules')['note'] == daily.NO_ANSWER
    assert daily.generate(site, db, Reader(down=True), NOW, 'C')['note'] == daily.NO_ANSWER and db.by_status('PRACTICE') == []


def test_a_run_that_breaks_halfway_keeps_what_it_made_and_never_doubles(site, db):
    reader, waits = Reader(game(1), game(2)), []
    answer = reader.polymarket

    def polymarket(path, **params):                # A and C are done, then the first try to price the winners for B fails
        if path.endswith('-ml/book') and not waits:
            raise paper.SourceError(path, 503)
        return answer(path, **params)
    reader.polymarket = polymarket
    runs = daily.make_day(site, db, reader, NOW, 'evening', waits.append)
    assert len(waits) == 1 and runs['A']['made'] > 0 and runs['B']['made'] == 1
    made = {code: sum(p['strategy'] == code for p in db.by_status('PRACTICE')) for code in 'ABC'}
    assert made['B'] == 1 and daily.last_run(db.conn, 'A', 'rules')['made'] == made['A'] > 0 and made['A'] <= RULES['A'].max_picks


def test_the_kill_switch_stops_picks(site, db):
    Path(site.kill_file).write_text('x')
    assert daily.generate(site, db, Reader(game(1)), NOW, 'A') | {'at': 0} == {'at': 0, 'day': '2026-11-21', 'made': 0, 'note': 'The kill switch is on, so no picks are made.', 'later': 0}


def test_results_come_in_leg_by_leg(site, db):
    daily.make_day(site, db, Reader(game(1)), NOW, 'evening')
    pick = next(r for r in db.by_status('PRACTICE') if r['strategy'] == 'A')
    slugs, reader, after = [x['market_slug'] for x in db.legs(pick['id'])], Reader(), NOW + timedelta(hours=5)
    assert daily.settle(db, Reader(settled=dict.fromkeys(slugs, 1)), NOW) == {'legs': 0, 'closed': 0, 'problem': None}      # not started yet
    reader.settled = {slugs[0]: 1}
    daily.settle(db, reader, after)
    assert db.get(pick['id'])['status'] == 'PRACTICE'
    reader.settled = dict.fromkeys(slugs, 1)
    daily.settle(db, reader, after)
    won = db.get(pick['id'])
    assert (won['status'], won['outcome']) == ('SETTLED', 'WON') and won['pnl_usd'] == pytest.approx(10 / won['needs_to_hit'] - 10, abs=.02)


@pytest.mark.parametrize('values,outcome,paid', [((0, None), 'LOST', 0), ((1, .5), 'VOID', .5), ((.5, .5), 'VOID', .25)])
def test_lost_and_partly_paid_picks(site, db, values, outcome, paid):
    run = db.new_run('2026-11-21', 'paper')
    pid = db.insert_parlay(run, {'mode': 'paper', 'status': 'PRACTICE', 'strategy': 'A', 'variant': 'rules', 'spec_version': engine.ENGINE_VERSION, 'tip_time': TIP.isoformat(),
                                 'fill_qty': 20, 'cost_usd': 10}, [{'market_slug': f's{i}', 'side': 'SIDE_BUY'} for i in range(2)])
    reader = Reader(settled={f's{i}': v for i, v in enumerate(values) if v is not None})
    assert daily.settle(db, reader, NOW + timedelta(hours=6))['closed'] == 1
    row = db.get(pid)
    assert (row['status'], row['outcome'], row['payout_usd'], row['pnl_usd']) == ('SETTLED', outcome, 20 * paid, 20 * paid - 10)


def test_the_no_side_of_a_winner_market_is_read_the_right_way_round(db):
    run = db.new_run('2026-11-21', 'paper')
    pid = db.insert_parlay(run, {'mode': 'paper', 'status': 'PRACTICE', 'strategy': 'B', 'variant': 'rules', 'spec_version': engine.ENGINE_VERSION, 'tip_time': TIP.isoformat(),
                                 'fill_qty': 16, 'cost_usd': 10}, [{'market_slug': 'ml', 'side': 'SIDE_SELL'}])
    daily.settle(db, Reader(settled={'ml': 0}), NOW + timedelta(hours=6))
    assert db.get(pid)['outcome'] == 'WON'


def test_scores_are_read_once_and_then_only_the_newest(db):
    done = event('nba-aaa-bbb-2026-11-18', datetime(2026, 11, 18, 0, 30, tzinfo=timezone.utc), ended=True, score='101-99')
    reader, asked = Reader(done), []
    listing = reader.polymarket
    reader.polymarket = lambda path, **params: asked.append(params.get('startTimeMin')) or listing(path, **params)
    daily.refresh_scores(db, reader, NOW)
    assert [tuple(r)[2:] for r in db.conn.execute('SELECT * FROM season_scores')] == [('Aces', 'Bears', 101, 99)] and asked[0].startswith('2026-10-20')
    asked.clear()
    daily.refresh_scores(db, reader, NOW + timedelta(hours=1))
    assert asked == []
    daily.refresh_scores(db, reader, NOW + timedelta(hours=7))
    assert asked[0].startswith('2026-11-17')


# ------------------------------------------------------------------ the button and the timers
class Process:
    def __init__(self, *args, **kwargs):
        self.args, self.code, self.killed = args[0], None, False

    def poll(self):
        return self.code

    def kill(self):
        self.killed, self.code = True, -9

    def wait(self):
        return self.code


def test_the_button_runs_once_at_a_time_and_gives_up_on_a_stuck_run(cfg):
    clock, started = [0], []
    button = daily.Button(cfg, lambda *a, **k: started.append(Process(*a, **k)) or started[-1], lambda: clock[0])
    assert not button.busy('A') and not button.failed('A')
    button.press('A')
    button.press('A')
    assert len(started) == 1 and started[0].args[-2:] == ['generate', 'A'] and button.busy('A') and not button.busy('C')
    started[0].code = 0
    assert not button.busy('A') and not button.failed('A')
    button.press('A')
    clock[0] = daily.TOO_LONG + 1
    assert not button.busy('A') and started[1].killed and button.failed('A')


def test_the_timers_run_when_the_pages_say_they_do():
    units = Path(__file__).resolve().parent.parent / 'deploy'
    for part, at in (('early', daily.EARLY), ('evening', daily.EVENING)):
        assert f'OnCalendar=*-*-* {at:%H:%M}:00 America/New_York' in (units / f'parlaybot-picks-{part}.timer').read_text()
        assert f'parlaybot.daily_picks make {part}' in (units / f'parlaybot-picks-{part}.service').read_text()
    assert 'parlaybot.daily_picks settle' in (units / 'parlaybot-picks-settle.service').read_text()
    assert daily.main(['make', 'noon']) == daily.main([]) == daily.main(['generate', 'D']) == 2
