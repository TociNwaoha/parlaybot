"""How strategies A, B and C decide. Plain code and public pages: no AI, no ESPN, no login, and no way to place an order.

  1. Read every open line of the day's games from Polymarket's public pages.
  2. Drop the lines that break the strategy's rules, and count why.
  3. Work out each line's chance: mostly the market's price, and a little from the player's or team's earlier results.
  4. Look up what each line really costs. The price shown is often for a leftover of a few cents, so every line is
     priced for CONTRACTS of it from its order book.
  5. Try every combination the strategy allows and keep the ones that give back the most for what they cost.

The rules come from docs/STRATEGY-SPEC.md. The settings were chosen on past games: docs/research/pick-engine-v1.md.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from itertools import combinations

from .chances import MIN_GAMES, STATS, Estimator, fee, from_odds, odds
from .hit_count_rules import cleared, plain_name
from .light_purple_rules import ET, NORMS
from .light_purple_test import OPEN, list_games, moment, number, prop_rows, spread_now

ENGINE_VERSION = 15                     # follows spec v1.4, stored as 14 on older parlays
BEFORE_TIP = timedelta(minutes=10)
LEG_PRICES = (.55, .93)                 # no leg outside this in any strategy
WINNER_MOST = .90                       # and no team to win above this
HITS_10, HITS_15 = .8, .73              # Toci's rule: 8 of the last 10 and 11 of the last 15
CUSHION = .85                           # the line is at most 85% of the player's usual number
BIG_FAVORITE, BLOWOUT_CUSHION = 9, .75
REBOUNDS, ASSISTS, OTHER_ASSISTS, POINTS = 7, 4, 6.5, 15
CLOSE_GAME = 4                          # A leaves out the team to win when the spread is this small
RECENT, RECENT_NEEDED = 5, 4            # had settled lines in at least 4 of the team's last 5 games
JUST_BACK = timedelta(days=5)           # a teammate who missed a game this recently and is listed again is "just back"
STARTERS = 5
CONTRACTS = 20                          # a $10 parlay pays about $20, so this many of each leg have to be for sale
OWN_WEIGHT = .25                        # how much our own number counts in the chance. The market's price is the rest: it was the better judge
# How strongly two legs of one game go together, measured on this season's results.
SAME_PLAYER, SCORER_AND_PASSER, WINNER = .11, .03, .07


@dataclass
class Leg:
    market: str
    side: str                           # SIDE_BUY is Yes; SIDE_SELL is the second team of a game winner market
    game: str
    title: str
    tip: datetime
    team: str
    ask: float                          # best price: from the game's page, then from the order book
    bid: float
    own: float                          # from past results only
    player: str | None = None
    stat: str | None = None
    line: float | None = None
    facts: dict = field(default_factory=dict)
    pay: float | None = None            # what CONTRACTS of it really cost; None until the order book is read

    @property
    def price(self):
        return self.ask if self.pay is None else self.pay

    @property
    def chance(self):
        return from_odds((1 - OWN_WEIGHT) * odds(self.ask) + OWN_WEIGHT * odds(self.own))

    @property
    def value(self):
        return self.chance / self.price

    @property
    def key(self):
        return self.market, self.side


@dataclass
class Parlay:
    strategy: str
    legs: list

    def __post_init__(self):
        self.legs = sorted(self.legs, key=lambda leg: (leg.tip, leg.game, leg.player is not None, leg.player or '', leg.stat or ''))
        related = together(self.legs)
        product = lambda values: math.prod(values)
        # A market maker charges for legs that go together, so the cost goes up with the chance and never below the plain product.
        self.price = min(product(leg.price for leg in self.legs) * max(1.0, related), .99)
        self.chance = min(product(leg.chance for leg in self.legs) * related, .99)
        self.own = min(product(leg.own for leg in self.legs) * related, .99)
        self.fee = fee(self.price, len(self.legs))

    @property
    def cost(self):
        return self.price + self.fee

    @property
    def edge(self):
        return self.chance - self.cost

    @property
    def value(self):
        return self.chance / self.cost

    @property
    def tip(self):
        return self.legs[0].tip

    @property
    def keys(self):
        return frozenset(leg.key for leg in self.legs)


def relation(a, b):
    """The correlation used for two legs of the same game."""
    if a.player and b.player:
        if plain_name(a.player) == plain_name(b.player):
            return SAME_PLAYER
        return SCORER_AND_PASSER if a.team == b.team and {a.stat, b.stat} == {'PTS', 'AST'} else 0.0
    return WINNER if a.team == b.team else -WINNER


def together(legs):
    """How much more often all legs hit than if they had nothing to do with each other."""
    factor = 1.0
    for a, b in combinations(legs, 2):
        if a.game == b.game:
            factor *= 1 + relation(a, b) * math.sqrt((1 - a.chance) * (1 - b.chance) / (a.chance * b.chance))
    return factor


# ---------------------------------------------------------------- what a player has done
class Form:
    """Earlier results, seen from one moment. `history` is light_purple_rules.History."""

    def __init__(self, history, check):
        self.history, self.check, self._games, self._fits = history, check, {}, {}

    def games(self, player):
        name = plain_name(player)
        if name not in self._games:
            self._games[name] = self.history.before(self.history.players.get(name, []), self.check)[:40]
        return self._games[name]

    def fit(self, player, stat):
        key = plain_name(player), stat
        if key not in self._fits:
            self._fits[key] = Estimator(stat, [spans[stat] for _, _, _, spans in self.games(player)])
        return self._fits[key]

    def recent_team_games(self, player, team):
        name = plain_name(player)
        recent = self.history.before(self.history.team_games.get(team, []), self.check)[:RECENT]
        return sum((slug, name) in self.history.appeared for _, _, slug in recent), len(recent)

    def just_back(self, player, team, tip):
        """Missed one of the team's games of the last few days."""
        name = plain_name(player)
        return any(tip - finished < JUST_BACK and (slug, name) not in self.history.appeared
                   for _, finished, slug in self.history.before(self.history.team_games.get(team, []), self.check)[:RECENT])

    def top_two(self, player):
        """The two stats that are most this player's job, measured against what a starter usually gets."""
        ranked = sorted(NORMS, key=lambda stat: (-self.fit(player, stat).average / NORMS[stat], stat))
        return ranked[:2]

    def facts(self, player, stat, line):
        marks = [cleared(spans[stat], line) for _, _, _, spans in self.games(player)]
        known = lambda n: [m for m in marks[:n] if m is not None]
        fit = self.fit(player, stat)
        return {'marks': marks[:10], 'hits10': known(10).count(True), 'known10': len(known(10)), 'hits15': known(15).count(True), 'known15': len(known(15)),
                'games': fit.games, 'average': fit.average}


