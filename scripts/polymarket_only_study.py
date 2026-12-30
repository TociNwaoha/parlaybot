"""Study only: coverage of Polymarket settled props, and tiers rebuilt from them. See data/polymarket-study/method.md."""
import json
import math
import re
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from parlaybot.markets import Candidate
from parlaybot.purple_rules import Player, norm_name, rate, team_name
from parlaybot.strategy_phase1 import color_report

ET, FOLDER, STATS, PARTS = ZoneInfo("America/New_York"), BASE / "data" / "polymarket-study", ("PTS", "REB", "AST", "PRA"), ("PTS", "REB", "AST")
INF = math.inf


def brackets(rows):
    """rows: (stat, line, yes) for one player-game -> {stat: (low, high) or None}, plus counts."""
    low, high, known, thresholds = dict.fromkeys(STATS, 0), dict.fromkeys(STATS, INF), set(), Counter()
    for stat, line, yes in rows:
        if yes not in (0, 1) or line is None:
            continue
        known.add(stat)
        thresholds[stat] += 1
        if yes == 1:
            low[stat] = max(low[stat], math.ceil(line))
        else:
            high[stat] = min(high[stat], math.ceil(line) - 1)
    own = {s: (low[s], high[s]) for s in known}
    bad = {s for s in STATS if low[s] > high[s]}
    if not bad:
        for _ in range(4):
            low["PRA"] = max(low["PRA"], sum(low[s] for s in PARTS))
            high["PRA"] = min(high["PRA"], sum(high[s] for s in PARTS))
            for s in PARTS:
                others = [o for o in PARTS if o != s]
                high[s] = min(high[s], high["PRA"] - sum(low[o] for o in others))
                low[s] = max(low[s], low["PRA"] - sum(high[o] for o in others))
        if any(low[s] > high[s] for s in STATS):
            bad = set(STATS)
    if set(PARTS) <= known:
        known.add("PRA")
    return {s: (low[s], high[s]) if s in known and s not in bad else None for s in STATS}, thresholds, own, bad


def estimate(bracket):
    if bracket is None:
        return None
    return bracket[0] if bracket[1] == INF else (bracket[0] + bracket[1]) / 2


def load_history():
    study = sqlite3.connect(f"file:{FOLDER / 'study.db'}?mode=ro", uri=True)
    games = {r[0]: r for r in study.execute("SELECT slug,title,start_time,finished,away,home,score,props,preseason FROM games WHERE preseason=0")}
    grouped, names, teams, inclusive = defaultdict(list), {}, {}, Counter()
    for slug, player, team, stat, line, inc, yes in study.execute("SELECT game_slug,player,team,stat,line,inclusive,yes FROM props"):
        if slug not in games:
            continue
        key = slug, norm_name(player or "")
        grouped[key].append((stat, line, yes))
        names[key[1]], teams[key] = player, team
        inclusive[inc] += 1
    history = defaultdict(list)
    for (slug, name), rows in grouped.items():
        game = games[slug]
        boxes, thresholds, own, bad = brackets(rows)
        score = re.fullmatch(r"(\d+)-(\d+)", game[6] or "")
        history[name].append({"slug": slug, "day": slug[-10:], "finished": game[3] or "", "team": team_name(teams[slug, name]), "boxes": boxes,
                              "visible": any(boxes.values()), "thresholds": thresholds, "bad": bad, "void_only": not any(y in (0, 1) for _, _, y in rows),
                              "margin": abs(int(score[1]) - int(score[2])) if score else None})
    for logs in history.values():
        logs.sort(key=lambda g: (g["day"], g["slug"]), reverse=True)
    return study, games, history, names, inclusive


def prior(history, name, seen_at):
    day, moment = seen_at.astimezone(ET).date().isoformat(), seen_at
    return [g for g in history.get(name, []) if g["visible"] and g["day"] < day and g["finished"]
            and datetime.fromisoformat(g["finished"].replace("Z", "+00:00")) < moment]


def share(a, b):
    return f"{a}/{b} ({a / b:.1%})" if b else "0/0"


