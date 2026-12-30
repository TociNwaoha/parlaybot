"""NBA research via nba_api (unofficial wrapper around stats.nba.com).

Known limits, surfaced to the picker and on every Telegram card:
  * No injury data. nba_api has no injury endpoint. Check injuries yourself before approving.
  * stats.nba.com is known to throttle or time out from some cloud/datacenter IPs.
    If it fails from the VPS, research returns ok=False and that game is skipped
    (no data -> no trade).
"""

from __future__ import annotations

import re
import statistics
import time
from dataclasses import dataclass, field

from nba_api.stats.static import players as nba_players
from nba_api.stats.static import teams as nba_teams

_HEADERS = {
    "Host": "stats.nba.com",
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nba.com/",
    "Origin": "https://www.nba.com",
}


@dataclass
class PlayerReport:
    name: str
    player_id: int
    games: int
    last_n: dict            # mean/median/min per stat over last N
    vs_opponent: list[dict] # recent games vs tonight's opponent
    minutes_trend: list[float]
    position: str | None = None
    team: str | None = None
    game_logs: list[dict] = field(default_factory=list)


@dataclass
class GameResearch:
    ok: bool
    teams: list[str] = field(default_factory=list)
    team_form: dict = field(default_factory=dict)
    players: list[PlayerReport] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    injuries: list[dict] = field(default_factory=list)
    injuries_ok: bool = False
    rosters: dict = field(default_factory=dict)
    scoring_leaders: list = field(default=None)


def identify_teams(text: str) -> list[dict]:
    """Match NBA teams mentioned in a market/event title by nickname, city, or abbreviation."""
    found = []
    low = text.lower()
    for t in nba_teams.get_teams():
        keys = {t["nickname"].lower(), t["full_name"].lower(), t["city"].lower()}
        if any(re.search(rf"\b{re.escape(k)}\b", low) for k in keys) or re.search(
            rf"\b{t['abbreviation']}\b", text
        ):
            if t not in found:
                found.append(t)
    return found


_ACTIVE = None


def identify_players(texts: list[str]) -> list[dict]:
    """Active players whose full name appears in any candidate market title."""
    global _ACTIVE
    if _ACTIVE is None:
        _ACTIVE = nba_players.get_active_players()
    blob = " ".join(texts).lower()
    hits = [p for p in _ACTIVE if p["full_name"].lower() in blob]
    return hits


def _summ(vals: list[float]) -> dict:
    if not vals:
        return {}
    return {
        "mean": round(statistics.fmean(vals), 1),
        "median": round(statistics.median(vals), 1),
        "min": min(vals),
        "max": max(vals),
    }


def _min(v) -> float:
    # MIN can be "34" or "34:12"
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v or "0")
    if ":" in s:
        m, sec = s.split(":", 1)
        return round(int(m) + int(sec) / 60, 1)
    try:
        return float(s)
    except ValueError:
        return 0.0


def research_game(teams_text: str, market_titles: list[str], season: str, n_games: int = 15,
                  timeout: int = 30, pause: float = 0.7) -> GameResearch:
    from nba_api.stats.endpoints import playergamelog, teamgamelog

    teams = identify_teams(teams_text + " " + " ".join(market_titles))[:2]
    res = GameResearch(ok=False, teams=[t["full_name"] for t in teams])
    if len(teams) != 2:
        res.errors.append(f"could not identify both teams from '{teams_text}'")
        return res
    abbrs = {t["abbreviation"] for t in teams}

    try:
        for t in teams:
            df = teamgamelog.TeamGameLog(team_id=t["id"], season=season, timeout=timeout,
                                         headers=_HEADERS).get_data_frames()[0]
            last = df.head(10)
            res.team_form[t["full_name"]] = {
                "games": int(len(df)),
                "record": f"{int((df['WL'] == 'W').sum())}-{int((df['WL'] == 'L').sum())}",
                "last10": f"{int((last['WL'] == 'W').sum())}-{int((last['WL'] == 'L').sum())}",
                "pts_for_last10": _summ(last["PTS"].astype(float).tolist()),
            }
            time.sleep(pause)

        for p in identify_players(market_titles)[:8]:
            df = playergamelog.PlayerGameLog(player_id=p["id"], season=season, timeout=timeout,
                                             headers=_HEADERS).get_data_frames()[0]
            time.sleep(pause)
            if df.empty:
                continue
            last = df.head(n_games)
            # Opponent = the team in tonight's game that isn't in this player's MATCHUP prefix.
            mine = str(df.iloc[0]["MATCHUP"])[:3]
            opp = next((a for a in abbrs if a != mine), None)
            vs = df[df["MATCHUP"].str.contains(opp)] if opp else df.iloc[0:0]
            res.players.append(PlayerReport(
                name=p["full_name"], player_id=p["id"], games=int(len(df)),
                last_n={s: _summ(last[s].astype(float).tolist()) for s in ("PTS", "AST", "REB", "FG3M")},
                vs_opponent=[
                    {"date": r["GAME_DATE"], "pts": int(r["PTS"]), "ast": int(r["AST"]),
                     "reb": int(r["REB"]), "min": _min(r["MIN"]), "wl": r["WL"]}
                    for _, r in vs.head(5).iterrows()
                ],
                minutes_trend=[_min(m) for m in last["MIN"].head(5).tolist()],
            ))
        res.ok = True
    except Exception as e:  # network blocks, schema changes, timeouts
        res.errors.append(f"nba_api: {type(e).__name__}: {str(e)[:200]}")
    return res


def research_to_prompt(r: GameResearch, n_games: int) -> str:
    if not r.ok:
        return "RESEARCH FAILED: " + "; ".join(r.errors)
    lines = ["TEAM FORM (this season):"]
    for name, f in r.team_form.items():
        lines.append(f"- {name}: {f['record']} (last 10: {f['last10']}), "
                     f"pts for/against last10 median {f['pts_for_last10'].get('median')}"
                     f"/{(f.get('pts_against_last10') or {}).get('median')}")
    lines.append(f"PLAYERS (last {n_games} games; mean / median / min / max):")
    for p in r.players:
        stats = ", ".join(
            f"{k} {v.get('mean')}/{v.get('median')}/{v.get('min'):.0f}/{v.get('max'):.0f}"
            for k, v in p.last_n.items() if v
        )
        lines.append(f"- {p.name} ({p.games} games): {stats}; last-5 minutes {p.minutes_trend}")
        if p.vs_opponent:
            lines.append("    vs tonight's opponent: " + "; ".join(
                f"{g['date']} {g['pts']}p/{g['ast']}a/{g['reb']}r {g['min']}min {g['wl']}"
                for g in p.vs_opponent))
        else:
            lines.append("    vs tonight's opponent: no games this season")
    if r.injuries_ok:
        if r.injuries:
            lines.append("INJURY REPORT (ESPN):")
            lines += [f"- {i['player']} ({i['team']}): {i['status']}"
                      + (f" — {i['comment'][:120]}" if i.get("comment") else "") for i in r.injuries]
        else:
            lines.append("INJURY REPORT (ESPN): nobody listed for either team.")
    else:
        lines.append("INJURIES: NOT AVAILABLE. Do not assume anyone is healthy.")
    return "\n".join(lines)