def broken_rule(facts, stat, line, team, group, favorite, margin):
    """The first of Toci's leg rules this prop breaks, in plain words, or None. `group` is guard, forward, center or None when unknown."""
    if facts['games'] < 10 or facts['known10'] < 8:
        return 'too few games with a known result'
    if facts['hits10'] < HITS_10 * facts['known10'] - 1e-9 or facts['hits15'] < HITS_15 * facts['known15'] - 1e-9:
        return 'not cleared often enough lately'
    played, of = facts['recent']
    if of < RECENT or played < RECENT_NEEDED:
        return 'missed recent team games'
    if line > CUSHION * facts['average'] + 1e-9:
        return 'line too close to the usual number'
    average = facts['average']
    if stat == 'REB' and not (group == 'center' or average >= REBOUNDS and group != 'guard'):
        return 'rebounds are not this player’s job'
    if stat == 'AST' and average < (ASSISTS if group in ('guard', None) else OTHER_ASSISTS):
        return 'assists are not this player’s job'
    if stat == 'PTS' and average < POINTS:
        return 'not a main scorer'
    if stat in ('REB', 'AST') and stat not in facts['top_two']:
        return 'not one of the player’s two main stats'
    if stat in ('PTS', 'PRA') and facts['star']:
        if favorite is None:
            return 'spread unknown'
        if favorite == team and margin >= BIG_FAVORITE and line > BLOWOUT_CUSHION * average + 1e-9:
            return 'team is a big favorite, so the star may sit late'
    if facts.get('back'):
        return 'a teammate who does the same job is just back'
    return None