def coverage(study, games, history, names, inclusive, live):
    print("\n## COVERAGE")
    with_props = [g for g in games.values() if g[7]]
    print("games", len(games), "with props", len(with_props), "dates", min(g[0][-10:] for g in with_props), "to", max(g[0][-10:] for g in with_props), "| line wording at-least/other", dict(inclusive))
    print("games without props", [g[0] for g in games.values() if not g[7]][:12])
    every = [g for logs in history.values() for g in logs]
    visible = [g for g in every if g["visible"]]
    print("players", len(history), "player-games", len(every), "visible", len(visible), "all void", sum(g["void_only"] for g in every), "contradictions", sum(bool(g["bad"]) for g in every))
    for stat in STATS:
        seen = [g for g in visible if g["boxes"][stat]]
        widths = [g["boxes"][stat][1] - g["boxes"][stat][0] + 1 for g in seen]
        closed = sorted(w for w in widths if w != INF)
        counts = sorted(g["thresholds"][stat] for g in seen)
        print(stat, "known", share(len(seen), len(visible)), "thresholds median", statistics.median(counts), "min", counts[0], "max", counts[-1], "| exact", share(sum(w == 1 for w in widths), len(widths)),
              "width<=2", share(sum(w <= 2 for w in widths), len(widths)), "median closed width", statistics.median(closed), "p90", closed[int(.9 * len(closed))], "open top", share(sum(w == INF for w in widths), len(widths)))
    saved = dict(live.execute("SELECT market_slug,settlement FROM market_settlements WHERE settlement IS NOT NULL"))
    pairs = [(saved[s], y) for s, y in study.execute("SELECT market_slug,yes FROM props") if s in saved and y is not None]
    print("event-page results vs settlement endpoint", share(sum(abs(a - b) < 1e-6 for a, b in pairs), len(pairs)), "0/1 disagreement", sum({a, b} == {0, 1} for a, b in pairs))

    # Actual games from saved past research text
    counts, faced = {}, {}
    for day, research in live.execute("SELECT r.created_at,i.research FROM run_inputs i JOIN runs r ON r.id=i.run_id ORDER BY r.id"):
        seen_at = datetime.fromisoformat(day)
        for game in (json.loads(research or "{}") or {}).values():
            opponents, player = game["game"], None
            for text in game["text"].splitlines():
                head = re.match(r"- (.+?) \((\d+) games\): PTS", text)
                if head:
                    player = norm_name(head[1])
                    counts[player, seen_at.astimezone(ET).date().isoformat()] = (int(head[2]), seen_at)
                elif player and "vs tonight's opponent:" in text:
                    for d, p, a, r, m in re.findall(r"(\d{4}-\d\d-\d\d) (\d+)p/(\d+)a/(\d+)r ([\d.]+)min", text):
                        faced[player, d] = (int(p), int(a), int(r), float(m), opponents)
    under = [(n, len(prior(history, player, seen))) for (player, _), (n, seen) in counts.items() if n < 15]
    print("ACTUAL GAMES (players with <15 season games): player-days", len(under), "games visible", share(sum(min(a, v) for a, v in under), sum(a for a, _ in under)),
          "complete history", share(sum(v >= a for a, v in under), len(under)), "more visible than actual", sum(v > a for a, v in under))
    first = {}
    for (player, day), (n, seen) in sorted(counts.items(), key=lambda x: x[0][1]):
        first.setdefault(player, (n, len(prior(history, player, seen))))
    print("  same, first date per player", len(first), share(sum(min(a, v) for a, v in first.values() if a < 15), sum(a for a, _ in first.values() if a < 15)))
    bands, correct, found = defaultdict(lambda: [0, 0]), Counter(), 0
    for (player, day), (p, a, r, minutes, _) in faced.items():
        base = datetime.fromisoformat(day).date()
        options = {base.isoformat(), (base - timedelta(days=1)).isoformat()}
        hit = [g for g in history.get(player, []) if g["day"] in options and g["visible"]]
        band = "<15" if minutes < 15 else "15-24" if minutes < 24 else "24-30" if minutes < 30 else "30+"
        bands[band][0] += bool(hit)
        bands[band][1] += 1
        if len(hit) == 1:
            found += 1
            for stat, value in zip(STATS, (p, r, a, p + r + a)):
                box = hit[0]["boxes"][stat]
                if box:
                    correct[stat, box[0] <= value <= box[1]] += 1
    print("DATED ACTUAL GAMES", len(faced), {k: share(*bands[k]) for k in ("<15", "15-24", "24-30", "30+") if k in bands})
    print("  true value inside bracket", {s: share(correct[s, True], correct[s, True] + correct[s, False]) for s in STATS})
    today = max(g["day"] for g in every)
    print("HISTORY NOW: players with a visible game in the 7 days to", today, end=" ")
    cutoff = (datetime.fromisoformat(today) - timedelta(days=7)).date().isoformat()
    recent = [logs for logs in history.values() if any(g["visible"] and g["day"] >= cutoff for g in logs)]
    visible_counts = [sum(g["visible"] for g in logs) for logs in recent]
    print(len(recent), "with 10+ visible", share(sum(n >= 10 for n in visible_counts), len(recent)), "15+", share(sum(n >= 15 for n in visible_counts), len(recent)))
    for stat in STATS:
        full = [all(g["boxes"][stat] for g in [x for x in logs if x["visible"]][:15]) and sum(x["visible"] for x in logs) >= 15 for logs in recent]
        print("  last-15 window complete for", stat, share(sum(full), len(full)))


