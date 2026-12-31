"""This season's results per player, worked out from settled Polymarket lines. Reads only.

Polymarket settles "at least N" questions, so each stat is a range and not an exact number: at least 15
Yes and at least 20 No means 15 to 19. There are no minutes, no three-pointers and no earlier seasons.
A game is listed only when the player had settled lines in it. A missing game can mean he sat out or
that no lines were offered, so it must not be shown as "did not play".

  player_history(name)      one player, or None
  player_histories(names)   {name as given: the same summary}; unknown players are left out

Both give an empty answer, never an error, when the data is missing.
"""
from __future__ import annotations

import json
import math
import sqlite3
from collections import defaultdict

from .hit_count_rules import ET, STATS, plain_name, stat_ranges
from .light_purple_rules import Roster
from .light_purple_test import FOLDER, moment

DB_PATH = FOLDER / "light_purple.db"
LAST, RECENT = 20, 10
MIN_EARLIER = 5         # games needed before the last ten for a comparison


def average(spans):
    """Average of (low, high) ranges. `about` uses the middle of each; an open-ended game counts at its low end."""
    if not spans:
        return None
    closed = [s for s in spans if s[1] is not None]
    return {"games": len(spans), "low": round(sum(s[0] for s in spans) / len(spans), 1),
            "high": round(sum(s[1] for s in spans) / len(spans), 1) if len(closed) == len(spans) else None,
            "about": round(sum(s[0] if s[1] is None else (s[0] + s[1]) / 2 for s in spans) / len(spans), 1),
            "open_games": len(spans) - len(closed)}


def summary(games, position=None):
    """games: one player's games, newest first."""
    def over(rows):
        return {stat: average([g[stat] for g in rows if g[stat]]) for stat in STATS}
    recent, earlier = games[:RECENT], games[RECENT:]
    return {"player": games[0]["player"], "team": games[0]["team"], "position": position, "games": games[:LAST], "season_games": len(games),
            "season": over(games), "last10": over(recent), "before_last10": over(earlier) if len(earlier) >= MIN_EARLIER else None}


def _read(conn, wanted):
    """{plain name: [game, ...] newest first}"""
    spellings = [name for name, in conn.execute("SELECT DISTINCT player FROM light_purple_props WHERE player IS NOT NULL") if plain_name(name) in wanted]
    lines, info = defaultdict(list), {}
    for start in range(0, len(spellings), 500):
        part = spellings[start:start + 500]
        for slug, player, team, stat, line, yes, tip, away, home in conn.execute(
                "SELECT p.game_slug,p.player,p.team,p.stat,p.line,p.yes,g.start_time,g.away,g.home FROM light_purple_props p "
                f"JOIN light_purple_games g ON g.slug=p.game_slug WHERE g.final=1 AND p.player IN ({','.join('?' * len(part))})", part):
            key = plain_name(player), slug
            lines[key].append((stat, line, yes))
            info[key] = player, team, tip, away, home
    found = defaultdict(list)
    for key, rows in lines.items():
        spans = stat_ranges(rows)
        if not spans:                   # nothing settled Yes or No: voided, or still open
            continue
        player, team, tip, away, home = info[key]
        asked = {stat for stat, _, yes in rows if yes in (0, 1)}
        ranges = {stat: (low, None if high == math.inf else int(high)) for stat, (low, high) in spans.items()}
        found[key[0]].append({"player": player, "team": team, "slug": key[1], "tip_time": tip, "date": moment(tip).astimezone(ET).date().isoformat(),
                              "opponent": {away: home, home: away}.get(team), "home": team == home if team in (away, home) else None,
                              **{stat: span if stat in asked or span[1] is not None else None for stat, span in ranges.items()}})
    for games in found.values():
        games.sort(key=lambda g: (moment(g["tip_time"]), g["slug"]), reverse=True)
    return found


def _positions(conn):
    row = conn.execute("SELECT players FROM light_purple_reports ORDER BY day DESC LIMIT 1").fetchone()
    return Roster(json.loads(row[0])) if row else None


def player_histories(names, path=None):
    path = path or DB_PATH
    keys = {name: plain_name(name) for name in names if plain_name(name)}
    if not keys or not path.exists():
        return {}
    conn = None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        found = _read(conn, set(keys.values()))
        try:
            roster = _positions(conn)
        except (sqlite3.Error, ValueError, TypeError):
            roster = None
    except (sqlite3.Error, ValueError):
        return {}
    finally:
        if conn:
            conn.close()
    result = {}
    for name, key in keys.items():
        if key in found:
            games = found[key]
            person = roster.find(games[0]["player"], games[0]["team"]) if roster else None
            result[name] = summary(games, person and person["group"])
    return result


def player_history(name, path=None):
    return player_histories([name], path).get(name)
