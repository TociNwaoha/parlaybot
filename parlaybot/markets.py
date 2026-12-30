"""NBA market discovery on Polymarket US.

What the live API does (confirmed from Polymarket US docs/changelog, Nov 2026):
  * League/event LIST endpoints return only each game's primary market (the
    moneyline) since Oct 15, 2026. Spreads, totals and PLAYER PROPS only come
    back from the event DETAIL endpoint: GET /v1/events/slug/{slug}.
  * Two-sided markets are read from `marketSides[]`. Each side has `long`
    (true = the instrument's YES side) and a `description`. Buying the long side
    is SIDE_BUY; taking the other side is SIDE_SELL on the same instrument.
    `outcomes`/`outcome` are deprecated and only used as a fallback.
  * Market type: `sportsMarketType` (fine-grained string) and the deprecated
    `sportsMarketTypeV2` enum (MONEYLINE / SPREAD / TOTAL / PROP).
  * `comboEnabled` marks markets that can be combo legs.

The picker may only choose candidates returned here, so it can't invent a market.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

from .pm_client import PMError, PolymarketUS, amount

ET = ZoneInfo("America/New_York")

# Player stat props this strategy uses. Steals/blocks/doubles are too noisy.
def prop_stat(text: str) -> str | None:
    t = text.lower().replace("_", " ")
    if re.search(r"\bpra\b", t) or ("points" in t and "rebounds" in t and "assists" in t):
        return "PRA"
    if re.search(r"steal|block|double|triple|turnover", t):
        return None
    if re.search(r"\bthrees?\b|three[- ]point|3[- ]?pt|3-pointer", t):
        return "3PM"
    if "assist" in t:
        return "AST"
    if "rebound" in t:
        return "REB"
    if "point" in t:
        return "PTS"
    return None
_PERIOD = re.compile(r"half|quarter|\b1h\b|\b2h\b|\bq[1-4]\b|first_|second_|third_|fourth_|race_to|margin",
                     re.I)
_TOTALISH = re.compile(r"spread|handicap|\btotal|over/under|team_total", re.I)

# Fallback title filter, used only when a market carries no type fields at all.
_keep = re.compile(r"\bwin|winner|moneyline|\bpoints?\b|\bassists?\b|\brebounds?\b|\bthrees?\b", re.I)


def _team_names() -> set[str]:
    from nba_api.stats.static import teams
    names = set()
    for t in teams.get_teams():
        names |= {t["nickname"].lower(), t["full_name"].lower(), t["city"].lower(),
                  t["abbreviation"].lower()}
    return names


_TEAMS = _team_names()


def is_strategy_market(title: str, outcome: str) -> bool:
    """Title-only fallback: moneyline (outcome is a team) or a player stat line."""
    text = f"{title} {outcome}"
    if _PERIOD.search(text) or _TOTALISH.search(text):
        return False
    if outcome.strip().lower() in _TEAMS:
        return True
    return bool(_keep.search(text))


def classify(m: dict) -> tuple[str, str | None] | None:
    """Return ("moneyline", None) | ("prop", STAT) | None for markets we don't use."""
    st = str(m.get("sportsMarketType") or "").lower()
    v2 = str(m.get("sportsMarketTypeV2") or "").upper()
    mt = str(m.get("marketType") or "").lower()
    title = f"{m.get('title') or ''} {m.get('question') or ''}"
    typed = bool(st or v2 or mt)
    if not typed:
        return None
    if _PERIOD.search(st) or _PERIOD.search(title):
        return None
    if "MONEYLINE" in v2 or "moneyline" in st or mt == "moneyline":
        return ("moneyline", None)
    subject_type = str((m.get("subject") or {}).get("subjectType") or "").lower()
    if "PROP" in v2 or "player" in st or subject_type == "player":
        if _TOTALISH.search(st) and "player" not in st:
            return None
        stat = prop_stat(f"{st} {title}")
        return ("prop", stat) if stat else None
    return None


@dataclass
class Candidate:
    slug: str
    title: str
    outcome: str
    yes_ask: float | None = None     # best ask for the instrument's long (YES) side
    yes_bid: float | None = None     # best bid for the long side
    side: str = "SIDE_BUY"
    kind: str = "moneyline"          # moneyline | prop
    stat: str | None = None          # PTS / AST / REB / 3PM / PRA for props
    player: str | None = None
    line: float | None = None
    liquidity: float | None = None
    event_slug: str | None = None
    combo_enabled: bool | None = None
    game_key: str | None = None
    line_inclusive: bool = False
    affirmative_over: bool = False

    def price(self, side: str | None = None) -> float | None:
        """Cost per contract to take this leg on the given side (default: this candidate's)."""
        side = side or self.side
        if side == "SIDE_BUY":
            return self.yes_ask
        return None if self.yes_bid is None else round(1 - self.yes_bid, 4)

    @property
    def cost(self) -> float | None:
        return self.price()