# ---------------------------------------------------------------- one game
def open_props(event):
    """(market, stat, line, player, team, ask, bid) for each line that can go in a parlay right now."""
    for market, stat, line, player, team, side in prop_rows(event):
        ask, bid = number(market.get('bestAskQuote')), number(market.get('bestBidQuote'))
        if (market.get('closed') or market.get('active') is False or market.get('status') != OPEN or side.get('tradable') is False
                or market.get('comboEnabled') is not True or not ask or not bid or not 0 < bid <= ask < 1):
            continue
        yield market['slug'], stat, line, player, team, ask, bid


def open_winners(event):
    """(market, side, team, ask, bid) for both teams of the game winner market."""
    for market in event.get('markets') or []:
        if market.get('sportsMarketType') != 'basketball_team_full_game_winner' or market.get('closed') or market.get('status') != OPEN or market.get('comboEnabled') is not True:
            continue
        sides = {bool(s.get('long')): s for s in market.get('marketSides') or []}
        yes, no = number(market.get('bestAskQuote')), number(market.get('bestBidQuote'))
        if set(sides) != {True, False} or not yes or not no or not 0 < no <= yes < 1:
            continue
        for long, side, ask, bid in ((True, 'SIDE_BUY', yes, no), (False, 'SIDE_SELL', 1 - no, 1 - yes)):
            if sides[long].get('tradable') is not False and (sides[long].get('team') or {}).get('name'):
                yield market['slug'], side, sides[long]['team']['name'], ask, bid


def judge_game(game, title, tip, props, winners, form, roster=None, favorite=None, margin=None, win_chances=None, dropped=None):
    """Every leg of one game that passes the rules all strategies share. `roster` None means no injury list was needed (past games)."""
    dropped = Counter() if dropped is None else dropped
    legs = []
    for market, side, team, ask, bid in winners:
        own = (win_chances or {}).get(team)
        if LEG_PRICES[0] <= ask <= WINNER_MOST:
            legs.append(Leg(market, side, game, title, tip, team, ask, bid, own if own is not None else (ask + bid) / 2,
                            facts={'rated': own is not None, 'close': margin is not None and margin <= CLOSE_GAME}))
    players = {(plain_name(p[3]), p[4]): p[3] for p in props}
    ranked = defaultdict(list)
    for (_, team), player in players.items():
        if form.games(player):
            ranked[team].append(player)
    stars = {team: {plain_name(p) for p in sorted(names, key=lambda p: -form.fit(p, 'PTS').average)[:2]} for team, names in ranked.items()}
    starters = {team: {plain_name(p) for p in sorted(names, key=lambda p: -form.fit(p, 'PRA').average)[:STARTERS]} for team, names in ranked.items()}
    back = defaultdict(list)            # (team, stat): players listed again after missing a game, for the stats that are their job
    for team, names in ranked.items():
        for player in names:
            if len(form.games(player)) >= MIN_GAMES and form.just_back(player, team, tip):
                for stat in ['PRA', *form.top_two(player)]:         # the combined stat loses something whatever the player's job is
                    back[team, stat].append(player)
    for market, stat, line, player, team, ask, bid in props:
        if not LEG_PRICES[0] - 1e-9 <= ask <= LEG_PRICES[1] + 1e-9:
            dropped['price outside 55¢ to 93¢'] += 1
            continue
        name, group = plain_name(player), None
        if roster is not None:
            person = roster.find(player, team)
            if person is None:
                dropped['not on the injury list, so status unknown'] += 1
                continue
            if person['status']:
                dropped['on the injury report'] += 1
                continue
            group = person['group']
        if len(form.games(player)) < MIN_GAMES:
            dropped['too few games with a known result'] += 1
            continue
        facts = form.facts(player, stat, line)
        facts.update(recent=form.recent_team_games(player, team), top_two=form.top_two(player), star=name in stars.get(team, ()),
                     starter=name in starters.get(team, ()), group=group, back=[p for p in back[team, stat] if plain_name(p) != name])
        reason = broken_rule(facts, stat, line, team, group, favorite, margin)
        if reason:
            dropped[reason] += 1
            continue
        legs.append(Leg(market, 'SIDE_BUY', game, title, tip, team, ask, bid, form.fit(player, stat).at_least(line), player, stat, line, facts))
    return legs


