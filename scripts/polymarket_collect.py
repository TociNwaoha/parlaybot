"""Study only: save settled NBA player props from public Polymarket US event pages to a separate file."""
import json
import re
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from parlaybot.pm_client import PMError, PolymarketUS

STATS = {"basketball_player_points": "PTS", "basketball_player_rebounds": "REB", "basketball_player_assists": "AST",
         "basketball_player_points_rebounds_assists": "PRA"}
SECONDS_BETWEEN_REQUESTS = 0.7


def fetch(pm, path, **query):
    for attempt in range(6):
        time.sleep(SECONDS_BETWEEN_REQUESTS)
        try:
            return pm._request("GET", path, query=query or None, retries=0)
        except PMError as exc:
            if exc.status in (401, 403):
                sys.exit(f"STOPPED: refused access: {exc}")
            if exc.status == 404:
                return None
            time.sleep(min(120, (15 if exc.status == 429 else 2) * 2 ** attempt))
    return None


def main():
    folder = BASE / "data" / "polymarket-study"
    conn = sqlite3.connect(folder / "study.db")
    conn.executescript("""
      CREATE TABLE IF NOT EXISTS games(slug TEXT PRIMARY KEY, title TEXT, start_time TEXT, finished TEXT, away TEXT, home TEXT, score TEXT, props INTEGER, preseason INTEGER);
      CREATE TABLE IF NOT EXISTS props(market_slug TEXT PRIMARY KEY, game_slug TEXT, player TEXT, player_id TEXT, team TEXT, stat TEXT, line REAL, inclusive INTEGER, yes REAL, status TEXT);
      CREATE INDEX IF NOT EXISTS props_game ON props(game_slug);""")
    pm = PolymarketUS("", "")
    slugs, day = {}, date(2026, 10, 19)
    while day <= datetime.now(timezone.utc).date():
        end = day + timedelta(days=2)
        for offset in range(0, 1000, 50):
            reply = fetch(pm, "/v1/events", limit=50, offset=offset, tagSlug="nba", startTimeMin=f"{day}T00:00:00Z", startTimeMax=f"{end}T00:00:00Z")
            if reply is None:
                sys.exit(f"STOPPED: could not list games from {day}")
            page = reply.get("events") or []
            slugs.update({e["slug"]: e.get("startTime") for e in page})
            if len(page) < 50:
                break
        day = end
    slugs = sorted((start or "", slug) for slug, start in slugs.items() if re.fullmatch(r"nba-[a-z]+-[a-z]+-\d{4}-\d\d-\d\d", slug) and "-lead-" not in slug)
    done = {row[0] for row in conn.execute("SELECT slug FROM games")}
    print(len(slugs), "games found,", len(done), "already saved", flush=True)
    failed = 0
    for number, (_, slug) in enumerate(slugs):
        if slug in done:
            continue
        reply = fetch(pm, "/v1/events/slug/" + slug)
        event = (reply or {}).get("event", reply)
        if not event:
            failed += 1
            continue
        if not event.get("ended") or not event.get("closed"):
            continue
        rows = []
        for market in event.get("markets") or []:
            stat = STATS.get(market.get("sportsMarketType"))
            if not stat:
                continue
            sides = market.get("marketSides") or []
            long_side = next((s for s in sides if s.get("long")), {})
            meta = market.get("metadata") or {}
            text = f"{market.get('title')} {market.get('question')}"
            try:
                yes = float(long_side.get("price"))
            except (TypeError, ValueError):
                yes = None
            rows.append((market["slug"], slug, meta.get("playerName") or (market.get("subject") or {}).get("name"), str(meta.get("playerId") or ""),
                         (long_side.get("team") or {}).get("name"), stat, market.get("line"), int(bool(re.search(r"at least|\d\s*\+", text, re.I))), yes, market.get("status")))
        teams = event.get("teams") or []
        with conn:
            conn.executemany("INSERT OR REPLACE INTO props VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
            conn.execute("INSERT OR REPLACE INTO games VALUES(?,?,?,?,?,?,?,?,?)",
                         (slug, event.get("title"), event.get("startTime"), event.get("finishedTimestamp"), teams[0]["name"] if teams else None,
                          teams[1]["name"] if len(teams) > 1 else None, event.get("score"), len(rows),
                          int(any("preseason" in (t.get("slug") or "") for t in event.get("tags") or []))))
        if number % 50 == 0:
            print(datetime.now(timezone.utc).strftime("%H:%M:%S"), number, slug, len(rows), flush=True)
    print("DONE", conn.execute("SELECT COUNT(*),SUM(props) FROM games").fetchone(), "failed", failed, flush=True)


if __name__ == "__main__":
    main()
