"""Hit count v1: the locked rules. See data/hit-count-test/RULES-2026-12-30.md. Polymarket results only."""
from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from collections import defaultdict
from datetime import datetime, time, timedelta
from pathlib import Path
from random import Random
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
VERSION = "Hit count v1"
STATS, PARTS = ("PTS", "REB", "AST", "PRA"), ("PTS", "REB", "AST")
STAT_TYPES = {"basketball_player_points": "PTS", "basketball_player_rebounds": "REB", "basketball_player_assists": "AST",
              "basketball_player_points_rebounds_assists": "PRA"}
MIN_ASK, MAX_ASK = 0.55, 0.93
HITS_L10, HITS_L15, WINDOW = 9, 13, 15
TEAM_GAMES, TEAM_GAMES_NEEDED = 5, 4
BIG_FAVORITE = 9
CHECK_TIMES = (time(12, 15), time(17, 45))
FINISHED_BEFORE = timedelta(hours=6)
STANDARD_FEE, LOWER_FEE = 0.11, 0.0695
RESAMPLES, SEED = 10_000, 20261230
BANDS = ((.55, .65, "55-64"), (.65, .75, "65-74"), (.75, .85, "75-84"), (.85, .9301, "85-93"))
TARGET, MIN_USD = 200, 10
RULES_FILE = Path(__file__).resolve().parent.parent / "data" / "hit-count-test" / "RULES-2026-12-30.md"


def rules_hash() -> str:
    return hashlib.sha256(RULES_FILE.read_bytes() + Path(__file__).read_bytes()).hexdigest()


def plain_name(name) -> str:
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    text = re.sub(r"[^a-z ]", "", text.replace("-", " "))
    return " ".join(w for w in text.split() if w not in ("jr", "sr", "ii", "iii", "iv", "v"))


def stat_ranges(rows) -> dict:
    """rows: (stat, line, yes) for one player in one game -> {stat: (lowest, highest) possible value}. Empty if nothing settled 0 or 1."""
    low, high = dict.fromkeys(STATS, 0), dict.fromkeys(STATS, math.inf)
    settled = [(stat, math.ceil(line), yes) for stat, line, yes in rows if yes in (0, 1) and line is not None]
    if not settled:
        return {}
    for stat, line, yes in settled:
        if yes == 1:
            low[stat] = max(low[stat], line)
        else:
            high[stat] = min(high[stat], line - 1)
    if any(low[s] > high[s] for s in STATS):        # contradictory results: nothing is certain
        return dict.fromkeys(STATS, (0, math.inf))
    for _ in range(4):
        low["PRA"] = max(low["PRA"], sum(low[s] for s in PARTS))
        high["PRA"] = min(high["PRA"], sum(high[s] for s in PARTS))
        for stat in PARTS:
            others = [s for s in PARTS if s != stat]
            high[stat] = min(high[stat], high["PRA"] - sum(low[s] for s in others))
            low[stat] = max(low[stat], low["PRA"] - sum(high[s] for s in others))
    if any(low[s] > high[s] for s in STATS):
        return dict.fromkeys(STATS, (0, math.inf))
    return {s: (low[s], high[s]) for s in STATS}


def cleared(span, line):
    """True or False when certain, else None."""
    return True if span[0] >= line else False if span[1] < line else None