GROUPS = {"hits": (("hits_l10", "hits_l15", "games_l15", "required_l15"), ("hits_l10", "hits_l15")),
          "median, cushion and role": (("median", "cushion", "non_guard_assist"), ("cushion", "role", "blowout_line")),
          "consistency (CV)": (("cv",), ()), "top-two stats": (("top_two",), ("top_two_stat",)),
          "team top scorers (star)": (("is_star", "blowout_triggered"), ("blowout_line",))}
MINUTES = (("median_minutes_l5", "minutes_l5"), ("minutes_median", "minutes_floor"))


def swap(report, saved, group):
    measurement_keys, check_keys = group
    checks, measured = dict(report["checks"]), dict(report["measurements"])
    for key in measurement_keys:
        if key in saved["measurements"]:
            measured[key] = saved["measurements"][key]
        else:
            measured.pop(key, None)
    for key in check_keys:
        if key in saved["checks"]:
            checks[key] = saved["checks"][key]
        else:
            checks.pop(key, None)
    return color_report(checks, measured)


def agreement(matrix):
    old = sum(n for (a, _), n in matrix.items() if a == "PURPLE")
    new = sum(n for (_, b), n in matrix.items() if b == "PURPLE")
    both = matrix["PURPLE", "PURPLE"]
    return f"saved purple {old}, rebuilt purple {new}, both {both} | kept {both / old if old else 0:.1%} | confirmed {both / new if new else 0:.1%}"