# ---------------------------------------------------------------- the strategies
def pool(strategy, legs):
    """Legs this strategy may use."""
    low, high = strategy.min_leg_price - 1e-9, min(strategy.max_leg_price, LEG_PRICES[1]) + 1e-9
    kinds = {'A': lambda leg: leg.player is not None or not leg.facts.get('close'), 'B': lambda leg: leg.player is None, 'C': lambda leg: leg.player is not None}[strategy.code]
    return [leg for leg in legs if low <= leg.price <= high and kinds(leg)]


def pair_ok(code, a, b):
    """Two legs that may sit in one parlay."""
    if a.market == b.market:
        return False
    if a.game != b.game:
        return code != 'A'
    if a.player is None and b.player is None or code == 'B':
        return False
    if a.player is None or b.player is None:
        return True
    if plain_name(a.player) == plain_name(b.player):
        return a.stat != b.stat and 'PRA' not in (a.stat, b.stat)
    if code == 'A' and a.team == b.team:
        if a.stat == b.stat and a.stat in ('REB', 'AST'):
            return False                                # teammates compete for them
        if a.stat in ('PTS', 'PRA') and b.stat in ('PTS', 'PRA') and not (a.facts['star'] and b.facts['star']):
            return False
    return True


def set_ok(strategy, legs):
    """The rules on a whole parlay, apart from its price."""
    if strategy.code == 'A':
        props = [leg for leg in legs if leg.player]
        role_players = {plain_name(leg.player) for leg in props if not leg.facts['star'] and not leg.facts['starter']}
        return any(leg.facts['star'] for leg in props) and len(role_players) <= 1
    if strategy.code == 'C':
        return max(Counter(leg.game for leg in legs).values()) <= strategy.max_legs_per_game
    return True


def options(strategy, legs, width):
    """Every allowed parlay from the best `width` legs, best value first."""
    legs = sorted(pool(strategy, legs), key=lambda leg: (-leg.value, -leg.own, leg.key))[:width]
    found = []

    def grow(start, chosen, price):
        if len(chosen) >= strategy.min_legs and price <= strategy.max_combo_price + 1e-9 and set_ok(strategy, chosen):
            parlay = Parlay(strategy.code, chosen)
            if strategy.min_combo_price <= parlay.price <= strategy.max_combo_price + 1e-9:
                found.append(parlay)
        if len(chosen) == strategy.max_legs:
            return
        for i in range(start, len(legs)):
            leg = legs[i]
            if price * leg.price >= strategy.min_combo_price and all(pair_ok(strategy.code, leg, other) for other in chosen):
                grow(i + 1, chosen + [leg], price * leg.price)

    grow(0, [], 1.0)
    return sorted(found, key=lambda p: (-p.value, len(p.legs), sorted(p.keys)))


def choose(strategy, legs, made=(), want=1):
    """The next `want` parlays. `made` holds the leg keys of parlays already made for these games, so nothing repeats."""
    made, out = [frozenset(keys) for keys in made], []
    game_of = {leg.key: leg.game for leg in legs}
    if strategy.code == 'A':
        by_game = defaultdict(list)
        for leg in legs:
            by_game[leg.game].append(leg)
        found = sorted((p for group in by_game.values() for p in options(strategy, group, 14)), key=lambda p: (-p.value, len(p.legs), sorted(p.keys)))
    else:
        found = options(strategy, legs, 18)
    while found and len(out) < want:
        used_games = Counter(game_of[next(iter(keys))] for keys in made if keys and next(iter(keys)) in game_of)
        used_legs = Counter(key for keys in made for key in keys)

        def rank(parlay):
            shared = max((len(parlay.keys & keys) for keys in made), default=0)
            repeats = sum(used_legs[key] for key in parlay.keys)
            same_game = used_games[parlay.legs[0].game] if strategy.code == 'A' else 0
            return (shared >= len(parlay.keys) - 1 and shared > 0, same_game, repeats, -parlay.value)
        # In A a team to win is used in one parlay a day; player props may come back.
        fresh = [p for p in found if p.keys not in made and not (strategy.code == 'A' and any(leg.player is None and used_legs[leg.key] for leg in p.legs))]
        if not fresh:
            break
        best = min(fresh, key=rank)
        if rank(best)[0] and len(best.keys) > 1:        # only one leg would differ from a pick already shown
            break
        out.append(best)
        made.append(best.keys)
    return out


