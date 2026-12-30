# Swing v1: past-game results

**December 30, 2026. Answer: it lost, so no paper test was started.** Rules and pass mark: [swing-v1-rules.md](swing-v1-rules.md),
written before any in-game price was looked at.

Idea: buy a favorite that falls behind early, then sell on the comeback at a 10% gain.

491 games, October 20 to December 29, 2026, with Polymarket US's own minute-by-minute moneyline asks. Profit is in cents per
$1 contract. The main result uses a 0.11 fee rate on both the buy and the sale.

## Main rules

| Games | Trades | Made money | Avg buy | Target / stop / time / settled | Avg win | Avg loss | Profit per contract, 0.11 fee (95%) | 0.0695 fee | No fee | Held to the end, 0.11 fee |
|---|---|---|---|---|---|---|---|---|---|---|
| Early | 84 | 48% | 60.1 | 40 / 44 / 0 / 0 | +7.3 | -20.1 | -7.1 (-10.1 to -4.1) | -5.7 (-8.4 to -3.0) | -1.6 (-3.9 to +0.7) | -1.9 (-12.4 to +8.0) |
| Later | 48 | 52% | 61.8 | 25 / 23 / 0 / 0 | +7.2 | -18.9 | -5.3 (-9.1 to -1.5) | -3.1 (-6.5 to +0.5) | -0.9 (-3.8 to +1.9) | -12.3 (-26.3 to +1.6) |
| All | 132 | 49% | 60.7 | 65 / 67 / 0 / 0 | +7.2 | -19.7 | -6.4 (-8.8 to -4.1) | -4.8 (-6.9 to -2.6) | -1.3 (-3.2 to +0.4) | -5.7 (-14.1 to +2.5) |

## Best of the 36 searched versions: no stop

| Games | Trades | Made money | Avg buy | Target / stop / time / settled | Avg win | Avg loss | Profit per contract, 0.11 fee (95%) | 0.0695 fee | No fee | Held to the end, 0.11 fee |
|---|---|---|---|---|---|---|---|---|---|---|
| Early | 84 | 76% | 60.1 | 64 / 0 / 20 / 0 | +7.0 | -38.9 | -3.9 (-8.9 to +0.7) | -2.5 (-7.1 to +1.7) | -0.9 (-5.1 to +2.8) | -1.9 (-12.4 to +8.0) |
| Later | 48 | 71% | 61.8 | 34 / 0 / 14 / 0 | +7.2 | -45.4 | -8.1 (-15.6 to -1.1) | -5.0 (-12.1 to +1.2) | -1.5 (-7.6 to +3.6) | -12.3 (-26.3 to +1.6) |
| All | 132 | 74% | 60.7 | 98 / 0 / 34 / 0 | +7.1 | -41.6 | -5.4 (-9.4 to -1.6) | -3.4 (-7.1 to +0.1) | -1.1 (-4.4 to +1.9) | -5.7 (-14.1 to +2.5) |

All 36 searched versions lost on the early games.

## Why
- **Prices were about fair after the drop.** The middle price moved -1.2 cents over the next 30 minutes (95% range -4.2 to +1.7)
  and +0.4 over 60 minutes (-3.5 to +4.2). There was no reliable bounce to sell into.
- **The comeback often came, but the misses cost more.** Without a stop, 98 of 132 trades (74%) reached the target. Winners made
  about 7 cents and losers lost about 42, so break-even needed about 85%.
- **Two fees.** From 60 cents, a 10% gain after both fees needs a sale at 72.

## Resting orders (tried after seeing the results)
Waiting orders were assumed to be fee-free. All 8 versions still lost, by 5.7 to 11.2 cents, because a low bid fills mostly
when the favorite keeps falling. This is exploratory.

## Limits
- Past prices have no score or game clock. The price drop stands in for the score, and time since the listed tip-off stands in for the quarter.
- The history has no order sizes, so it cannot say how much could have been traded.
- One price per minute: moves inside a minute are not seen.

Code: `parlaybot/swing_rules.py`, `scripts/swing_history.py`, `scripts/swing_resting.py`.
