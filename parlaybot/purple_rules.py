"""Feeds BALLDONTLIE data into the unchanged v14 tier rules (Strategy A, single).

Adapter choices, fixed before any comparison with saved tiers:
  minutes   rounded to whole minutes, because the saved tiers were built from whole minutes
  position  first letter only (F-C -> F), because the saved tiers used single-letter positions
  teams     the 30 names the saved tiers used (including "LA Clippers")
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import statistics
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

from .injuries import returning_players, teammate_returns
from .research_espn import norm_name
from .strategy_phase1 import SPEC_VERSION, _minutes, color_report, evaluate_leg, strategies

RULES_VERSION = f"v{SPEC_VERSION}-A-single/balldontlie-1"
HASHED_FILES = ("strategy_phase1.py", "injuries.py", "markets.py", "research_espn.py", "stats_feed.py", "purple_rules.py")
TEAMS = ("Atlanta Hawks", "Boston Celtics", "Brooklyn Nets", "Charlotte Hornets", "Chicago Bulls", "Cleveland Cavaliers",
         "Dallas Mavericks", "Denver Nuggets", "Detroit Pistons", "Golden State Warriors", "Houston Rockets", "Indiana Pacers",
         "LA Clippers", "Los Angeles Lakers", "Memphis Grizzlies", "Miami Heat", "Milwaukee Bucks", "Minnesota Timberwolves",
         "New Orleans Pelicans", "New York Knicks", "Oklahoma City Thunder", "Orlando Magic", "Philadelphia 76ers", "Phoenix Suns",
         "Portland Trail Blazers", "Sacramento Kings", "San Antonio Spurs", "Toronto Raptors", "Utah Jazz", "Washington Wizards")
NICKNAMES = {("Trail Blazers" if t.endswith("Trail Blazers") else t.split()[-1]).casefold(): t for t in TEAMS}


@dataclass
class Player:
    name: str
    player_id: int
    team: str
    position: str
    game_logs: list


def strategy():
    return strategies(False)[0]


def rule_settings() -> dict:
    return {"strategy_a": asdict(strategy()), "blowout_spread": os.environ.get("BLOWOUT_SPREAD", "9"),
            "blowout_max_line_pct": os.environ.get("BLOWOUT_MAX_LINE_PCT", ".75"), "version": RULES_VERSION}


def rules_hash() -> str:
    digest = hashlib.sha256(json.dumps(rule_settings(), sort_keys=True).encode())
    for name in HASHED_FILES:
        digest.update(name.encode() + b"\0" + (Path(__file__).parent / name).read_bytes())
    return digest.hexdigest()


def team_name(text: str) -> str | None:
    """Rule name for a team, from any text that ends with its nickname."""
    folded = str(text or "").casefold().strip()
    return next((name for nickname, name in NICKNAMES.items() if folded == nickname or folded.endswith(" " + nickname)), None)


def teams_in_label(label: str) -> list[str]:
    return [name for nickname, name in NICKNAMES.items() if re.search(rf"\b{re.escape(nickname)}\b", label.casefold())]


class History:
    """Every regular-season line in the cache, newest first per player."""

    def __init__(self, conn):
        self.team_names = {i: team_name(full) or team_name(nick) for i, nick, full in conn.execute("SELECT id,nickname,full_name FROM stats_feed_teams")}
        self.lines = defaultdict(list)
        for player_id, team_id, name, position, minutes, pts, reb, ast, day, home, visitor in conn.execute(
                "SELECT l.player_id,l.team_id,l.name,l.position,l.minutes,l.pts,l.reb,l.ast,g.game_date,g.home_score,g.visitor_score "
                "FROM stats_feed_lines l JOIN stats_feed_games g ON g.id=l.game_id "
                "WHERE g.counts_for_rules=1 AND g.state='final' AND g.complete=1 ORDER BY g.game_date DESC,g.id DESC"):
            played = _minutes(minutes)
            whole = int(played + .5) if played is not None else 0
            if whole <= 0:
                continue
            margin = abs(home - visitor) if home is not None and visitor is not None else None
            self.lines[player_id].append({"date": day, "MIN": whole, "PTS": pts, "REB": reb, "AST": ast, "margin": margin,
                                          "team_id": team_id, "name": name, "position": position})

    def logs(self, player_id: int, before: str) -> list[dict]:
        return [line for line in self.lines.get(player_id, []) if line["date"] < before]

    def roster_as_of(self, before: str) -> list[dict]:
        """Each player's team and position from their latest game before a date, for past dates."""
        roster = []
        for player_id in list(self.lines):
            logs = self.logs(player_id, before)
            if logs:
                roster.append({"id": player_id, "name": logs[0]["name"], "position": logs[0]["position"], "team_id": logs[0]["team_id"]})
        return roster


def build_players(roster: list[dict], history: History, before: str) -> tuple[list[Player], set]:
    """All rostered players with their logs, and the top two scorers per team by season average."""
    players, scoring = [], defaultdict(list)
    for item in roster:
        team = history.team_names.get(item["team_id"])
        if not team:
            continue
        logs = history.logs(item["id"], before)
        players.append(Player(item["name"], item["id"], team, str(item["position"] or "")[:1].upper(), logs))
        points = [line["PTS"] for line in logs if line["PTS"] is not None]
        if points:
            scoring[team].append((statistics.fmean(points), item["name"]))
    stars = {(norm_name(team), norm_name(name)) for team, ranked in scoring.items() if len(ranked) >= 2
             for _, name in sorted(ranked, reverse=True)[:2]}
    return players, stars


def rate(candidate, player: Player | None, stars: set, *, injury_status, returning, tip, now, spread_favorite, spread_margin) -> dict:
    """Same calls, in the same order, as the slate job that saved the Nov 20-Dec 2 tiers."""
    team = player.team if player else None
    report = evaluate_leg(candidate, player.game_logs if player else [], (player.position or None) if player else None, injury_status,
                          tip, now, strategy(), injury_report_ok=True, team=team, spread_favorite=spread_favorite,
                          spread_margin=spread_margin, spread_required=True,
                          is_star=(norm_name(team or ""), norm_name(candidate.player or "")) in stars, returning_teammates=returning)
    if candidate.stat not in ("PTS", "REB", "AST", "PRA"):
        report["checks"]["strategy_kind"] = False
    if not team:
        report["checks"]["team_known"] = False
    report.update(color_report(report["checks"], report["measurements"]))
    return report


__all__ = ["returning_players", "teammate_returns", "norm_name"]
