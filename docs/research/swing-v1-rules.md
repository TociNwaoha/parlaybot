# Swing v1: rules and test plan

Written December 30, 2026, before any in-game price was looked at. Not to be changed afterwards.
Toci's idea: when a favorite falls behind early, buy its moneyline cheap and sell on the comeback,
without holding to the final result. Paper only: no bets, no AI calls, Polymarket US public data only.

## Main rules (fixed in advance)
1. **Favorite.** Last price before the listed tip-off (at most 10 minutes old) is 65 to 85 cents. This is the "real line".
2. **Buy window.** 10 to 75 minutes after the listed tip-off, roughly the first half. Past prices come without a
   score or game clock, so clock time stands in for quarters and the price drop stands in for the score.
3. **Buy signal.** The favorite's ask is 10 to 20 cents below its pre-game ask, and at least 45 cents.
   A bigger drop is skipped: that is more than a small early deficit. One trade per game.
4. **Fill.** Buy at the ask one minute after the signal, not at the signal price. No fill if that ask has left the range in rule 3.
5. **Take profit.** Sell when the bid reaches the price that leaves 10% of the money spent, after both fees.
6. **Stop.** If the bid is 12 cents or more below the buy price, sell at the bid one minute later.
7. **Time stop.** Otherwise sell at the bid 130 minutes after the listed tip-off, roughly the end of the third quarter.
   If the market has already closed, use the settlement.

## Costs
Every buy is at the ask and every sale at the bid. Fee on each side = rate x price x (1 - price).
Main result: rate 0.11. Shown beside it: 0.0695.

## Test
- Early games: tip-offs through November 30, 2026. Later games: December 1 to 29, 2026.
- The main rules are scored on both. Nothing is tuned for them.
- A search over 36 versions (drop 6-12, 10-20 or 15-30 cents; target 5, 10 or 20%; stop 12 cents or none; time stop
  at 75 or 130 minutes) runs on the early games only. The best version there, with at least 40 trades, is scored
  once on the later games.
- Comparison: the same buys held to the final result.
- 95% range: resample whole games 10,000 times, seed 20261230.
- **Pass:** profit per contract after the 0.11 fee is above zero in both periods, and the 95% range over all games is
  entirely above zero. Passing earns a paper test, not real money.
