# Hit count v1

**December 30, 2026. It failed its test, so the paper test was not started.**

## Idea

Buy "at least N" props that the player cleared in at least 9 of his last 10 games and 13 of his last
15, at an ask of 55 to 93 cents. The full rules are in [the locked rules file](hit-count-v1-rules.md).

## How it was tested

- **Rules first.** The rules were written before any result was calculated. A hash of the rules and
  the code is printed in the results, and a test in this repository checks that both files still match it.
- **Held-out period.** The main result uses December 3 to 29. November 20 to December 2 had already been
  studied, so it is reported separately.
- **No later information.** A prop is judged only on earlier dates and on games finished at least six hours
  before the check. Its price is the last one at or before the check.
- **Resampling by game.** Props from one game rise and fall together, so the 95% range redraws whole
  games, 10,000 times.
- **Stop rule.** If the held-out edge was zero or below after the 0.11 fee, nothing more would be built.

## Result

| | Held out, Dec 3 to 29 | Already seen, Nov 20 to Dec 2 |
|---|---|---|
| Props | 2,623 | 1,134 |
| Games | 168 | 94 |
| Hit rate | 86.4% | 89.6% |
| Average ask | 85.4 cents | 85.7 cents |
| Edge after the 0.11 fee | **-0.4 cents** | +2.6 cents |
| 95% range | -2.1 to +1.3 | +0.2 to +4.9 |
| Edge after the 0.0695 fee | +0.1 cents | +3.1 cents |

The held-out edge was below zero, so the stop rule applied.

## What it means

- The market already prices these players' form. They cleared the line 86.4% of the time and cost 85.4 cents.
- The range includes zero. The test found no edge; it does not prove that the strategy loses.
- The earlier period looked profitable. Judging by it alone would have given the wrong answer.
- Some smaller groups were positive, such as rebounds at +0.8 cents, but their ranges also include zero.
  Choosing one now would mean picking a winner after seeing the results.

## Limits

- The price history has no order sizes, so it cannot show how much could have been bought.
- Fees are estimates at two rates. The pass or fail decision used the higher one.
- The rules cannot see injuries. Recent team games are only a rough stand-in for playing time.

Code: `parlaybot/hit_count_rules.py` and `scripts/hit_count_history.py`. The code reads the rules from
`data/hit-count-test/`, which is not in this repository; the copy here is identical.
