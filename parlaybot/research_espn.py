"""NBA research from ESPN's public JSON (no key). Default source, because
stats.nba.com times out from datacenter IPs like the VPS.

Endpoints (unofficial but long-standing; shapes parsed defensively):
  teams      site.api.espn.com/apis/site/v2/sports/basketball/nba/teams
  schedule   .../teams/{id}/schedule        -> team form (record, last 10, points)
  roster     .../teams/{id}/roster          -> player name -> ESPN athlete id
  injuries   .../injuries                   -> Out / Doubtful / Questionable / Day-To-Day
  game log   site.web.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/{id}/gamelog

Run `parlaybot probe` on the VPS to confirm each one parses.
"""

from __future__ import annotations

import re
import statistics
import time
import unicodedata
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from .research import GameResearch, PlayerReport

SITE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
WEB = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba"

BLOCKING = ("out", "doubtful", "suspen")          # never pick props on these players
CAUTION = ("questionable", "day-to-day", "probable", "game time")


def norm_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z ]", "", s.lower())
    return " ".join(w for w in s.split() if w not in {"jr", "sr", "ii", "iii", "iv"})


def _walk(obj):
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            yield cur
            stack.extend(v for v in cur.values() if isinstance(v, (dict, list)))
        elif isinstance(cur, list):
            stack.extend(cur)


def _num(v) -> float | None:
    if isinstance(v, dict):
        v = v.get("value", v.get("displayValue"))
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _summ(vals: list[float]) -> dict:
    if not vals:
        return {}
    return {"mean": round(statistics.fmean(vals), 1), "median": round(statistics.median(vals), 1),
            "min": min(vals), "max": max(vals)}


