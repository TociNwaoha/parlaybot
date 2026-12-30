"""Phase 1 objective filters. Missing or ambiguous evidence fails closed."""
from __future__ import annotations

import math
import os
import re
import statistics
import unicodedata
from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta
from typing import Any

STRATEGY_SPEC_VERSION = 14
SPEC_VERSION = STRATEGY_SPEC_VERSION


@dataclass(frozen=True)
class Strategy:
    code: str
    mode: str
    min_legs: int
    max_legs: int
    min_leg_price: float
    max_leg_price: float
    min_edge: float
    max_picks: int
    min_combo_price: float = .333
    max_combo_price: float = .625
    min_hits_l10: int = 8
    min_hits_l15: int = 11
    min_cushion: float = .15
    min_median_minutes: float = 24
    min_floor_minutes: float = 15
    min_tip_minutes: int = 10
    reb_forward_min_median: float = 7
    guard_ast_min_median: float = 4
    non_guard_ast_min_median: float = 6.5
    pts_min_median: float = 15
    max_legs_per_game: int = 3


def strategies(live_enabled: bool) -> tuple[Strategy, ...]:
    defaults = (Strategy("A", "live" if live_enabled else "paper", 2, 5, .55, .93, .04, 5, max_combo_price=.667),
                Strategy("C", "paper", 2, 6, .70, .93, .04, 3),
                Strategy("B", "paper", 1, 3, .55, .85, .06, 1))
    aliases = {"min_hits_l10":"PROP_MIN_HITS_L10","min_hits_l15":"PROP_MIN_HITS_L15",
               "min_cushion":"PROP_MIN_CUSHION","min_median_minutes":"PROP_MIN_MEDIAN_MIN",
               "min_floor_minutes":"PROP_MIN_FLOOR_MIN"}
    result = []
    for strategy in defaults:
        changes = {}
        for f in fields(strategy):
            if f.name in ("code", "mode"):
                continue
            raw = os.environ.get(f"STRATEGY_{strategy.code}_{f.name.upper()}")
            if raw in (None, "") and f.name in aliases:
                raw = os.environ.get(aliases[f.name])
            if raw not in (None, ""):
                current = getattr(strategy, f.name)
                value = int(raw) if isinstance(current, int) else float(raw)
                if not math.isfinite(value) or value < 0:
                    raise ValueError(f"invalid setting for strategy {strategy.code}: {f.name}")
                changes[f.name] = value
        updated = replace(strategy, **changes)
        result.append(replace(updated, max_picks=min(updated.max_picks, {"A":5,"C":3,"B":1}[updated.code])))
    return tuple(result)


def _number(value):
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError):
        return None


def _minutes(value):
    if isinstance(value, str) and ":" in value:
        parts = value.split(":")
        if len(parts) != 2:
            return None
        mins, secs = (_number(x) for x in parts)
        return mins + secs / 60 if mins is not None and secs is not None and 0 <= secs < 60 else None
    return _number(value)


def _stat(game: dict, stat: str):
    if stat == "PRA":
        vals = [_number(game.get(k)) for k in ("PTS", "REB", "AST")]
        return sum(vals) if all(v is not None for v in vals) else None
    return _number(game.get(stat))


def top_two_stats(games):
    """Exactly two highest normalized L10 medians; missing evidence fails closed."""
    rows=games[:10]
    if len(rows)<10:
        return None
    medians={}
    for key,norm in (("PTS",15),("REB",6),("AST",4)):
        values=[_number(g.get(key)) for g in rows]
        if any(v is None for v in values):
            return None
        medians[key]=statistics.median(values)/norm
    return sorted(medians, key=lambda k: (-medians[k],k))[:2]


