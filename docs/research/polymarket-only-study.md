# Can Polymarket replace a stats feed?

**December 30, 2026. Answer: not for the purple rules.** Settled lines give good hit counts, but
Polymarket has no minutes, positions or injury reports, and the purple rules need all three.

## Idea

Each prop asks whether a player reached at least N. If "at least 20 points" settled Yes and "at
least 25" settled No, he scored 20 to 24. Enough settled lines can stand in for a box score.

The method and its pass mark were written down before any tiers were compared: at least 95% of saved purple
ratings had to stay purple, and at least 95% of rebuilt purple ratings had to match a saved one.

## Data

491 games from October 20 to December 29, 2026, with 122,462 prop markets on 352 players. The
rebuilt tiers were compared with 51,137 ratings saved between November 20 and December 2.

## Results

**Hit counts matched about 97% of the time where they could be compared.**

| Window | Props | Could be compared | Same count |
|---|---|---|---|
| Last 10 games | 39,359 | 30,772 | 29,702 (96.5%) |
| Last 15 games | 39,359 | 26,459 | 25,689 (97.1%) |

The rest had too few games, or a game whose result at that line was unknown.

**The purple tier could not be rebuilt.**

| Version | Saved purple kept | Rebuilt purple confirmed |
|---|---|---|
| Polymarket data only | 0 of 210 | none rebuilt |
| Minutes, position and injuries borrowed from saved data | 158 of 210 (75.2%) | 158 of 171 (92.4%) |

Even with the missing inputs borrowed, both figures fell short of 95%. The main causes were a player's top two stats and
his consistency, which need exact totals. The lines usually give only a range, about five points wide for scoring.

**Coverage depends on playing time.** In a check of 571 games with known box scores, Polymarket
had a settled prop for 97.3% of games over 30 minutes, but only 28.9% of games under 15 minutes.
A missed game and an unlisted player look the same.

## What it led to

The purple recorder stays off. Because hit counts were usable, they became the basis of a separate
strategy, [Hit count v1](hit-count-v1.md).

Code: `scripts/polymarket_collect.py` and `scripts/polymarket_only_study.py`.
