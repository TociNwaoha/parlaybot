# Development log

The project was not under version control before December 30, 2026. Earlier entries are
reconstructed from file dates, dated backup folders and the strategy spec, so they are a summary
and not a complete history.

## 2026-12-31
- Strategies A, B and C make picks again. They had not since December 2, and B never had: the model choosing them repeated the
  market's price, so no parlay could pass the price check. Plain code now follows the same rules (`pick_engine.py`), without
  models or ESPN. See [decision 9](decisions/0009-rules-pick-the-parlays.md).
- Each strategy has its own page: what it does in plain words, its picks for today, a Generate picks button, and how it is
  doing. Daily picks come at 11:30 AM and 5:52 PM ET and are practice only.
- Prices in the picks are what a real $10 costs in the order book. The price shown is often for a few cents' worth.
- Tested on 425 past games, with December held back: legs that pass the rules hit as often as they really cost, so no
  profit has been shown. See [pick engine v1](research/pick-engine-v1.md).
- Built two rules from the spec that never existed in code: a leg is skipped when a teammate with the same job is just back,
  and A leaves out the winner of a close game.
- Added `player_history.py`: a player's last 20 games and season averages from settled Polymarket lines. Results are
  ranges, because the lines are yes or no questions, and cover this season only.
- The prop board fills from the recorded Polymarket prices, with each player's last 10, last 15 and season hit counts on
  that exact line from settled Polymarket results. It had been empty since December 2 because only the parlay picker filled
  it, and the picker needs ESPN. It is a lookup: the hit-count rule failed its own test, and the page says so.
- Every parlay shows when it was picked, and the Parlays page is grouped by day. Parlays that were never bet say
  "Not bet" with what would have happened, instead of "Won · live".
- The home page starts with what is running, what is stopped and why. The picker button is hidden while ESPN refuses the server.
- Opening a single run is fast again: it matched two large tables row by row and timed out on the live data.
- Added a page for each player: the last 20 games as ranges from settled Polymarket lines, the last 10 against earlier this
  season, and the next game's lines. A change is called clear only when the two ranges cannot overlap. No minutes, threes
  or past seasons, because Toci chose to stay with the free source.
- The menu went from ten pages to seven, each with a sentence on what it is for. Strategies and AI agents are explained in
  plain words with their real state. Ideas that never worked are folded away by one list, `RETIRED` in `dashboard_shell.py`.
- The dashboard login can be switched off (`DASHBOARD_LOGIN=off`) when it listens on localhost only. It refuses to start
  that way on any other address, and answers only requests addressed to localhost.

## 2026-12-30
- Added a recorder for NFL and soccer prices, with its own database and timer.
- The Lines page can show NFL and soccer beside the NBA: a switcher lists only sports that have games, and game lines
  (moneyline, spread, totals, a soccer result with its draw) sit above player props. The NBA page is unchanged without that data.
- Made the Parlays page fast. It re-read a run's whole saved research for every leg; now each run is read once and
  the page shows 40 parlays at a time. Performance uses the same reader.
- Small dashboard fixes: Run now asks once before spending AI credits, filters apply on change, and a hit rate
  on fewer than 30 results is shown as a count instead of a percentage.
- Redesigned the dashboard. Every page now shares one frame (`dashboard_shell.py`, `assets/`), refreshes in
  place without losing filters, and marks prices that changed. Motion turns off with the system's reduced-motion setting.
- The home page shows the next tip-off and the biggest price moves from the recorded Polymarket lines. When ESPN
  refuses the schedule request, Polymarket's own game list is shown in its place.
- Added a recorder that saves NBA prop prices every five minutes, with a dashboard page.
- Studied whether settled Polymarket lines can replace a stats feed. Hit counts matched about 97%, but the
  purple rules also need minutes, positions and injuries, so the purple recorder stays off.
- Tested Hit count v1 on past games with rules fixed in advance. It failed: -0.4 cents per prop after fees on
  the held-out games. Its paper test was not started.
- Added tests for both studies.
- Started a paper test of Light purple v1, which adds positions and a daily injury report from Sleeper to Polymarket's
  settled lines. Its past-price screen broke even: 0.0 cents after fees on 583 props (95% range -4.2 to +3.8).
- Added a daily Telegram alert for a missing injury list or a failed Light purple entry check.
- Tested Swing v1, which buys an early-trailing favorite and sells on the comeback. It lost 6.4 cents per contract after fees on
  132 past trades (95% range -8.8 to -4.1), so no paper test was started.
- Added a recorder that saves live NBA scores beside the moneyline price every minute, and wrote the Swing v2 rules
  before any score was recorded.
- Moved the source into Git, replaced server-specific values, and added CI and documentation.

## 2026-12-29
- Added a script that fetches exchange settlements for legs that were never settled, and corrected
  game dates for night games, which fall on the next day in UTC.
- Measured 26,104 settled legs. Purple props were 8.4 points ahead after fees on 101 props. Purple and
  green together failed because the edge was zero in the first half of the period.
- Built the purple paper test, with its pass mark fixed in advance. It has not been started.

## 2026-12-20
- Restricted the dashboard to the server's own loopback address.

## 2026-11-24 to 2026-11-25
- Added manual betting behind its own switch, a PIN and an address check.
- Wrote the strategy D rules for role-player unders. The slate run does not use them.

## 2026-11-22 to 2026-11-23
- Added model usage accounting and token and dollar caps.
- Shortened the council's inputs and set output limits per role.

## 2026-11-20 to 2026-11-21
- Strategy spec v1.4: the purple tier, a check that a stat is the player's job, and roster grounding
  after models named players who were not in the game.
- Redesigned the dashboard, and made picks expire when a game starts.

## 2026-11-17 to 2026-11-19
- Wrote the strategy spec and moved the objective rules into code, ahead of any model.
- Added performance pages, run history, nightly backups and the prop availability recorder.

## 2026-11-10 to 2026-11-15
- First version: market discovery, one picker, the pricer, risk limits, Telegram approval, paper fills and settlement.
- Made ESPN the default research source.