def evaluate_leg(candidate: Any, games: list[dict], position: str | None,
                 injury_status: str | None, tip: datetime, now: datetime,
                 strategy: Strategy, injury_report_ok: bool = True, *,
                 team=None, spread_favorite=None, spread_margin=None, spread_required=False, is_star=True, returning_teammates=()) -> dict:
    """Evaluate one candidate. Game logs must be regular-season games played, newest first."""
    checks = {}
    measurements = {}
    p = _number(candidate.cost)
    checks["price"] = p is not None and strategy.min_leg_price <= p <= min(strategy.max_leg_price, .93)
    checks["combo_eligible"] = strategy.code == "B" or getattr(candidate, "combo_enabled", None) is True
    checks["tip"] = tip - now >= timedelta(minutes=max(10, strategy.min_tip_minutes))
    status = (injury_status or "").strip().lower()
    checks["injury"] = injury_report_ok and not any(x in status for x in ("out", "doubtful", "suspend"))
    caution = any(x in status for x in ("questionable", "day-to-day", "day to day", "game time"))
    measurements["injury_status"] = injury_status or "not listed"
    measurements["caution"] = caution
    if candidate.kind == "moneyline":
        checks["moneyline_price"] = p is not None and .55 <= p <= min(.90, strategy.max_leg_price)
    elif candidate.kind == "prop":
        stat = candidate.stat
        line = _number(candidate.line)
        checks["over_side"] = candidate.side == "SIDE_BUY" and (
            "over" in (candidate.outcome or "").lower() or getattr(candidate, "affirmative_over", False))
        checks["stat"] = stat in ("PTS", "REB", "AST", "PRA") and line is not None
        recent = games[:15]
        vals = [_stat(g, stat) for g in recent] if stat in ("PTS", "REB", "AST", "3PM", "PRA") else []
        valid10 = len(vals) >= 10 and all(v is not None for v in vals[:10])
        valid15 = len(vals) >= 10 and all(v is not None for v in vals)
        inclusive = getattr(candidate, "line_inclusive", False)
        hit = (lambda value: value >= line) if inclusive else (lambda value: value > line)
        h10 = sum(hit(v) for v in vals[:10]) if valid10 and line is not None else None
        h15 = sum(hit(v) for v in vals) if valid15 and line is not None else None
        n15 = len(vals) if valid15 else len(recent)
        required15 = strategy.min_hits_l15 if n15 >= 15 else max(0, math.ceil(.73 * n15))
        median = statistics.median(vals[:10]) if valid10 else None
        cushion = 1 - line / median if median and line is not None else None
        top2 = top_two_stats(recent)
        valid_values = [v for v in vals if v is not None]
        mean = statistics.fmean(valid_values) if len(valid_values) == len(vals) and len(vals) >= 10 else None
        cv = statistics.stdev(valid_values) / mean if mean and mean > 0 and len(valid_values) > 1 else None
        measurements.update(hits_l10=h10, hits_l15=h15, median=median, cushion=cushion,
                            line_comparison="at least" if inclusive else "over", games_l15=n15, required_l15=required15,
                            top_two=top2, cv=cv, is_star=bool(is_star), stat=stat,
                            returning_teammates=list(returning_teammates))
        checks["top_two_stat"] = stat not in ("REB","AST") or (top2 is not None and stat in top2)
        checks["hits_l10"] = h10 is not None and h10 >= strategy.min_hits_l10
        checks["hits_l15"] = h15 is not None and n15 >= 10 and h15 >= required15
        checks["cushion"] = cushion is not None and cushion + 1e-12 >= strategy.min_cushion
        mins = [_minutes(g.get("MIN")) for g in recent[:5]]
        minute_median = statistics.median(mins) if len(mins) == 5 and all(m is not None for m in mins) else None
        measurements["minutes_l5"] = mins
        measurements["median_minutes_l5"] = minute_median
        checks["minutes_median"] = minute_median is not None and minute_median >= strategy.min_median_minutes
        checks["minutes_floor"] = len(mins) == 5 and all(
            m is not None and (m >= strategy.min_floor_minutes or
            (_number(g.get("margin")) is not None and abs(_number(g.get("margin"))) >= 20))
            for m, g in zip(mins, recent[:5]))
        pos = (position or "").upper()
        if stat == "REB":
            checks["role"] = bool(median is not None and ("C" in pos or ("F" in pos and median >= strategy.reb_forward_min_median)))
        elif stat == "AST":
            checks["role"] = bool(median is not None and (("G" in pos and median >= max(4, strategy.guard_ast_min_median)) or (pos and "G" not in pos and median >= max(6.5, strategy.non_guard_ast_min_median))))
            measurements["non_guard_assist"] = bool(checks["role"] and "G" not in pos)
        elif stat == "PTS":
            checks["role"] = median is not None and median >= strategy.pts_min_median
        elif stat == "3PM":
            checks["role"] = False
        elif stat == "PRA":
            checks["role"] = True
        else:
            checks["role"] = False
    else:
        checks["kind"] = False
    if candidate.kind == "prop":
        checks["team_known"] = bool(team) if spread_required else True
        if stat in ("PTS", "PRA") and spread_required:
            checks["spread_known"] = bool(spread_favorite and spread_margin is not None)
            favorite = bool(team and spread_favorite and team.casefold() == spread_favorite.casefold())
            configured_spread = _number(os.environ.get("BLOWOUT_SPREAD", "9"))
            configured_pct = _number(os.environ.get("BLOWOUT_MAX_LINE_PCT", ".75"))
            if configured_spread is None or configured_spread < 0 or configured_pct is None or not 0 < configured_pct <= 1:
                raise ValueError("invalid blowout setting")
            threshold = min(9, configured_spread)
            max_pct = min(.75, configured_pct)
            triggered = bool(is_star and favorite and spread_margin is not None and spread_margin >= threshold)
            measurements["spread_favorite"] = spread_favorite
            measurements["spread_margin"] = spread_margin
            measurements["blowout_triggered"] = triggered
            checks["blowout_line"] = not triggered or (line is not None and median is not None and line <= median * max_pct + 1e-12)
    return color_report(checks, measurements)


