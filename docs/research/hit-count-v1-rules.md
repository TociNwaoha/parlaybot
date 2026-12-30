# Hit count v1: rules and test plan

Written December 30, 2026, before any result for this strategy was computed. Not to be changed afterwards.
Its record is separate from purple. Paper only: no bets, no AI calls, Polymarket US public data only.

## Which props qualify
1. "At least N" side only. Stats: PTS, REB, AST, PRA.
2. Ask from 0.55 to 0.93, both ends included, at the moment of the check.
3. Hits: the player cleared this line in at least 9 of his last 10 and 13 of his last 15 usable games.
   - Usable game: this season, not preseason, on an earlier Eastern date, finished at least 6 hours before the check, and at least one of
     the player's PTS/REB/AST/PRA markets settled at exactly 0 or 1.
   - A hit or miss is certain only if a listed line that settled 0 or 1 implies it. PRA = PTS + REB + AST may be used, because it is arithmetic.
   - The window is always the latest 15 usable games. A game whose hit or miss is uncertain stays in the window and is never replaced by an older one.
   - The certain hits alone must reach 9 of 10 and 13 of 15. If they do not, but the uncertain games could have made the difference, the prop
     is skipped and counted as "uncertain counts". Fewer than 15 usable games: skipped and counted as "too few games".
4. The player had settled props (0 or 1) for his current team in at least 4 of that team's last 5 finished games.
   This is a rough stand-in for playing time. It does not detect injuries.
5. PTS and PRA only: skip if his team is favored by 9 or more, using the full-game spread line with the most balanced prices (both between
   0.30 and 0.70) at the check. If no such line exists, the spread is unknown and PTS and PRA are skipped and counted.
6. Checks at 12:15 and 17:45 Eastern on the game's own Eastern date, before tip-off. One entry per market, at the first check that qualifies.

## Scoring
- Edge = hit rate - ask - fee, where fee = rate x ask x (1 - ask). Main result: rate 0.11. Shown beside it: 0.0695.
- 95% range: resample whole games 10,000 times, seed 20261230. 
- Settlements other than exactly 0 or 1 are counted separately and left out of the edge.
- Price bands: 55-64, 65-74, 75-84, 85-93 cents.

## Historical test
- Price source: Polymarket US price history ("Yes display price, normally derived from the best ask"). Checked before this file was written
  against 120 asks saved by this project on Nov 20-Dec 2, prices only: 111 identical, 117 within 1 cent, average difference +0.1 cent.
  It is an ask, so the added half-spread is fixed at 0.
- Price used: the last point at or before the check, no more than 10 minutes old. Otherwise there is no price at that check.
- Main holdout: games on Eastern dates Dec 3 to Dec 29, 2026. Nov 20 to Dec 2 is reported separately as already-seen data.
- Size at the ask is not in the history, so the historical test cannot say how much could have been bought.
- If the holdout edge at the 0.11 rate is zero or below: stop, report, build nothing more.

## Paper test
- Pass mark: the first 200 settled entries by tip-off time, with the 95% range entirely above zero after the 0.11 fee. Decided once.
- Interim numbers are labelled "not a decision". Entries with at least $10 available at the ask are also shown.