class EspnResearch:
    def __init__(self, timeout: int = 20, pause: float = 0.25, session: requests.Session | None = None):
        self.timeout, self.pause = timeout, pause
        self.http = session or requests.Session()
        self.http.headers.update({
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.espn.com/",
            "Origin": "https://www.espn.com",
        })
        self._teams: list[dict] | None = None
        self._injuries: list[dict] | None = None
        self._player_meta: dict[str, dict] = {}
        self._gamelogs: dict[str, tuple[float, list[dict]]] = {}
        self._scoring = None
        self._scoring_loaded = False
        self.injuries_ok = False

    # ------------------------------------------------------------ http
    def _get(self, url: str) -> dict:
        try:
            r = self.http.get(url, timeout=self.timeout)
        except requests.RequestException as e:
            raise RuntimeError(f"ESPN {type(e).__name__}") from None
        if not r.ok:
            raise RuntimeError(f"ESPN HTTP {r.status_code} for {url.split('/nba/')[-1]}")
        time.sleep(self.pause)
        return r.json()

    # ----------------------------------------------------------- teams
    def teams(self) -> list[dict]:
        if self._teams is None:
            data = self._get(f"{SITE}/teams")
            seen, out = set(), []
            for d in _walk(data):
                if {"id", "abbreviation", "displayName"} <= d.keys() and d["id"] not in seen:
                    seen.add(d["id"])
                    out.append(d)
            self._teams = out
        return self._teams

    def find_teams(self, text: str) -> list[dict]:
        low = text.lower()
        hits = []
        for t in self.teams():
            # Most specific key wins: full name, then nickname, then city.
            keys = [t.get("displayName"), t.get("shortDisplayName"), t.get("name"), t.get("location")]
            for rank, k in enumerate(keys):
                if k and re.search(rf"\b{re.escape(k.lower())}\b", low):
                    hits.append((rank, low.find(k.lower()), t))
                    break
        # Teams matched by full name or nickname come first (in title order); city-only
        # matches ("Los Angeles" fits both LA teams) only fill in if needed.
        strong = [t for r, p, t in sorted((h for h in hits if h[0] <= 2), key=lambda h: h[1])]
        weak = [t for r, p, t in sorted((h for h in hits if h[0] > 2), key=lambda h: h[1])]
        out = strong + [t for t in weak if t not in strong]
        return out[:2]

    # ------------------------------------------------------------ form
    def team_form(self, team: dict) -> dict:
        data = self._get(f"{SITE}/teams/{team['id']}/schedule")
        games = []
        for ev in data.get("events") or []:
            comp = (ev.get("competitions") or [{}])[0]
            done = ((comp.get("status") or ev.get("status") or {}).get("type") or {}).get("completed")
            if not done:
                continue
            me = opp = None
            for c in comp.get("competitors") or []:
                cid = str(c.get("id") or (c.get("team") or {}).get("id"))
                (me, opp) = (c, opp) if cid == str(team["id"]) else (me, c)
            if not me or not opp:
                continue
            pf, pa = _num(me.get("score")), _num(opp.get("score"))
            win = me.get("winner")
            if win is None and pf is not None and pa is not None:
                win = pf > pa
            games.append({"date": ev.get("date", ""), "win": bool(win), "pf": pf, "pa": pa})
        games.sort(key=lambda g: g["date"], reverse=True)
        last = games[:10]
        return {
            "games": len(games),
            "record": f"{sum(g['win'] for g in games)}-{sum(not g['win'] for g in games)}",
            "last10": f"{sum(g['win'] for g in last)}-{sum(not g['win'] for g in last)}",
            "pts_for_last10": _summ([g["pf"] for g in last if g["pf"] is not None]),
            "pts_against_last10": _summ([g["pa"] for g in last if g["pa"] is not None]),
        }

    # ---------------------------------------------------------- roster
    def roster(self, team: dict) -> dict[str, str]:
        data = self._get(f"{SITE}/teams/{team['id']}/roster")
        out = {}
        for d in _walk(data.get("athletes", data)):
            if "id" in d and d.get("displayName") and ("position" in d or "jersey" in d or "fullName" in d):
                out[norm_name(d["displayName"])] = str(d["id"])
                position = d.get("position") or {}
                self._player_meta[str(d["id"])] = {"position": position.get("abbreviation") if isinstance(position, dict) else str(position),
                                                     "team": team.get("displayName"), "name": d["displayName"]}
        return out

    def scoring_averages(self):
        """Current-season scoring averages, including unqualified players; fail closed."""
        if self._scoring_loaded:
            return self._scoring
        self._scoring_loaded = True
        try:
            now=datetime.now(ZoneInfo("America/New_York"))
            season=now.year+1 if now.month>=10 else now.year
            data=self._get(f"{WEB.rsplit('/athletes',1)[0]}/statistics/byathlete?limit=1000&season={season}&seasontype=2&isqualified=false")
            page=data.get('pagination') or {}
            entries=data.get('athletes') or []
            if page.get('pages') != 1 or page.get('count') != len(entries):
                raise ValueError('incomplete scoring leaderboard')
            category=next(c for c in data['categories'] if c.get('name')=='offensive')
            idx=category['names'].index('avgPoints')
            averages={}
            for entry in entries:
                athlete=entry.get('athlete') or {}
                off=next(c for c in entry.get('categories',[]) if c.get('name')=='offensive')
                value=_num(off['values'][idx])
                if athlete.get('id') and value is not None:
                    averages[str(athlete['id'])]=value
            self._scoring=averages
        except (RuntimeError,ValueError,KeyError,IndexError,StopIteration,TypeError):
            self._scoring={}
        return self._scoring

    # -------------------------------------------------------- injuries
    def injuries(self) -> list[dict]:
        if self._injuries is None:
            try:
                data = self._get(f"{SITE}/injuries")
                out = []
                for block in data.get("injuries") or []:
                    team = block.get("displayName") or ""
                    for inj in block.get("injuries") or []:
                        ath = inj.get("athlete") or {}
                        name = ath.get("displayName") or ath.get("fullName")
                        status = inj.get("status") or (inj.get("type") or {}).get("description") or ""
                        if name:
                            out.append({"player": name, "team": team or
                                        ((ath.get("team") or {}).get("displayName") or ""),
                                        "status": str(status),
                                        "comment": inj.get("shortComment") or inj.get("longComment") or ""})
                self._injuries = out
                self.injuries_ok = True
            except (RuntimeError, ValueError):
                self._injuries = []
                self.injuries_ok = False
        return self._injuries

    # --------------------------------------------------------- gamelog
    def gamelog(self, athlete_id: str) -> list[dict]:
        cached=self._gamelogs.get(str(athlete_id))
        if cached and time.monotonic()-cached[0]<900:
            return cached[1]
        data = self._get(f"{WEB}/athletes/{athlete_id}/gamelog")
        labels = [str(x).upper() for x in (data.get("labels") or [])]
        meta = data.get("events") or {}
        col = {k: labels.index(k) for k in ("MIN", "PTS", "REB", "AST", "3PT") if k in labels}
        if "PTS" not in col:
            return []
        rows, seen = [], set()
        season_types = data.get("seasonTypes") or []
        selected_season = next((s for s in season_types if "regular season" in str(s.get("displayName", "")).lower()),
                               season_types[0] if season_types else {})
        today = datetime.now(ZoneInfo("America/New_York"))
        start_year = today.year if today.month >= 10 else today.year - 1
        expected_season = f"{start_year}-{(start_year + 1) % 100:02d}"
        for cat in selected_season.get("categories") or []:
            for e in cat.get("events") or []:
                eid, stats = str(e.get("eventId")), e.get("stats") or []
                if eid in seen or len(stats) < len(labels):
                    continue
                seen.add(eid)
                m = meta.get(eid, {}) if isinstance(meta, dict) else {}

                def val(k):
                    if k not in col:
                        return 0.0
                    raw = str(stats[col[k]])
                    if k == "3PT":
                        raw = raw.split("-")[0]
                    if k == "MIN" and ":" in raw:
                        parts = raw.split(":")
                        if len(parts) == 2 and _num(parts[0]) is not None and _num(parts[1]) is not None:
                            return _num(parts[0]) + _num(parts[1]) / 60
                    return _num(raw) or 0.0
                three = str(stats[col["3PT"]]) if "3PT" in col else ""
                made_attempted = three.split("-")
                result_text = str(m.get("score") or m.get("gameResult") or "")
                score = re.search(r"(\d+)\s*[-–]\s*(\d+)", result_text)
                season = selected_season
                season_tag = str(season.get("id") or season.get("type") or season.get("name") or season.get("displayName") or "").lower()
                rows.append({"date": m.get("gameDate", ""), "opp": ((m.get("opponent") or {}).get("abbreviation") or ""),
                             "wl": m.get("gameResult", ""), "MIN": val("MIN"), "PTS": val("PTS"),
                             "REB": val("REB"), "AST": val("AST"), "3PM": val("3PT"),
                             "3PA": _num(made_attempted[1]) if len(made_attempted) == 2 else None,
                             "margin": abs(int(score.group(1))-int(score.group(2))) if score else None,
                             "available_stats": ["3PM" if k == "3PT" else k for k in col],
                             "regular_season_verified": "regular season" in season_tag and expected_season in season_tag})
        rows.sort(key=lambda r: r["date"], reverse=True)
        self._gamelogs[str(athlete_id)]=(time.monotonic(),rows)
        return rows

    # ------------------------------------------------------------ main
    def research(self, label: str, market_texts: list[str] | None = None, *_,
                 players: list[str] | None = None, n_games: int = 15, **__) -> GameResearch:
        teams = self.find_teams(label + " " + " ".join(market_texts or [])[:2000])
        res = GameResearch(ok=False, teams=[t["displayName"] for t in teams])
        if len(teams) != 2:
            res.errors.append(f"could not identify both teams from '{label}'")
            return res
        try:
            for t in teams:
                res.team_form[t["displayName"]] = self.team_form(t)
        except (RuntimeError, ValueError, KeyError) as e:
            res.errors.append(f"team form: {e}")
            return res
        res.ok = True

        names = {t["displayName"] for t in teams}
        res.injuries = [i for i in self.injuries() if i["team"] in names]
        res.injuries_ok = self.injuries_ok

        if players is not None:
            try:
                rosters = {t["abbreviation"]: self.roster(t) for t in teams}
                res.rosters = {t["displayName"]:[self._player_meta[pid]["name"] for pid in rosters[t["abbreviation"]].values()] for t in teams}
                averages=self.scoring_averages()
                if not averages:
                    res.errors.append("scoring leaders unavailable; star classification disabled")
                res.scoring_leaders=[]
                for t in teams:
                    ranked=sorted(((averages[pid], self._player_meta[pid]["name"]) for pid in rosters[t["abbreviation"]].values() if pid in averages),reverse=True)
                    if len(ranked)>=2:
                        res.scoring_leaders.extend((t["displayName"],name) for _,name in ranked[:2])
            except (RuntimeError, ValueError) as e:
                res.errors.append(f"rosters: {e}")
                rosters = {}
                res.scoring_leaders=[]
            for name in players:
                key = norm_name(name)
                team_abbr = next((a for a, r in rosters.items() if key in r), None)
                if not team_abbr:
                    continue
                opp = next(t["abbreviation"] for t in teams if t["abbreviation"] != team_abbr)
                try:
                    log = self.gamelog(rosters[team_abbr][key])
                except (RuntimeError, ValueError) as e:
                    res.errors.append(f"gamelog {name}: {e}")
                    continue
                if not log:
                    continue
                last = log[:n_games]
                res.players.append(PlayerReport(
                    name=name, player_id=int(rosters[team_abbr][key]), games=len(log),
                    last_n={s: _summ([r[s] for r in last]) for s in ("PTS", "AST", "REB", "3PM")},
                    vs_opponent=[{"date": r["date"][:10], "pts": int(r["PTS"]), "ast": int(r["AST"]),
                                  "reb": int(r["REB"]), "min": r["MIN"], "wl": r["wl"]}
                                 for r in log if r["opp"] == opp][:5],
                    minutes_trend=[r["MIN"] for r in last[:5]],
                    position=self._player_meta.get(rosters[team_abbr][key], {}).get("position"),
                    team=self._player_meta.get(rosters[team_abbr][key], {}).get("team"),
                    game_logs=[{**r, **{k: None for k in ("MIN", "PTS", "REB", "AST", "3PM")
                                              if k not in r.get("available_stats", [])}}
                               for r in log if r.get("regular_season_verified") and r.get("MIN", 0) > 0],
                ))
        return res


def blocked_players(injuries: list[dict]) -> set[str]:
    return {norm_name(i["player"]) for i in injuries
            if any(b in i["status"].lower() for b in BLOCKING)}
