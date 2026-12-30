"""Light purple v1: the locked rules. See data/light-purple/RULES-2026-12-30.md. Polymarket results plus Sleeper's player list."""
from __future__ import annotations

import hashlib
import statistics
from collections import defaultdict
from datetime import datetime, time, timedelta
from pathlib import Path
from random import Random

from . import hit_count_rules as base
from .hit_count_rules import ET, PARTS, RESAMPLES, SEED, STANDARD_FEE, WINDOW, plain_name

VERSION = "Light purple v1"
CHECK_TIME = time(17, 45)
MAX_LINE_SHARE, BLOWOUT_LINE_SHARE, MAX_SPREAD_OF_RESULTS = .85, .75, .30
NORMS = {"PTS": 15, "REB": 6, "AST": 4}
FORWARD_REBOUNDS, GUARD_ASSISTS, POINTS = 7, 4, 15
TEAM_GAMES_NEEDED, REPORTS_NEEDED, REPORT_MAX_AGE = 5, 3, timedelta(days=5)
OUT = ("out", "ir", "sus")
GROUPS = {"C": "center", "PF": "forward", "SF": "forward", "PG": "guard", "SG": "guard"}
API_FEE, API_FEE_LAST_DAY = 0.0695, "2026-12-31"
TARGET, MIN_USD = 200, 10
RULES_FILE = Path(__file__).resolve().parent.parent / "data" / "light-purple" / "RULES-2026-12-30.md"


def rules_hash() -> str:
    return hashlib.sha256(RULES_FILE.read_bytes() + Path(__file__).read_bytes() + Path(base.__file__).read_bytes()).hexdigest()


def fee_rate(moment: datetime, listed=None) -> float:
    return API_FEE if moment.astimezone(ET).date().isoformat() <= API_FEE_LAST_DAY else float(listed or STANDARD_FEE)


class History(base.History):
    """Adds estimated values to the locked Hit count v1 history."""

    def __init__(self, games, props):
        props = list(props)
        super().__init__(games, props)
        self.listed = defaultdict(set)
        for slug, player, _, stat, line, yes in props:
            if yes in (0, 1) and line is not None:
                self.listed[slug, plain_name(player)].add(stat)

    def window(self, player, check):
        return self.before(self.players.get(plain_name(player), []), check)[:WINDOW]

    def estimates(self, player, stat, games):
        out = []
        for _, _, slug, spans in games:
            listed = self.listed[slug, plain_name(player)]
            if stat not in listed and not (stat == "PRA" and set(PARTS) <= listed):
                out.append(None)
                continue
            low, high = spans[stat]
            out.append(low if high == float("inf") else (low + high) / 2)
        return out

    def top_two(self, player, check):
        games, ranked = self.window(player, check)[:10], []
        for stat, norm in NORMS.items():
            known = [v for v in self.estimates(player, stat, games) if v is not None]
            if len(known) >= 5:
                ranked.append((-statistics.median(known) / norm, stat))
        return [stat for _, stat in sorted(ranked)[:2]]

    def judge_light(self, player, team, stat, line, check, group, favorite=None, margin=None):
        """Rules 3 to 10. Returns ("ok" or the first reason it was skipped, details)."""
        reason, details = self.judge(player, team, stat, line, check)
        if reason != "ok":
            return reason, details
        if details["team_games"] < TEAM_GAMES_NEEDED:
            return "missed recent team games", details
        values = self.estimates(player, stat, self.window(player, check))
        last10, last15 = [v for v in values[:10] if v is not None], [v for v in values if v is not None]
        if len(last10) < base.HITS_L10 or len(last15) < base.HITS_L15:
            return "too few estimates", details
        median, mean = statistics.median(last10), statistics.fmean(last15)
        details.update(median=median, variation=statistics.stdev(last15) / mean if mean else None, top_two=self.top_two(player, check), group=group)
        if not median or line > MAX_LINE_SHARE * median + 1e-9:
            return "line too close to the median", details
        if details["variation"] is None or details["variation"] > MAX_SPREAD_OF_RESULTS + 1e-9:
            return "inconsistent", details
        if stat != "PRA" and stat not in details["top_two"]:
            return "not a top-two stat", details
        role = {"REB": group == "center" or (group == "forward" and median >= FORWARD_REBOUNDS),
                "AST": group == "guard" and median >= GUARD_ASSISTS, "PTS": median >= POINTS, "PRA": True}[stat]
        if not role:
            return "role", details
        if stat in ("PTS", "PRA"):
            if favorite is None:
                return "spread unknown", details
            if favorite == team and margin >= base.BIG_FAVORITE and line > BLOWOUT_LINE_SHARE * median + 1e-9:
                return "big favorite", details
        return "ok", details


class Roster:
    """One saved Sleeper report. players: (name, team name or None, main position, injury status or None)."""

    def __init__(self, players):
        self.by_name, self.by_team = defaultdict(list), defaultdict(list)
        for name, team, position, status in players:
            item = {"name": name, "key": plain_name(name), "team": team, "group": GROUPS.get(position), "status": (status or "").strip() or None}
            self.by_name[item["key"]].append(item)
            if team:
                self.by_team[team].append(item)

    def find(self, name, team):
        key = plain_name(name)
        same = self.by_name.get(key, [])
        same = [p for p in same if p["team"] == team] or [p for p in same if p["team"]] or same
        if same:
            return same[0] if len(same) == 1 else None
        words = key.split()
        close = [p for p in self.by_team.get(team, []) if len(words) > 1 and p["key"].split()[-1:] == words[-1:] and p["key"][:3] == key[:3]]
        return close[0] if len(close) == 1 else None

    def is_out(self, key, team):
        return any(p["key"] == key and (p["status"] or "").lower() in OUT for p in self.by_team.get(team, []))


def injury_block(history, person, team, stat, check, today: Roster, earlier: list) -> str | None:
    """Rules 12 and 13. None = clear to enter."""
    if person["status"]:
        return "injury status: " + person["status"]
    if stat == "PRA":
        return None
    for mate in today.by_team.get(team, []):
        if mate["key"] == person["key"] or mate["group"] != person["group"] or (mate["status"] or "").lower() in OUT:
            continue
        if any(report.is_out(mate["key"], team) for report in earlier) and stat in history.top_two(mate["name"], check):
            return "returning teammate: " + mate["name"]
    return None


def score(rows, resamples=RESAMPLES) -> dict:
    """rows: (game, ask, settlement, fee rate). Settlement None = waiting."""
    final = [r for r in rows if r[2] in (0, 1)]
    result = {"recorded": len(rows), "waiting": sum(r[2] is None for r in rows), "settled": len(final),
              "void_or_fractional": sum(r[2] is not None and r[2] not in (0, 1) for r in rows)}
    if not final:
        return result
    games = defaultdict(lambda: [0, 0.0])
    for game, ask, value, rate in final:
        games[game][0] += 1
        games[game][1] += value - ask - rate * ask * (1 - ask)
    n = len(final)
    result.update(games=len(games), hit_rate=sum(r[2] for r in final) / n, price=sum(r[1] for r in final) / n,
                  fee=sum(r[3] * r[1] * (1 - r[1]) for r in final) / n, edge=sum(g[1] for g in games.values()) / n)
    if len(games) > 1:
        groups, rng, draws = list(games.values()), Random(SEED), []
        for _ in range(resamples):
            picked = rng.choices(groups, k=len(groups))
            draws.append(sum(g[1] for g in picked) / sum(g[0] for g in picked))
        draws.sort()
        result.update(low=draws[int(.025 * resamples)], high=draws[int(.975 * resamples) - 1])
    return result