def color_report(checks, measurements):
    reasons = [key for key, passed in checks.items() if not passed]
    cautions = []
    allowed = set()
    if "hits_l10" in reasons and measurements.get("hits_l10") == 7:
        allowed.add("hits_l10"); cautions.append("7 of last 10")
    cushion = measurements.get("cushion")
    if "cushion" in reasons and cushion is not None and .10 <= cushion < .15:
        allowed.add("cushion"); cautions.append("cushion 10–15%")
    if measurements.get("non_guard_assist"):
        cautions.append("non-guard assist: explain primary ball-handler role")
    if measurements.get("caution"):
        cautions.append("questionable/day-to-day injury")
    if measurements.get("blowout_triggered"):
        cautions.append("favored by 9+ points: blowout risk")
    if measurements.get("returning_teammates"):
        cautions.append("teammate returning: " + ", ".join(measurements["returning_teammates"]))
    hard = [x for x in reasons if x not in allowed]
    color = "RED" if hard or len(cautions) > 1 else "YELLOW" if cautions else "GREEN"
    n=measurements.get("games_l15") or 0
    premium_hits=13 if n>=15 else math.ceil(.87*n)
    if (color == "GREEN" and measurements.get("stat") in (measurements.get("top_two") or [])
            and (measurements.get("is_star") or (measurements.get("median_minutes_l5") or 0) >= 30)
            and (measurements.get("hits_l10") or 0) >= 9 and n>=10
            and (measurements.get("hits_l15") or 0) >= premium_hits
            and measurements.get("cv") is not None and measurements["cv"] <= .30):
        color = "PURPLE"
    return {"passed": color != "RED", "color": color,
            "color_reason": "; ".join(hard or cautions or ["all checks passed"]),
            "checks": checks, "measurements": measurements, "reasons": reasons}


