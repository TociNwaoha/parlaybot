# Swing v2: rules and test plan

Written December 30, 2026, before any live score was recorded. Not to be changed once recording starts.
[Swing v1](swing-v1.md) used the price drop alone and lost. This version uses the real score. Paper only: no bets, no AI calls,
Polymarket US public data only, NBA games only.

## Rules
1. **Favorite.** Last ask in the 15 minutes before the listed tip-off is 65 to 90 cents. This is the "real line".
2. **Signal.** From halfway through the first quarter to the end of the second, the favorite trails by 6 to 14 points, and its ask is
   at least 5 cents below the real line and at least 45 cents.
3. **Buy** at the ask on the next recorded minute, if the signal still holds. One trade per game.
4. **Take profit** when the bid reaches the price that leaves 10% of the money spent, after both fees.
5. **Give up** at the bid one minute after the favorite trails by 20 or more, or once the fourth quarter starts.
   If no bid is available before the end, use the result.

## Scoring
- Fee on each side = 0.11 x price x (1 - price). 0.0695 is shown beside it.
- 95% range: resample whole games 10,000 times, seed 20261230.
- **Screen after 42 days:** if the average profit is zero or below, stop. This is expected to be about 40 to 70 trades, too few to prove an edge.
- **Decision once, at the first 100 trades:** pass only if the 95% range is entirely above zero. Passing leads to a talk about real money, not to a bet.
- Results by deficit, quarter and favorite size are shown for ideas only. They cannot pass on their own.

## Limits
- One reading a minute. The score can lag the price, because traders may see a basket first.
- The recorder pauses 12:10-12:30 and 17:40-18:00 Eastern to stay clear of other jobs, so a few early games have gaps.

## Note added December 30, 2026, 8:20 PM Eastern
During the first live games the feed was seen to write breaks as "End Q1" with no clock. The code now counts the break after the
first quarter as inside the buy window, as rule 2 says, and halftime as outside it. No trade had been scored. The rules are unchanged.

## Note added December 31, 2026
The recorder no longer pauses at 12:10-12:30 and 17:40-18:00 Eastern, so the gaps listed under Limits end with this change.
One request a minute does not get in the way of other jobs. No trade had been scored, and the trading rules are unchanged.
