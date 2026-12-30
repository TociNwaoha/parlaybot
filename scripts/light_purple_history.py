"""Light purple v1 on past props with real past asks, WITHOUT the two injury rules. Uses prices already saved for Hit count v1."""
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "scripts"))
from hit_count_history import HOLDOUT, SEEN, checks_for
from parlaybot.hit_count_rules import BANDS, LOWER_FEE, STANDARD_FEE, STATS, price_ok
from parlaybot.light_purple_rules import CHECK_TIME, ET, VERSION, History, Roster, rules_hash, score
from parlaybot.purple_rules import team_name

FOLDER = BASE / "data" / "light-purple"


def sleeper_players(raw):
    teams = {key: f"{p['first_name']} {p['last_name']}" for key, p in raw.items() if p.get("position") == "DEF"}
    return [(p.get("full_name") or f"{p.get('first_name')} {p.get('last_name')}", teams.get(p.get("team")), p.get("position"), p.get("injury_status"))
            for p in raw.values() if p.get("position") != "DEF"]


def table_line(label, entries):
    main = score([(e["game"], e["ask"], e["yes"], STANDARD_FEE) for e in entries])
    low = score([(e["game"], e["ask"], e["yes"], LOWER_FEE) for e in entries])
    if not main["settled"]:
        return f"| {label} | 0 | | | | | | | {main['void_or_fractional']} |"
    span = lambda r: f"{r['edge'] * 100:+.1f} ({r['low'] * 100:+.1f} to {r['high'] * 100:+.1f})" if "low" in r else f"{r['edge'] * 100:+.1f}"
    return f"| {label} | {main['settled']} | {main['games']} | {main['hit_rate'] * 100:.1f}% | {main['price'] * 100:.1f} | {main['fee'] * 100:.1f} | {span(main)} | {span(low)} | {main['void_or_fractional']} |"


def main():
    study = sqlite3.connect(f"file:{BASE / 'data/polymarket-study/study.db'}?mode=ro", uri=True)
    games = study.execute("SELECT slug,start_time,finished,away,home FROM games WHERE preseason=0").fetchall()
    props = study.execute("SELECT p.game_slug,p.player,p.team,p.stat,p.line,p.yes,p.market_slug FROM props p JOIN games g ON g.slug=p.game_slug WHERE g.preseason=0").fetchall()
    history = History(games, [p[:6] for p in props])
    saved = sqlite3.connect(f"file:{BASE / 'data/hit-count-test/history.db'}?mode=ro", uri=True)
    prices = {s: json.loads(c) for s, c in saved.execute("SELECT * FROM prices")}
    spreads = {s: json.loads(c) for s, c in saved.execute("SELECT * FROM spreads")}
    roster = Roster(sleeper_players(json.loads((FOLDER / "sleeper-2026-12-30-first-check.json").read_text())))
    # Rosters move, so for past games the player is looked up by name first and by the team he then played for second.
    entries, reasons = defaultdict(list), defaultdict(Counter)
    for game, player, team, stat, line, yes, slug in props:
        tip = history.games[game][0]
        day = tip.astimezone(ET).date()
        period = "seen" if SEEN[0] <= day <= SEEN[1] else "december" if HOLDOUT[0] <= day <= HOLDOUT[1] else None
        if period is None:
            continue
        checks = checks_for(tip)
        index = next((i for i, c in enumerate(checks) if c.time() == CHECK_TIME), None)
        if index is None:
            reasons[period]["tipped before 17:45"] += 1
            continue
        first, _ = history.judge(player, team, stat, line, checks[index])
        if first != "ok":
            reasons[period][first] += 1
            continue
        ask = prices[slug][index]
        if not ask or not price_ok(ask[0]):
            reasons[period]["no price at 17:45" if not ask or ask[0] is None else "price outside 55-93 cents"] += 1
            continue
        person = roster.find(player, team)
        if person is None:
            reasons[period]["not in Sleeper's list"] += 1
            continue
        favorite, margin = spreads[game][index] if stat in ("PTS", "PRA") else (None, None)
        reason, details = history.judge_light(player, team, stat, line, checks[index], person["group"], favorite, margin)
        reasons[period][reason] += 1
        if reason == "ok":
            assert ask[2] < tip.timestamp()
            entries[period].append({"slug": slug, "game": game, "stat": stat, "ask": ask[0], "yes": yes})
    out = [f"# {VERSION}: past test, without injury rules", "", f"Rules hash {rules_hash()}", "",
           "Dec 3-29 was already used once for Hit count v1, so this is a screen, not clean proof.", ""]
    for period, title in (("december", "Dec 3-29"), ("seen", "Nov 20-Dec 2 (already seen)")):
        found = entries[period]
        out += [f"## {title}", "", "| Group | n | Games | Hit rate | Ask c | Fee c | Edge c, 0.11 fee (95%) | Edge c, 0.0695 fee (95%) | Void/fractional |", "|---|---|---|---|---|---|---|---|---|", table_line("All", found)]
        out += [table_line(stat, [e for e in found if e["stat"] == stat]) for stat in STATS]
        out += [table_line(name + "c", [e for e in found if low - 1e-6 <= e["ask"] < high - 1e-6]) for low, high, name in BANDS]
        out += ["", "Outcome of every prop: " + str(dict(reasons[period].most_common())), ""]
    # Saved purples: the same rules at the moment, price and spread saved with each one.
    live = sqlite3.connect(f"file:{BASE / 'data/parlaybot.db'}?mode=ro", uri=True)
    why, rows, markets, kept = Counter(), 0, set(), set()
    polymarket_name = {team_name(t): t for t in {p[2] for p in props} if t}
    for seen, slug, player, team, stat, line, price, details in live.execute(
            "SELECT e.observed_at,e.market_slug,e.player,e.team,e.stat,e.line,e.price,f.details FROM evaluated_legs e JOIN strategy_leg_filters f ON f.run_id=e.run_id "
            "AND f.market_slug=e.market_slug AND f.side=e.side AND f.strategy='A' WHERE e.tier='PURPLE' AND e.tip_time<'2026-12-03T10:00'"):
        measured = json.loads(details)["measurements"]
        name = lambda t: polymarket_name.get(team_name(t)) if t else None
        person = roster.find(player, name(team))
        reason = "not in Sleeper's list" if person is None else history.judge_light(player, name(team), stat, line, datetime.fromisoformat(seen), person["group"],
                                                                                 name(measured.get("spread_favorite")), measured.get("spread_margin"))[0]
        rows += 1
        why[reason] += 1
        markets.add(slug)
        if reason == "ok":
            kept.add(slug)
    entered = {e["slug"] for e in entries["seen"]}
    out += ["## Saved purples reproduced", "", f"Ratings: {why['ok']} of {rows}. Distinct markets: {len(kept)} of {len(markets)}. Entered by the 17:45 past test: {len(markets & entered)} of {len(markets)}; "
            f"that test entered {len(entered)} markets in the same period.", "Reasons: " + str(dict(why.most_common())), ""]
    text = "\n".join(out)
    (FOLDER / "past-test-results.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