# ---------------------------------------------------------------- real prices
def real_price(reader, leg):
    """(best price, average price of CONTRACTS) of this leg in its order book, or None when fewer are for sale."""
    book = reader.polymarket(f'/v1/markets/{leg.market}/book')
    offers = book.get('marketData', book).get('offers' if leg.side == 'SIDE_BUY' else 'bids') or []
    levels = [(p, q) for x in offers if (p := number(x.get('px'))) and (q := number(x.get('qty'))) and 0 < p < 1]
    # Buying the second team of a winner market means taking the other side of an offer for the first one.
    levels, left, paid = sorted(levels if leg.side == 'SIDE_BUY' else [(1 - p, q) for p, q in levels]), CONTRACTS, 0.0
    for price, size in levels:
        take = min(size, left)
        left, paid = left - take, paid + take * price
        if left <= 1e-9:
            return levels[0][0], paid / CONTRACTS
    return None


def price_legs(reader, strategy, slate, workers=8):
    """Give every leg this strategy could use its real price. Legs without enough for sale leave the slate."""
    todo = [leg for leg in pool(strategy, slate.legs) if leg.pay is None]
    with ThreadPoolExecutor(workers) as threads:
        try:
            for leg, found in zip(todo, threads.map(lambda leg: real_price(reader, leg), todo)):
                if found is None:
                    slate.legs.remove(leg)
                    slate.dropped['not enough for sale'] += 1
                else:
                    leg.ask, leg.pay = found    # the game's page can be half a minute older, and an old price looks like a bargain
        except Exception:               # Polymarket stopped answering: do not wait for the rest of the list
            threads.shutdown(wait=False, cancel_futures=True)
            raise


# ---------------------------------------------------------------- the day
@dataclass
class Slate:
    day: object
    read_at: datetime
    games: list = field(default_factory=list)
    legs: list = field(default_factory=list)
    dropped: Counter = field(default_factory=Counter)
    injuries: str | None = None
    problems: list = field(default_factory=list)
    later: int = 0                      # games of that day left for a later run


def read_slate(reader, form_for, reports, now, day=None, ratings=None, until=None):
    """Read the open games of one Eastern day. Without `day` it is today, or the next day with games once today's have all started.

    form_for: check time -> Form. reports: (day saved, Roster) of the newest injury list, or None.
    """
    today = now.astimezone(ET).date()
    start = datetime.combine(day or today, time(0), ET)
    listed = list_games(reader, start.astimezone(timezone.utc), (start + timedelta(days=1 if day else 3)).astimezone(timezone.utc))
    ready, later = {}, 0
    for slug, event in listed.items():
        tip = moment(event['startTime'])
        if tip - now < BEFORE_TIP or event.get('closed') or event.get('ended') or event.get('live'):
            continue
        if until is None or tip < until:
            ready[slug] = tip
        else:
            later += 1
    days = sorted({tip.astimezone(ET).date() for tip in ready.values()})
    slate = Slate(day or (days[0] if days else today), now, later=later)
    form, roster = form_for(now), None
    if reports:
        saved, roster = reports
        slate.injuries = saved
    games = sorted((tip, slug) for slug, tip in ready.items() if tip.astimezone(ET).date() == slate.day)

    def read(game):                     # a game's page is several megabytes, so only what is needed is kept
        event = reader.event(game[1])
        return event.get('title') or game[1], list(open_props(event)), list(open_winners(event)), spread_now(event), ratings(event, game[0]) if ratings else None
    with ThreadPoolExecutor(3) as threads:
        pages = list(threads.map(read, games))
    for (tip, slug), (title, props, winners, (favorite, margin), chances) in zip(games, pages):
        legs = judge_game(slug, title, tip, props if roster is not None else [], winners, form, roster, favorite, margin, chances, slate.dropped)
        slate.games.append({'slug': slug, 'title': title, 'tip': tip, 'props': len(props), 'legs': len(legs)})
        slate.legs += legs
    if roster is None:
        slate.problems.append('No injury list from the last day, so player props are off.')
    return slate
