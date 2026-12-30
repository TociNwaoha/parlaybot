"""BALLDONTLIE NBA stats client (ALL-STAR plan) with a local cache of finished games.

Only the official API is used. Any gap in the feed raises StatsUnavailable, or marks the
affected teams incomplete, so callers record nothing instead of guessing.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

ET = ZoneInfo("America/New_York")
BASE_URL = "https://api.balldontlie.io"
SECONDS_BETWEEN_REQUESTS = 1.1      # plan limit is 60 a minute
RECHECK_DAYS = 3                    # box scores can be corrected after the final buzzer
SCHEMA = """
CREATE TABLE IF NOT EXISTS stats_feed_games(
  id INTEGER PRIMARY KEY, game_date TEXT NOT NULL, state TEXT NOT NULL, home_id INTEGER, visitor_id INTEGER,
  home_score INTEGER, visitor_score INTEGER, counts_for_rules INTEGER NOT NULL, complete INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS stats_feed_lines(
  id INTEGER PRIMARY KEY, game_id INTEGER NOT NULL, player_id INTEGER NOT NULL, team_id INTEGER, name TEXT NOT NULL,
  position TEXT, minutes TEXT, pts REAL, reb REAL, ast REAL);
CREATE INDEX IF NOT EXISTS stats_feed_lines_game ON stats_feed_lines(game_id);
CREATE TABLE IF NOT EXISTS stats_feed_teams(id INTEGER PRIMARY KEY, nickname TEXT NOT NULL, full_name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stats_feed_injuries(snapshot_date TEXT PRIMARY KEY, observed_at TEXT NOT NULL, injuries TEXT NOT NULL);
"""


class StatsUnavailable(RuntimeError):
    pass


def season_for(day: date) -> int:
    return day.year if day.month >= 10 else day.year - 1


def full_name(player: dict) -> str:
    return f"{player.get('first_name') or ''} {player.get('last_name') or ''}".strip()


def game_state(game: dict) -> str:
    state = str(game.get("status_state") or "").lower()
    if game.get("postponed") or state in ("postponed", "canceled"):
        return "off"
    if state == "final" or str(game.get("status") or "").lower() == "final":
        return "final"
    return "open"


class StatsFeed:
    def __init__(self, key: str, conn: sqlite3.Connection, *, session=None, clock=time.monotonic, sleep=time.sleep):
        if not key:
            raise StatsUnavailable("BALLDONTLIE_API_KEY is not set")
        self.key, self.conn, self.clock, self.sleep = key, conn, clock, sleep
        self.http = session or requests.Session()
        self.next_request = 0.0
        conn.executescript(SCHEMA)

    def _get(self, path: str, params: list[tuple[str, object]]) -> dict:
        reason = ""
        for attempt in range(4):
            wait = self.next_request - self.clock()
            if wait > 0:
                self.sleep(wait)
            self.next_request = self.clock() + SECONDS_BETWEEN_REQUESTS
            try:
                reply = self.http.get(BASE_URL + path, params=params, headers={"Authorization": self.key}, timeout=30)
            except requests.RequestException as exc:
                reason = type(exc).__name__
                self.sleep(2 ** attempt)
                continue
            if reply.status_code == 200:
                try:
                    body = reply.json()
                except ValueError:
                    body = None
                if isinstance(body, dict) and isinstance(body.get("data"), list):
                    return body
                raise StatsUnavailable(f"{path}: unexpected reply")
            reason = f"HTTP {reply.status_code}"
            if reply.status_code == 401:
                raise StatsUnavailable(f"{path}: key rejected, or the plan does not include this")
            if reply.status_code != 429 and reply.status_code < 500:
                break
            self.sleep(30 if reply.status_code == 429 else 2 ** attempt)
        raise StatsUnavailable(f"{path}: {reason}")

    def _pages(self, path: str, params: list[tuple[str, object]]):
        cursor, seen = None, set()
        while True:
            query = params + [("per_page", 100)] + ([("cursor", cursor)] if cursor is not None else [])
            body = self._get(path, query)
            yield from body["data"]
            cursor = (body.get("meta") or {}).get("next_cursor")
            if cursor is None or not body["data"]:
                return
            if cursor in seen:
                raise StatsUnavailable(f"{path}: pagination loop")
            seen.add(cursor)

    def sync(self, today: date) -> dict:
        """Refresh the season's games and fetch box scores for finals that need them."""
        season = season_for(today)
        games = {}
        for season_type in ("regular", "ist"):
            for game in self._pages("/v1/games", [("seasons[]", season), ("season_type", season_type),
                                                  ("start_date", f"{season}-10-01"), ("end_date", today.isoformat())]):
                games[game["id"]] = game
        if not games:
            raise StatsUnavailable("/v1/games: no games returned for this season")
        try:
            with self.conn:
                for game in games.values():
                    home, visitor = game["home_team"], game["visitor_team"]
                    for team in (home, visitor):
                        self.conn.execute("INSERT OR REPLACE INTO stats_feed_teams VALUES(?,?,?)",
                                          (team["id"], team["name"], team["full_name"]))
                    counts = not game.get("postseason") and game.get("ist_stage") != "Championship"
                    self.conn.execute(
                        "INSERT INTO stats_feed_games(id,game_date,state,home_id,visitor_id,home_score,visitor_score,counts_for_rules) "
                        "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET game_date=excluded.game_date,state=excluded.state,"
                        "home_score=excluded.home_score,visitor_score=excluded.visitor_score,counts_for_rules=excluded.counts_for_rules",
                        (game["id"], str(game["date"])[:10], game_state(game), home["id"], visitor["id"],
                         game.get("home_team_score"), game.get("visitor_team_score"), int(counts)))
        except (KeyError, TypeError) as exc:
            raise StatsUnavailable(f"/v1/games: missing field {exc}") from None
        recent = (today - timedelta(days=RECHECK_DAYS)).isoformat()
        wanted = [row[0] for row in self.conn.execute(
            "SELECT id FROM stats_feed_games WHERE state='final' AND counts_for_rules=1 AND (complete=0 OR game_date>=?) ORDER BY game_date,id", (recent,))]
        for start in range(0, len(wanted), 5):
            self._save_box_scores(wanted[start:start + 5])
        return {"season_games": len(games), "box_scores_fetched": len(wanted)}

    def _save_box_scores(self, game_ids: list[int]) -> None:
        rows = list(self._pages("/v1/stats", [("game_ids[]", game_id) for game_id in game_ids]))
        try:
            lines = [(r["id"], r["game"]["id"], r["player"]["id"], r["team"]["id"], full_name(r["player"]), r["player"].get("position"),
                      r.get("min"), r.get("pts"), r.get("reb"), r.get("ast")) for r in rows]
        except (KeyError, TypeError) as exc:
            raise StatsUnavailable(f"/v1/stats: missing field {exc}") from None
        with self.conn:
            for game_id in game_ids:
                played = [line for line in lines if line[1] == game_id and str(line[6] or "").strip("0: ")]
                per_team = {team: sum(line[3] == team for line in played) for team in {line[3] for line in played}}
                complete = len(per_team) == 2 and min(per_team.values()) >= 5
                if complete:
                    self.conn.execute("DELETE FROM stats_feed_lines WHERE game_id=?", (game_id,))
                    self.conn.executemany("INSERT OR REPLACE INTO stats_feed_lines VALUES(?,?,?,?,?,?,?,?,?,?)",
                                          [line for line in lines if line[1] == game_id])
                self.conn.execute("UPDATE stats_feed_games SET complete=? WHERE id=?", (int(complete), game_id))

    def incomplete_teams(self, before: date) -> set[int]:
        """Teams with an earlier game that has no final box score yet."""
        teams = set()
        for home, visitor in self.conn.execute(
                "SELECT home_id,visitor_id FROM stats_feed_games WHERE counts_for_rules=1 AND game_date<? "
                "AND (state='open' OR (state='final' AND complete=0))", (before.isoformat(),)):
            teams |= {home, visitor}
        return teams

    def roster(self) -> list[dict]:
        players = list(self._pages("/v1/players/active", []))
        if len(players) < 300:
            raise StatsUnavailable("/v1/players/active: roster list looks incomplete")
        return [{"id": p["id"], "name": full_name(p), "position": p.get("position"), "team_id": (p.get("team") or {}).get("id")}
                for p in players]

    def injuries(self, today: date) -> list[dict]:
        """Current report, also saved as today's snapshot. An empty league-wide list is treated as a fault."""
        nicknames = dict(self.conn.execute("SELECT id,full_name FROM stats_feed_teams"))
        report = []
        for item in self._pages("/v1/player_injuries", []):
            player = item.get("player") or {}
            team_id = player.get("team_id") or (player.get("team") or {}).get("id")
            report.append({"player": full_name(player), "team": nicknames.get(team_id, ""), "status": str(item.get("status") or ""),
                           "comment": item.get("description") or "", "return_date": item.get("return_date") or ""})
        if not report:
            raise StatsUnavailable("/v1/player_injuries: empty report")
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO stats_feed_injuries VALUES(?,?,?)",
                              (today.isoformat(), datetime.now(timezone.utc).isoformat(timespec="seconds"), json.dumps(report)))
        return report

    def previous_injuries(self, today: date) -> list[list[dict]]:
        return [json.loads(row[0]) for row in self.conn.execute(
            "SELECT injuries FROM stats_feed_injuries WHERE snapshot_date<? ORDER BY snapshot_date DESC LIMIT 3", (today.isoformat(),))]


def check() -> int:
    """Used by the key helper: confirm each needed endpoint answers, without printing the key."""
    from .config import load_config
    cfg = load_config()
    conn = sqlite3.connect(cfg.db_path, timeout=60)
    today = datetime.now(ET).date()
    try:
        feed = StatsFeed(os.environ.get("BALLDONTLIE_API_KEY", ""), conn)
        feed._get("/v1/stats", [("start_date", (today - timedelta(days=5)).isoformat()), ("end_date", today.isoformat()), ("per_page", 1)])
        print("game stats: OK")
        with conn:
            for team in feed._get("/v1/teams", [])["data"]:
                conn.execute("INSERT OR REPLACE INTO stats_feed_teams VALUES(?,?,?)", (team["id"], team["name"], team["full_name"]))
        print(f"active players: OK ({len(feed.roster())})")
        print(f"injury report: OK ({len(feed.injuries(today))} players, saved for {today})")
    except StatsUnavailable as exc:
        print(f"stats feed NOT working: {exc}")
        return 1
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(check())
