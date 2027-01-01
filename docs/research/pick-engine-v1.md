# Pick engine v1

**December 31, 2026. Strategies A, B and C run on paper with it. No profit has been shown: on December's games it was
about break-even before the parlay fee.**

## Question

Strategies A, B and C had stopped making picks because the model choosing them repeated the market's price
([decision 9](../decisions/0009-rules-pick-the-parlays.md)). Can the owner's rules pick on their own, with free data, and
do they find legs that hit more often than they cost?

## What it does

The rules are in the [spec](../STRATEGY-SPEC.md). For each line that passes them:

- **Own number.** Polymarket settles "at least N" questions, so a past game is known as a range, such as 15 to 19 points.
  `chances.py` weighs every plausible average by how well it explains those ranges, newer games counting more, and reads
  off how often the player should reach the line. For teams, `team_ratings.py` rates this season's margins.
- **Chance.** 75% the market's price and 25% the own number, on the odds scale.
- **Cost.** What 20 contracts cost in the order book, multiplied over the legs, raised for legs of one game that go
  together, plus Polymarket's parlay fee (`0.11` rate).

## Data

425 finished games from October 29 to December 30, 2026, with 36,208 priced lines on points, rebounds, assists and their sum
for players with at least eight earlier games. Prices are the ones shown at 11:30 AM ET for games before 6 PM and at 5:50 PM
ET for the rest. A leg can pass the rules once its player has ten earlier games, so the first ones are from early
November. All of it comes from Polymarket's public pages.

- **Setting up:** the 231 games through November 30.
- **Check:** the 194 games from December 1. The code was locked first (hashes were saved) and this part was run once.

Ranges below come from redrawing whole games or whole days, because legs of one game rise and fall together.

## Setting up, games through November 30

| Question | Answer |
|---|---|
| Is the price a fair chance? | Yes. 9,962 lines priced 55 to 93 cents cost 75.7 cents and hit 75.9% |
| Does the own number add anything? | A little: weight 0.26 (standard error 0.06). Set to 0.25 |
| Does a returning teammate matter? (rule 5d) | Lines on the same stat did 2.2 points worse than their price, other lines 0.9 better |
| Legs that pass every rule | 1,420 cost 83.2 cents and hit 88.0% |

That last line looked very good, which is the reason for the check.

## Check, games from December 1

| Legs that pass every rule | Result |
|---|---|
| Legs | 1,901 in 190 games |
| Price shown | 83.7 cents |
| Hit | 85.0% |
| Hit rate minus price shown | +1.3 points (95% range -0.8 to +3.3) |
| Minus what a real $10 costs on top | **0.0 points (-2.3 to +2.0)** |
| After the fee of a single bet too | -1.4 points (-3.5 to +0.8) |

Daily picks, made the way the timers make them, per $1 spent and fee included:

| Strategy | Picks | Won | Partly paid | Average cost | Result | 95% range |
|---|---|---|---|---|---|---|
| A, same-game parlay | 135 | 85 | 12 | 64.5 cents | +9.6% | -3.9% to +22.1% |
| B, game winners | 27 | 14 | 0 | 58.2 cents | -11.1% | -43.0% to +21.4% |
| C, prop parlay | 81 | 39 | 7 | 58.1 cents | -3.1% | -21.8% to +15.7% |

The spec's minimum edge (4 points, 6 for B) is not applied on paper. With it on, 2 of these 135 picks would be left for A,
none for B and 8 for C.

Two smaller checks on the same games: the own number's weight was 0.10 (standard error 0.06), lower than before but still
above zero, and lines with a returning teammate did 0.9 points worse than their price against 0.1 for the rest. The settings
were not changed afterwards.

"Partly paid" means a player did not play and Polymarket settled that leg at a fraction. The live version skips players
on the injury list, which did not exist for these dates.

## What it means

- The rules do pick better than average legs: over the whole season they hit 2.8 points more often than the price shown.
  About half of that is not real money, because the price shown is often for a few cents' worth.
- What is left is about the size of the fee. **Break-even is the fair summary, not a profit.**
- November looked much better than December. Stopping at November would have given the wrong answer, as with Hit count v1.
- Our team rating adds nothing to the price of a game winner (weight -0.08, standard error 0.29), so there is no sign that
  strategy B can beat the market. It runs because it is one of the owner's strategies.

## What it costs to buy

Measured on December 31 on about 110 legs that passed the rules. Taking 20 contracts instead of the first one cost 1.2 cents
more on average, 2.1 cents on legs our own number likes and 0.5 cents on the rest. The check above adds those averages, because old
prices have no sizes. The live version reads each order book, so it pays the real price and skips legs with too little for sale.

## Limits

- A parlay is bought from a market maker who quotes the whole thing. These costs are the legs multiplied together, raised a
  little for legs that go together. A real quote is usually higher, so the results are more likely too good than too bad.
- No minutes, no past seasons and no exact numbers. Injury news between the saved list and the game is not seen.
- The extra cost was measured on one afternoon.
- December has now been used. The next honest evidence is the daily picks from January 1, 2027 on, which are kept apart from
  picks made with the button.

## Ideas that were tried and left out

- **A line that looks cheap next to the player's other lines.** It looked strong in November (+7 points for the top fifth), but on
  December 31, 6 of the 10 largest gaps had less than one contract for sale at that price. It needs recorded sizes.
- **Price moves in the last three hours**, and **a teammate newly missing**: neither added anything to the price.