def validate_parlay(strategy: Strategy, legs: list[dict], rationale: str = "", risks: str = "",
                    unanimous: bool = False, expected_blowout: bool = False, contender_clash: bool = False) -> list[str]:
    errors = []
    if not strategy.min_legs <= len(legs) <= strategy.max_legs:
        errors.append("leg count")
    symbols = [l.get("market_slug") for l in legs]
    if not all(symbols) or len(symbols) != len(set(symbols)):
        errors.append("same market")
    if any(not l.get("filter", {}).get("passed") for l in legs):
        errors.append("leg filter")
    for l in legs:
        snapshot = l.get("filter", {})
        if snapshot.get("color") != "YELLOW":
            continue
        why = str(l.get("why") or "").strip()
        reason = snapshot.get("color_reason", "")
        terms = ("handler|playmak|facilitat|initiator|runs? (?:the )?offen" if "non-guard assist" in reason else
                 "questionable|day.to.day|injur|health|scratch" if "injury" in reason else
                 "blowout|margin|minutes|fourth|rest" if "blowout" in reason else
                 "hit|recent|game|median|cushion|trend|form|sample")
        if len(why) < 12 or not re.search(terms, why, re.I):
            errors.append("yellow leg needs a written reason")
            break
    if any(l.get("stat") == "3PM" for l in legs):
        errors.append("3PM excluded")
    if len(legs) > 1 and any(l.get("combo_enabled") is not True for l in legs):
        errors.append("combo eligibility")
    prices = [_number(l.get("market_price")) for l in legs]
    combined = math.prod(prices) if prices and all(p is not None and 0 < p < 1 for p in prices) else None
    if combined is None or not strategy.min_combo_price <= combined <= strategy.max_combo_price:
        errors.append("combined price")
    games = [l.get("game_key") or l.get("event_slug") for l in legs]
    if any(not game for game in games):
        errors.append("missing game")
    props = [l for l in legs if l.get("kind") == "prop"]
    mls = [l for l in legs if l.get("kind") == "moneyline"]
    def favored_star_without_cushion(l):
        m=l.get("filter", {}).get("measurements", {})
        favorite=m.get("spread_favorite")
        team=l.get("team")
        favorite_or_unknown = not favorite or not team or str(favorite).casefold() == str(team).casefold()
        return l.get("is_star", True) and favorite_or_unknown and l.get("stat") in ("PTS", "PRA") and (m.get("cushion") or 0) < .25
    if expected_blowout and any(favored_star_without_cushion(l) for l in props):
        errors.append("A blowout cushion" if strategy.code == "A" else "blowout cushion")
    def names_injury_risk(l):
        pattern = r"questionable|day.to.day|game.time|injur|health|scratch"
        why = str(l.get("why", ""))
        player = str(l.get("player") or "")
        return bool(re.search(pattern, why, re.I) or (player and player.lower() in risks.lower() and re.search(pattern, risks, re.I)))
    if any(l.get("filter", {}).get("measurements", {}).get("caution") and not names_injury_risk(l) for l in legs):
        errors.append("questionable risk not named")
    if strategy.code == "A":
        if contender_clash and (mls or len({l.get("team") for l in props if l.get("team")}) < 2):
            errors.append("A contender clash needs props from both teams and no moneyline")
        if len(set(games)) != 1:
            errors.append("A same game")
        if len(mls) > 1 or not props:
            errors.append("A at most one moneyline and at least one prop")
        if not any(l.get("is_star") is True for l in props):
            errors.append("A star leg required")
        role_players=set()
        for l in props:
            if l.get("is_star") is True:
                continue
            m=l.get("filter",{}).get("measurements",{})
            minutes=m.get("median_minutes_l5")
            if minutes is None or minutes < 24:
                errors.append("A non-star lacks stable starter minutes")
            elif minutes < 30:
                role_players.add((l.get("team"),l.get("player")))
            if l.get("stat") not in (m.get("top_two") or []):
                errors.append("A non-star stat not in top two")
        if len(role_players)>1:
            errors.append("A at most one role player")
        for i, left in enumerate(props):
            for right in props[i+1:]:
                if not left.get("team") or left.get("team") != right.get("team") or not left.get("player") or left.get("player") == right.get("player"):
                    continue
                ls,rs=left.get("stat"),right.get("stat")
                if ls==rs and ls in ("REB","AST"):
                    errors.append("A teammate same rebound or assist stat")
                if ls in ("PTS","PRA") and rs in ("PTS","PRA") and not (left.get("is_star") is True and right.get("is_star") is True):
                    errors.append("A teammate scoring pair requires two stars")
        if any(l.get("stat") not in ("PTS", "REB", "AST", "PRA") for l in props):
            errors.append("A prop type")

    elif strategy.code == "B":
        if len(mls) != len(legs):
            errors.append("B moneylines only")
        if len(legs) > 1 and len(set(games)) != len(games):
            errors.append("B different games")
        if not unanimous:
            errors.append("B unanimity unavailable")
    elif strategy.code == "C":
        if len(props) != len(legs):
            errors.append("C props only")
        if any(games.count(g) > strategy.max_legs_per_game for g in set(games)):
            errors.append("C max per game")
        if (not re.search(r"weakest|weak.link|riskiest|biggest risk|most likely to (?:fail|lose)", risks, re.I)
                or not any(str(l.get("player") or l.get("market_slug") or "").lower() in risks.lower()
                           for l in props)):
            errors.append("C weakest leg not named")
    if mls and any(not re.search(r"injur|out|health|form|record|matchup|rest|pace|defen|offen|travel|back.to.back|rebound|shoot",
                                 str(l.get("why", "")), re.I) for l in mls):
        errors.append("moneyline reason")
    return errors