class History:
    """games: (slug, start, finished, away, home). props: (game slug, player, team, stat, line, yes)."""

    def __init__(self, games, props):
        parse = lambda text: datetime.fromisoformat(text.replace("Z", "+00:00"))
        self.games = {slug: (parse(start), parse(finished), away, home) for slug, start, finished, away, home in games}
        rows, self.team_in_game = defaultdict(list), {}
        for slug, player, team, stat, line, yes in props:
            if slug in self.games:
                rows[slug, plain_name(player)].append((stat, line, yes))
                self.team_in_game[slug, plain_name(player)] = team
        self.players, self.team_games = defaultdict(list), defaultdict(list)
        self.appeared = set()
        for (slug, player), lines in rows.items():
            spans = stat_ranges(lines)
            if spans:
                self.players[player].append((self.games[slug][0], self.games[slug][1], slug, spans))
                self.appeared.add((slug, player))
        for slug, (start, finished, away, home) in self.games.items():
            for team in (away, home):
                self.team_games[team].append((start, finished, slug))
        for group in (*self.players.values(), *self.team_games.values()):
            group.sort(key=lambda g: (g[0], g[2]), reverse=True)

    @staticmethod
    def before(group, check):
        day = check.astimezone(ET).date()
        return [g for g in group if g[0].astimezone(ET).date() < day and g[1] <= check - FINISHED_BEFORE]

    def judge(self, player, team, stat, line, check) -> tuple[str, dict]:
        """Rules 3 and 4. Returns ("ok" or the reason it was skipped, details)."""
        name = plain_name(player)
        window = self.before(self.players.get(name, []), check)[:WINDOW]
        if len(window) < WINDOW:
            return "too few games", {"games": len(window)}
        results = [cleared(spans[stat], line) for _, _, _, spans in window]
        counts = {"hits_l10": results[:10].count(True), "hits_l15": results.count(True),
                  "uncertain_l10": results[:10].count(None), "uncertain_l15": results.count(None)}
        if counts["hits_l10"] < HITS_L10 or counts["hits_l15"] < HITS_L15:
            possible = counts["hits_l10"] + counts["uncertain_l10"] >= HITS_L10 and counts["hits_l15"] + counts["uncertain_l15"] >= HITS_L15
            return ("uncertain counts" if possible else "not enough hits"), counts
        recent = self.before(self.team_games.get(team, []), check)[:TEAM_GAMES]
        counts["team_games"] = sum((slug, name) in self.appeared and self.team_in_game[slug, name] == team for _, _, slug in recent)
        return ("ok" if len(recent) == TEAM_GAMES and counts["team_games"] >= TEAM_GAMES_NEEDED else "missed recent team games"), counts


def main_spread(lines):
    """lines: (margin, favorite, yes ask, no ask). The most balanced line: (favorite, margin), or (None, None)."""
    choices = [(abs(yes - no), margin, favorite) for margin, favorite, yes, no in lines
               if yes is not None and no is not None and .30 <= yes <= .70 and .30 <= no <= .70]
    if not choices:
        return None, None
    _, margin, favorite = min(choices)
    return favorite, margin


def spread_reason(stat, team, favorite, margin):
    if stat not in ("PTS", "PRA"):
        return None
    if favorite is None:
        return "spread unknown"
    return "big favorite" if favorite == team and margin >= BIG_FAVORITE else None


def price_ok(ask) -> bool:
    return ask is not None and MIN_ASK - 1e-6 <= ask <= MAX_ASK + 1e-6


def score(rows, fee_rate=STANDARD_FEE, resamples=RESAMPLES) -> dict:
    """rows: (game, ask, settlement). Settlement None = waiting."""
    final = [r for r in rows if r[2] in (0, 1)]
    result = {"recorded": len(rows), "waiting": sum(r[2] is None for r in rows), "settled": len(final),
              "void_or_fractional": sum(r[2] is not None and r[2] not in (0, 1) for r in rows)}
    if not final:
        return result
    games = defaultdict(lambda: [0, 0.0])
    for game, ask, value in final:
        games[game][0] += 1
        games[game][1] += value - ask - fee_rate * ask * (1 - ask)
    n = len(final)
    result.update(games=len(games), hit_rate=sum(r[2] for r in final) / n, price=sum(r[1] for r in final) / n,
                  fee=sum(fee_rate * r[1] * (1 - r[1]) for r in final) / n, edge=sum(g[1] for g in games.values()) / n)
    if len(games) > 1:
        groups, rng, draws = list(games.values()), Random(SEED), []
        for _ in range(resamples):
            picked = rng.choices(groups, k=len(groups))
            draws.append(sum(g[1] for g in picked) / sum(g[0] for g in picked))
        draws.sort()
        result.update(low=draws[int(.025 * resamples)], high=draws[int(.975 * resamples) - 1])
    return result