@dataclass
class Game:
    label: str
    tip_time: datetime                  # UTC
    event_slugs: list[str] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)
    game_key: str | None = None
    spread_favorite: str | None = None
    spread_margin: float | None = None

    @property
    def players(self) -> list[str]:
        seen = []
        for c in self.candidates:
            if c.player and c.player not in seen:
                seen.append(c.player)
        return seen


def _parse_time(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def _events_from(resp) -> list[dict]:
    if isinstance(resp, dict):
        for k in ("events", "data", "items"):
            if isinstance(resp.get(k), list):
                return resp[k]
    return resp if isinstance(resp, list) else []


def fetch_nba_events(pm: PolymarketUS, league_slug: str = "nba", page: int = 100,
                     max_pages: int = 10) -> list[dict]:
    out: list[dict] = []
    for i in range(max_pages):
        resp = pm.league_events(league_slug, limit=page, offset=i * page)
        batch = _events_from(resp)
        out.extend(batch)
        if len(batch) < page:
            break
    return out


def fetch_event_detail(pm: PolymarketUS, slug: str) -> dict | None:
    try:
        r = pm.event_by_slug(slug)
    except PMError:
        return None
    return r.get("event", r) if isinstance(r, dict) else None


def slate_window(now_utc: datetime, min_minutes_before_tip: int) -> tuple[datetime, datetime]:
    """From now (+buffer) until 6am ET tomorrow, which covers all tonight's games."""
    start = now_utc + timedelta(minutes=min_minutes_before_tip)
    et_now = now_utc.astimezone(ET)
    end_et = (et_now + timedelta(days=1)).replace(hour=6, minute=0, second=0, microsecond=0)
    return start, end_et.astimezone(timezone.utc)


def _outcomes_list(m: dict) -> list[str]:
    o = m.get("outcomes")
    if isinstance(o, str):
        try:
            o = json.loads(o)
        except ValueError:
            o = None
    return [str(x) for x in o] if isinstance(o, list) else []


def _sides(m: dict) -> list[tuple[str, str]]:
    """[(SIDE_BUY|SIDE_SELL, description)] for the tradable sides of one instrument."""
    out = []
    sides = m.get("marketSides") or []
    if sides:
        has_long_flag = any(s.get("long") is not None for s in sides)
        for i, s in enumerate(sides):
            if s.get("tradable") is False:
                continue
            is_long = bool(s.get("long")) if has_long_flag else i == 0
            team = (s.get("team") or {}).get("name") if isinstance(s.get("team"), dict) else None
            desc = s.get("description") or s.get("identifier") or team or ("Yes" if is_long else "No")
            out.append(("SIDE_BUY" if is_long else "SIDE_SELL", str(desc)))
        return out
    outs = _outcomes_list(m)   # deprecated fallback: first outcome is the long side
    if len(outs) >= 2:
        return [("SIDE_BUY", outs[0]), ("SIDE_SELL", outs[1])]
    if m.get("outcome"):
        return [("SIDE_BUY", str(m["outcome"]))]
    return []


def candidates_from_market(m: dict, allow_noncombo: bool = False, include_unders: bool = False) -> list[Candidate]:
    if not m.get("slug") or m.get("closed") or m.get("active") is False:
        return []
    status = m.get("status")
    if status and status != "MARKET_STATUS_OPEN":
        return []
    if m.get("comboEnabled") is False and not allow_noncombo:
        return []
    kind = classify(m)
    title = m.get("title") or m.get("question") or ""
    if kind is None:
        # A typed market that classify() rejected (spread, total, race-to, quarter...) stays
        # rejected. Only markets with NO type fields at all get the title fallback.
        if any(m.get(k) for k in ("sportsMarketType", "sportsMarketTypeV2", "marketType")):
            return []
        sides = _sides(m)
        if not sides or not is_strategy_market(title, sides[0][1]):
            return []
        kind = ("moneyline", None)
    subject = m.get("subject") if isinstance(m.get("subject"), dict) else {}
    meta = m.get("metadata") if isinstance(m.get("metadata"), dict) else {}
    player = (subject.get("displayName") or subject.get("name") or meta.get("playerName")) if kind[0] == "prop" else None
    description = " ".join(str(m.get(k) or "") for k in ("title", "question"))
    milestone = (bool(re.search(r"\bat least\s+\d|\d\s*\+", description, re.I))
                 and not re.search(r"\b(?:not|never|fewer|under|less than|at most)\b", description, re.I))
    ask, bid = amount(m.get("bestAskQuote")), amount(m.get("bestBidQuote"))
    vol = m.get("volume") or m.get("liquidity")
    out = []
    for side, desc in _sides(m):
        if kind[0] == "prop" and side != "SIDE_BUY" and not (include_unders and milestone):
            continue
        out.append(Candidate(slug=m["slug"], title=title, outcome=desc, yes_ask=ask, yes_bid=bid,
                             side=side, kind=kind[0], stat=kind[1], player=player,
                             line=m.get("line"), liquidity=vol, combo_enabled=m.get("comboEnabled"),
                             line_inclusive=milestone,
                             affirmative_over=(milestone and desc.strip().lower() == "yes" and side == "SIDE_BUY")))
    return out


def _team_tokens(title: str) -> set[str]:
    return {w.lower() for w in re.findall(r"[A-Za-z]{3,}", title)} - {
        "the", "vs", "and", "will", "win", "points", "game", "over", "under", "more", "than",
        "score", "assists", "rebounds", "player", "total", "nba", "props",
    }


def main_spread(markets):
    """Find the full-game line with the most balanced actionable two-sided quotes."""
    choices = []
    for market in markets:
        if market.get("sportsMarketType") != "basketball_team_full_game_spread":
            continue
        if market.get("closed") or market.get("active") is False:
            continue
        sides = market.get("marketSides") or []
        if len(sides) != 2:
            continue
        quotes = [amount(side.get("quote")) for side in sides]
        if any(q is None or not .30 <= q <= .70 for q in quotes):
            continue
        for side in sides:
            try:
                line = float(str(side.get("description") or ""))
            except ValueError:
                continue
            team = side.get("team") or {}
            name = team.get("name") or team.get("alias")
            if line < 0 and name:
                choices.append((abs(quotes[0] - quotes[1]), abs(line), str(name)))
    if not choices:
        return None, None
    _, margin, favorite = min(choices)
    return favorite, margin


def build_slate(events: list[dict], now_utc: datetime, min_minutes_before_tip: int,
                detail: Callable[[str], dict | None] | None = None,
                allow_noncombo: bool = False, include_unders: bool = False) -> list[Game]:
    """detail(slug) -> full event (with props). Without it, only list-endpoint markets are used."""
    start, end = slate_window(now_utc, min_minutes_before_tip)
    games: list[Game] = []
    for ev in events:
        if ev.get("closed") or ev.get("archived") or ev.get("active") is False or ev.get("ended"):
            continue
        tip = _parse_time(ev.get("startTime"))
        if tip is None or not (start <= tip <= end):
            continue
        markets = ev.get("markets") or []
        if detail and ev.get("slug"):
            full = detail(ev["slug"])
            if full and full.get("markets"):
                markets = full["markets"]
        favorite, margin = main_spread(markets)
        cands = [c for m in markets for c in candidates_from_market(m, allow_noncombo=allow_noncombo, include_unders=include_unders)]
        game_key = str(ev.get("gameId") or ev.get("fixtureId") or ev.get("slug") or "")
        for candidate in cands:
            candidate.event_slug = ev.get("slug")
            candidate.game_key = game_key or None
        if not cands:
            continue
        title = ev.get("title") or ev.get("slug", "")
        home = next((g for g in games if g.tip_time == tip and
                     ((g.game_key == game_key and bool(game_key)) or
                      (not ev.get("gameId") and not ev.get("fixtureId") and
                       not (g.game_key and g.game_key.isdigit()) and _team_tokens(g.label) & _team_tokens(title)))), None)
        if home:
            home.event_slugs.append(ev.get("slug", ""))
            home.candidates.extend(cands)
        else:
            games.append(Game(label=title, tip_time=tip, event_slugs=[ev.get("slug", "")],
                              candidates=cands, game_key=game_key or None,
                              spread_favorite=favorite, spread_margin=margin))
    games.sort(key=lambda g: g.tip_time)
    return games


def attach_prices(pm: PolymarketUS, games: list[Game], per_game_cap: int = 60,
                  rate_per_sec: float = 8.0) -> None:
    """Keep moneylines + the most-traded props per game; fill missing quotes from BBO
    (one call per instrument). Public limit is 20 req/s/IP; stay well under it."""
    gap = 1.0 / rate_per_sec
    for g in games:
        ml = [c for c in g.candidates if c.kind == "moneyline"]
        props = sorted((c for c in g.candidates if c.kind == "prop"), key=lambda c: -(c.liquidity or 0))
        g.candidates = ml + props[: max(0, per_game_cap - len(ml))]
        need = sorted({c.slug for c in g.candidates if c.yes_ask is None and c.yes_bid is None})
        quotes = {}
        for slug in need:
            try:
                r = pm.bbo(slug)
                d = r.get("marketData", r) if isinstance(r, dict) else {}
                quotes[slug] = (amount(d.get("bestAsk")), amount(d.get("bestBid")))
            except PMError:
                pass
            time.sleep(gap)
        for c in g.candidates:
            if c.slug in quotes:
                c.yes_ask, c.yes_bid = quotes[c.slug]
        g.candidates = [c for c in g.candidates if c.cost is not None and 0 < c.cost < 1]
