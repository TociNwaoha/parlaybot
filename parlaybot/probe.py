"""`parlaybot probe`: capture the live shapes of every external data source in one
file (data/probe.json) plus a short printed summary. No secrets are read or written.
Send the summary (or the file) back when something doesn't parse."""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone

from .config import Config
from .markets import build_slate, candidates_from_market, fetch_event_detail, fetch_nba_events
from .pm_client import PMError, PolymarketUS


def _brief_market(m: dict) -> dict:
    return {
        "slug": m.get("slug"), "title": m.get("title"), "line": m.get("line"),
        "sportsMarketType": m.get("sportsMarketType"), "sportsMarketTypeV2": m.get("sportsMarketTypeV2"),
        "comboEnabled": m.get("comboEnabled"), "status": m.get("status"),
        "subject": {k: (m.get("subject") or {}).get(k) for k in ("name", "displayName", "subjectType")},
        "marketSides": [{k: s.get(k) for k in ("long", "description", "identifier", "tradable")}
                        for s in (m.get("marketSides") or [])],
        "bestAskQuote": m.get("bestAskQuote"), "bestBidQuote": m.get("bestBidQuote"),
        "outcomes": m.get("outcomes"), "keys": sorted(m.keys()),
    }


def probe_polymarket(cfg: Config, pm: PolymarketUS) -> dict:
    out: dict = {}
    events = fetch_nba_events(pm, cfg.pm_nba_league_slug)
    out["list_events"] = len(events)
    now = datetime.now(timezone.utc)
    upcoming = sorted((e for e in events if not e.get("ended") and not e.get("closed")),
                      key=lambda e: e.get("startTime") or "")
    upcoming = [e for e in upcoming if (e.get("startTime") or "") >= now.isoformat()[:19]] or upcoming
    if not upcoming:
        out["error"] = "no upcoming NBA events in list"
        return out
    ev = upcoming[0]
    out["sample_event"] = {"slug": ev.get("slug"), "title": ev.get("title"), "startTime": ev.get("startTime"),
                           "marketCounts": ev.get("marketCounts"), "list_markets": len(ev.get("markets") or [])}
    detail = fetch_event_detail(pm, ev["slug"])
    if not detail:
        out["detail_error"] = "event detail fetch failed"
        return out
    markets = detail.get("markets") or []
    out["detail_markets"] = len(markets)
    out["detail_keys"] = sorted(detail.keys())
    out["by_sportsMarketType"] = dict(Counter(str(m.get("sportsMarketType")) for m in markets).most_common(40))
    out["by_sportsMarketTypeV2"] = dict(Counter(str(m.get("sportsMarketTypeV2")) for m in markets))
    out["comboEnabled"] = dict(Counter(str(m.get("comboEnabled")) for m in markets))
    seen, samples = set(), []
    for m in markets:
        t = m.get("sportsMarketType")
        if t not in seen:
            seen.add(t)
            samples.append(_brief_market(m))
    out["one_market_per_type"] = samples[:25]
    cands = [c for m in markets for c in candidates_from_market(m)]
    out["parsed_candidates"] = dict(Counter(f"{c.kind}:{c.stat or ''}" for c in cands))
    out["parsed_examples"] = [{"slug": c.slug, "kind": c.kind, "stat": c.stat, "player": c.player,
                               "line": c.line, "side": c.side, "outcome": c.outcome, "cost": c.cost}
                              for c in cands[:12]]
    games = build_slate(events, now, cfg.min_minutes_before_tip, detail=lambda s: fetch_event_detail(pm, s))
    out["tonight_games"] = [{"label": g.label, "tip": g.tip_time.isoformat(),
                             "candidates": dict(Counter(c.kind for c in g.candidates))} for g in games]
    return out


def probe_espn(cfg: Config) -> dict:
    from .research_espn import EspnResearch
    e = EspnResearch(timeout=cfg.nba_timeout, pause=0.2)
    out: dict = {}
    try:
        teams = e.teams()
        out["teams"] = len(teams)
    except RuntimeError as ex:
        return {"teams_error": str(ex)}
    inj = e.injuries()
    out["injuries_ok"], out["injuries_listed"] = e.injuries_ok, len(inj)
    out["injury_examples"] = inj[:5]
    t = next((x for x in teams if x.get("abbreviation") in ("GS", "BOS", "DEN")), teams[0])
    try:
        out["team_form_sample"] = {t["displayName"]: e.team_form(t)}
    except (RuntimeError, ValueError, KeyError) as ex:
        out["team_form_error"] = str(ex)
    try:
        roster = e.roster(t)
        out["roster_size"] = len(roster)
        if roster:
            name, aid = next(iter(roster.items()))
            log = e.gamelog(aid)
            out["gamelog_sample"] = {"player": name, "games": len(log), "last3": log[:3]}
    except (RuntimeError, ValueError) as ex:
        out["roster_or_gamelog_error"] = str(ex)
    return out


def run_probe(cfg: Config) -> int:
    pm = PolymarketUS(cfg.pm_key_id, cfg.pm_secret_key, cfg.pm_api_base, cfg.pm_gateway_base)
    result = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    try:
        result["polymarket"] = probe_polymarket(cfg, pm)
    except PMError as ex:
        result["polymarket"] = {"error": str(ex)}
    result["espn"] = probe_espn(cfg)
    path = cfg.base_dir / "data" / "probe.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=1, default=str))
    p, e = result["polymarket"], result["espn"]
    print(f"probe written to {path}")
    for k in ("error", "detail_error"):
        if p.get(k):
            print(f"polymarket {k}: {p[k]}")
    print(f"polymarket: {p.get('list_events')} list events; sample {p.get('sample_event', {}).get('title')} "
          f"-> {p.get('detail_markets')} markets in detail")
    print(f"  types: {p.get('by_sportsMarketType')}")
    print(f"  parsed: {p.get('parsed_candidates')}")
    print(f"  tonight: {len(p.get('tonight_games') or [])} games {p.get('tonight_games')}")
    print(f"espn: teams={e.get('teams')} injuries_ok={e.get('injuries_ok')} ({e.get('injuries_listed')} listed) "
          f"roster={e.get('roster_size')} gamelog_games={(e.get('gamelog_sample') or {}).get('games')}")
    for k, v in e.items():
        if k.endswith("error"):
            print(f"  espn {k}: {v}")
    return 0
