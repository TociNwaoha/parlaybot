# Light purple v1: rules and test plan

Written December 30, 2026, before any result for this strategy was computed. Not to be changed afterwards.
Its record is separate from purple and from Hit count v1. Paper only: no bets, no AI calls.
Data: Polymarket US public data, plus Sleeper's free player list (read-only, non-commercial use, fetched at most once a day).

## Which props qualify
1. "At least N" side only. Stats: PTS, REB, AST, PRA. Ask from 0.55 to 0.93.
2. One check a day at 17:45 Eastern, for games on that Eastern date that have not tipped off. One entry per market. There is no 12:15 check,
   because the injury report is saved at 17:15. The past test uses the same single check.
3. Hits: exactly Hit count v1 (locked file hit_count_rules.py): certain hits in at least 9 of the last 10 and 13 of the last 15 usable games.
4. Estimated value of a stat in a game:
   - The middle of its lowest and highest possible value.
   - If there is no highest possible value, the lowest possible value.
   - No estimate if no line on that stat settled 0 or 1 in that game (PRA: its own line, or all three parts).
5. Line at least 15% below the median: line <= 0.85 x median of the estimates in the last 10 usable games. At least 9 of the 10 need an estimate.
6. Consistency: sample standard deviation / mean of the estimates in the last 15 usable games <= 0.30. At least 13 of the 15 need an estimate.
7. Top two (PRA exempt): the stat is one of the player's two highest by last-10 median estimate divided by PTS 15, REB 6, AST 4.
   A stat with an estimate in fewer than 5 of the 10 games is not ranked.
8. Role, by Sleeper's main position (C = center, PF/SF = forward, PG/SG = guard):
   REB: center, or forward with a median of 7 or more. AST: guard with a median of 4 or more. PTS: median of 15 or more. PRA: no role rule.
9. He had settled props for his current team in all of that team's last 5 finished games. This stands in for minutes.
10. PTS and PRA: if his team is favored by 9 or more (same spread method as Hit count v1), the line must be <= 0.75 x median. Unknown spread: skip.
11. The player must be found in Sleeper's list: same name, or else the only player on that team with the same last name and first three letters.

## Injury rules
12. Enter only if he has no injury status at all in the report saved that Eastern day. No report that day: no entries.
13. Returning teammate (PTS, REB, AST): skip if a teammate in the same position group (guard, forward, center), whose own top two includes this stat,
    was out (Out, IR or Sus) in any of the last 3 saved reports before today and is not out today.
    Those 3 reports must exist and be no more than 5 days old. Otherwise: no entries.
14. Props that pass everything except rule 12 or 13 are saved separately as "blocked by injury rules". They never count towards the pass mark.
    On days with no report, or before 3 earlier reports exist, nothing is saved.

## Scoring
- Edge = hit rate - ask - rate x ask x (1 - ask). 95% range: resample whole games 10,000 times, seed 20261230.
- Settlements other than exactly 0 or 1 are counted separately and left out of the edge.

## Past test
- Real past asks from Polymarket's price history, as in Hit count v1. Main fee 0.11, with 0.0695 beside it.
- Rules 12 and 13 cannot be applied, because past reports do not exist in this source. Positions are today's. Label: "without injury rules".
- Dec 3-29 was already used once for Hit count v1, so it is a screen, not clean proof. Nov 20-Dec 2 is shown separately as already seen.
- If the whole Dec 3-29 95% range is below zero at the 0.11 fee: stop. Otherwise build and start the paper test.

## Paper test
- Fee in force: 0.0695 through December 31, 2026 (Polymarket's published API rate), then the fee listed on the market, or 0.11 if none is listed.
- Pass mark: the first 200 settled entries by tip-off time, with the 95% range entirely above zero after that fee. Decided once.
- Interim numbers are labelled "not a decision". Entries with at least $10 available at the ask are also shown.
