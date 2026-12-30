"""Rebuild the saved Nov 20-Dec 2 tiers from the new stats feed and compare them.

Price, spread, injury status and returning teammates are the values saved with each prop at the time, because
the ALL-STAR plan has no past injury reports. Stats, minutes, scores, positions, teams and top scorers come
from the new feed, using only games before the day the prop was seen. Exit code 0 only if the gate passes.
"""
from __future__ import annotations

import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from parlaybot.config import load_config
from parlaybot.markets import Candidate
from parlaybot.purple_rules import History, build_players, norm_name, rate, rules_hash
from parlaybot.purple_test import connect, set_state
from parlaybot.stats_feed import StatsFeed, StatsUnavailable

ET = ZoneInfo("America/New_York")
REQUIRED = 0.95
COMPARED = ("hits_l10", "hits_l15", "games_l15", "median", "cushion", "median_minutes_l5", "top_two", "cv", "is_star")


def saved_props(conn):
    return conn.execute(
        "SELECT e.observed_at,e.market_slug,e.side,e.tip_time,e.player,e.team,e.stat,e.line,e.line_inclusive,e.price,e.tier,f.details "
        "FROM evaluated_legs e JOIN strategy_leg_filters f ON f.run_id=e.run_id AND f.market_slug=e.market_slug AND f.side=e.side AND f.strategy='A' "
        "WHERE e.tip_time<'2026-12-03T10:00' ORDER BY e.observed_at,e.id")


def same(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) < 1e-6
    return a == b


def compare(conn) -> dict:
    history, by_day = History(conn), {}
    matrix, first_seen = Counter(), {}
    differing, purple_mismatches, missing_players = Counter(), [], Counter()
    for seen, slug, side, tip, name, team, stat, line, inclusive, price, tier, details in saved_props(conn):
        saved = json.loads(details)
        checks, measured = saved["checks"], saved["measurements"]
        seen_at = datetime.fromisoformat(seen)
        day = seen_at.astimezone(ET).date().isoformat()
        if day not in by_day:
            players, stars = build_players(history.roster_as_of(day), history, day)
            index = defaultdict(list)
            for player in players:
                index[norm_name(player.name)].append(player)
            by_day[day] = index, stars
        index, stars = by_day[day]
        matches = index.get(norm_name(name or ""), [])
        player = next((p for p in matches if p.team == team), matches[0] if len(matches) == 1 else None)
        if player is None and team:
            missing_players[name] += 1
        candidate = Candidate(slug=slug, title="", outcome=saved["candidate"].get("outcome") or "", yes_ask=price, side=side, kind="prop", stat=stat,
                              player=name, line=line, combo_enabled=checks.get("combo_eligible"), line_inclusive=bool(inclusive),
                              affirmative_over=bool(checks.get("over_side")))
        status = measured.get("injury_status")
        rebuilt = rate(candidate, player, stars, injury_status=None if status == "not listed" else status,
                       returning=measured.get("returning_teammates") or [], tip=datetime.fromisoformat(tip), now=seen_at,
                       spread_favorite=measured.get("spread_favorite"), spread_margin=measured.get("spread_margin"))
        matrix[tier, rebuilt["color"]] += 1
        first_seen.setdefault((slug, side), (tier, rebuilt["color"]))
        if (tier == "PURPLE") != (rebuilt["color"] == "PURPLE"):
            changed = [k for k in COMPARED if not same(measured.get(k), rebuilt["measurements"].get(k))]
            changed += [k for k in sorted(set(checks) | set(rebuilt["checks"])) if checks.get(k) != rebuilt["checks"].get(k)]
            if (saved["candidate"].get("position") or "") != (player.position if player else ""):
                changed.append("position")
            differing.update(changed or ["no visible input difference"])
            purple_mismatches.append({"seen": seen, "market": slug, "saved": tier, "rebuilt": rebuilt["color"], "different": changed,
                                      "saved_values": {k: measured.get(k) for k in COMPARED},
                                      "rebuilt_values": {k: rebuilt["measurements"].get(k) for k in COMPARED}})

    def agreement(pairs):
        saved_purple = sum(n for (old, _), n in pairs.items() if old == "PURPLE")
        rebuilt_purple = sum(n for (_, new), n in pairs.items() if new == "PURPLE")
        both = pairs["PURPLE", "PURPLE"]
        return {"saved_purple": saved_purple, "rebuilt_purple": rebuilt_purple, "both": both,
                "saved_kept": both / saved_purple if saved_purple else 0, "rebuilt_confirmed": both / rebuilt_purple if rebuilt_purple else 0}
    total = agreement(matrix)
    return {"passed": total["saved_kept"] >= REQUIRED and total["rebuilt_confirmed"] >= REQUIRED, "hash": rules_hash(),
            "rows": sum(matrix.values()), "purple": total, "first_seen": agreement(Counter(first_seen.values())),
            "same_tier": sum(n for (a, b), n in matrix.items() if a == b), "matrix": {f"{a}->{b}": n for (a, b), n in sorted(matrix.items())},
            "different_inputs": dict(differing.most_common()), "players_not_in_feed": dict(missing_players.most_common(40)), "mismatches": purple_mismatches}


def main() -> int:
    cfg = load_config()
    conn = connect(cfg.db_path)
    now = datetime.now(timezone.utc)
    try:
        StatsFeed(os.environ.get("BALLDONTLIE_API_KEY", ""), conn).sync(now.astimezone(ET).date())
    except StatsUnavailable as exc:
        print(f"parity NOT run: {exc}")
        return 2
    result = {"at": now.isoformat(timespec="seconds"), **compare(conn)}
    set_state(conn, "parity", {k: v for k, v in result.items() if k != "mismatches"})
    conn.close()
    folder = cfg.base_dir / "data" / "purple-test"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "tier-parity.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "mismatches"}, indent=1))
    print("PARITY", "PASSED" if result["passed"] else "NOT PASSED: the recorder stays off")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
