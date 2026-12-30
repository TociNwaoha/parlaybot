"""Added after seeing the Swing v1 results: the same idea with resting orders, assumed fee-free. Exploratory, not a pass or fail."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from parlaybot.swing_rules import STANDARD_FEE, Rules, fee, find_buy, summary
from scripts.swing_history import SPLIT, load


def resting(q, tip, final, below, gain, stop, wait=15, rules=Rules()):
    """Bid `below` under the signal ask; filled only when the ask trades a cent through it. Sale rests at buy x (1 + gain)."""
    found = find_buy(q, tip, rules)
    if not found:
        return None
    index, ask = found
    limit = round(ask - below, 2)
    fill = next((i for i in range(index + 1, len(q)) if q[i].at <= q[index].at + wait * 60 and q[i].ask is not None and q[i].ask <= limit - .01 + 1e-9), None)
    if fill is None:
        return None
    goal = limit * (1 + gain)
    for x in q[fill + 1:]:
        if x.bid is None:
            continue
        if x.bid >= goal + .01 - 1e-9:
            return goal - limit
        if (stop and x.bid <= limit - stop + 1e-9) or x.at >= tip + rules.time_stop * 60:
            return x.bid - fee(x.bid, STANDARD_FEE) - limit
    return final - limit


if __name__ == "__main__":
    rows = load()
    print("| Bid below ask | Target | Stop | Period | Trades | Won | Profit c (95%) |\n|---|---|---|---|---|---|---|")
    for below in (.01, .03):
        for gain in (.10, .20):
            for stop in (.12, None):
                for name, late in (("Early", False), ("Later", True)):
                    done = [p for r in rows if (r[1] >= SPLIT.isoformat()) == late and (p := resting(r[4], r[2], r[3], below, gain, stop)) is not None]
                    s = summary(done, 2000)
                    print(f"| {below} | {gain} | {stop} | {name} | {s['n']} | {s['wins']:.0%} | {s['mean'] * 100:+.1f} ({s['low'] * 100:+.1f} to {s['high'] * 100:+.1f}) |")