def compare(history, live):
    print("\n## TIERS")
    totals, firsts = defaultdict(Counter), defaultdict(dict)
    causes, exact_ok, windows = Counter(), defaultdict(Counter), Counter()
    tier_short, logs_cache, star_cache, quality = Counter(), {}, {}, defaultdict(list)

    def logs_for(name, seen, strict):
        key = name, seen, strict
        if key not in logs_cache:
            out = []
            for g in prior(history, name, seen)[:15]:
                row = {"MIN": None, "margin": g["margin"]}
                for stat in PARTS:
                    box = g["boxes"][stat]
                    row[stat] = None if box is None or (strict and box[0] != box[1]) else estimate(box)
                row["boxes"] = g["boxes"]
                row["team"] = g["team"]
                out.append(row)
            logs_cache[key] = out
        return logs_cache[key]

    def stars_for(seen):
        if seen not in star_cache:
            scoring = defaultdict(list)
            for name in history:
                logs = prior(history, name, seen)
                points = [estimate(g["boxes"]["PTS"]) for g in logs if g["boxes"]["PTS"]]
                if points and logs[0]["team"]:
                    scoring[logs[0]["team"]].append((statistics.fmean(points), name))
            star_cache[seen] = {(norm_name(t), n) for t, ranked in scoring.items() for _, n in sorted(ranked, reverse=True)[:2]}
        return star_cache[seen]

    for seen, slug, side, tip, name, team, stat, line, inclusive, price, tier, details in live.execute(
            "SELECT e.observed_at,e.market_slug,e.side,e.tip_time,e.player,e.team,e.stat,e.line,e.line_inclusive,e.price,e.tier,f.details FROM evaluated_legs e "
            "JOIN strategy_leg_filters f ON f.run_id=e.run_id AND f.market_slug=e.market_slug AND f.side=e.side AND f.strategy='A' WHERE e.tip_time<'2026-12-03T10:00' ORDER BY e.observed_at,e.id"):
        saved, player_name = json.loads(details), norm_name(name or "")
        checks, measured = saved["checks"], saved["measurements"]
        seen_at = datetime.fromisoformat(seen)
        slot = seen_at.replace(second=0, microsecond=0)
        logs = logs_for(player_name, slot, False)
        windows["rows"] += 1
        windows["under 10"] += len(logs) < 10
        windows["under 15"] += len(logs) < 15
        tier_short[tier, len(logs) < 10] += 1
        candidate = Candidate(slug=slug, title="", outcome=saved["candidate"].get("outcome") or "", yes_ask=price, side=side, kind="prop", stat=stat, player=name, line=line,
                              combo_enabled=checks.get("combo_eligible"), line_inclusive=bool(inclusive), affirmative_over=bool(checks.get("over_side")))
        status = measured.get("injury_status")
        status = None if status == "not listed" else status

        def build(strict=False, minutes=True, position=True, injury=True, returning=True):
            rows = logs_for(player_name, slot, strict)
            own_team = team_name(team) or (rows[0]["team"] if rows else None)
            used = []
            for r in rows:
                pra = estimate(r["boxes"]["PRA"]) if r["boxes"]["PRA"] and (not strict or r["boxes"]["PRA"][0] == r["boxes"]["PRA"][1]) else None
                used.append({**r, "PRA_box": pra})
            if stat == "PRA":       # the rule code adds PTS+REB+AST; give it the PRA bracket estimate through PTS
                hits_logs = [{**r, "PTS": r["PRA_box"], "REB": 0 if r["PRA_box"] is not None else None, "AST": 0 if r["PRA_box"] is not None else None} for r in used]
            else:
                hits_logs = used
            person = Player(name, 0, own_team, (saved["candidate"].get("position") or "") if position else "", hits_logs) if own_team else None
            kwargs = dict(injury_status=status if injury else None, returning=(measured.get("returning_teammates") or []) if returning else [], tip=datetime.fromisoformat(tip), now=seen_at,
                          spread_favorite=measured.get("spread_favorite"), spread_margin=measured.get("spread_margin"))
            report = rate(candidate, person, stars_for(slot), **kwargs)
            if stat == "PRA" and person:      # top-two stats must come from the three separate stats
                from parlaybot.strategy_phase1 import top_two_stats
                report["measurements"]["top_two"] = top_two_stats(used)
            if not injury:
                report["checks"]["injury"] = False
            report.update(color_report(report["checks"], report["measurements"]))
            return swap_minutes(report) if minutes else report

        def swap_minutes(report):
            report.update(swap(report, saved, MINUTES))
            return report

        b = build()
        results = {"(a) Polymarket only": build(minutes=False, position=False, injury=False, returning=False)["color"], "(b) borrowed": b["color"], "(b-strict)": build(strict=True)["color"],
                   "(b) without minutes": build(minutes=False)["color"], "(b) without position": build(position=False)["color"],
                   "(b) without injury status": build(injury=False)["color"], "(b) without returning teammate": build(returning=False)["color"]}
        for label, group in GROUPS.items():
            results["(b) + saved " + label] = swap(b, saved, group)["color"]
        everything = b
        for group in GROUPS.values():
            everything = swap(everything, saved, group)
        results["(b) + all saved (method check)"] = everything["color"]
        for label, color in results.items():
            totals[label][tier, color] += 1
            firsts[label].setdefault((slug, side), (tier, color))
        if (tier == "PURPLE") != (b["color"] == "PURPLE"):
            direction = "lost" if tier == "PURPLE" else "extra"
            if len(logs) < 10:
                causes[direction, "under 10 visible games"] += 1
            else:
                fixes = [label for label, group in GROUPS.items() if (swap(b, saved, group)["color"] == "PURPLE") == (tier == "PURPLE")]
                causes[direction, " or ".join(fixes) if fixes else "two or more inputs together"] += 1
        # (c) hits only where every game in the window is known at this line
        if stat in STATS and measured.get("hits_l10") is not None and line is not None:
            for label, size in (("hits_l10", 10), ("hits_l15", 15)):
                size = min(size, measured.get("games_l15") or size)
                window = [r["boxes"][stat] for r in logs[:size]]
                exact_ok[label]["props"] += 1
                if len(window) < size:
                    exact_ok[label]["too few games"] += 1
                    continue
                known = [None if x is None else True if x[0] >= line else False if x[1] < line else None for x in window]
                if None in known:
                    exact_ok[label]["a game unknown at the line"] += 1
                    continue
                gap = abs(sum(known) - measured[label])
                exact_ok[label]["compared"] += 1
                exact_ok[label]["equal"] += gap == 0
                exact_ok[label]["within 1"] += gap <= 1
                if tier == "PURPLE":
                    exact_ok[label]["purple compared"] += 1
                    exact_ok[label]["purple equal"] += gap == 0
            if b["measurements"].get("median") is not None and measured.get("median") is not None:
                quality["median gap"].append(abs(b["measurements"]["median"] - measured["median"]))
    print("rows", dict(windows), "| by tier, under 10 visible:", {t: share(tier_short[t, True], tier_short[t, True] + tier_short[t, False]) for t in ("PURPLE", "GREEN", "YELLOW", "RED")})
    for label in totals:
        print(f"{label}\n   all ratings: {agreement(totals[label])}\n   first sight: {agreement(Counter(firsts[label].values()))}")
    print("(c) hits only", {k: dict(v) for k, v in exact_ok.items()})
    gaps = sorted(quality["median gap"])
    print("median estimate vs saved: same", share(sum(g < 1e-9 for g in gaps), len(gaps)), "within 1", share(sum(g <= 1 for g in gaps), len(gaps)))
    print("CAUSES in (b)", causes.most_common(20))


if __name__ == "__main__":
    study, games, history, names, inclusive = load_history()
    live = sqlite3.connect(f"file:{BASE / 'data' / 'parlaybot.db'}?mode=ro", uri=True)
    if "tiers" not in sys.argv:
        coverage(study, games, history, names, inclusive, live)
    if "coverage" not in sys.argv:
        compare(history, live)
