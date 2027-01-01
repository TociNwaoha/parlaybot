# Architecture

Parlaybot is one Python package with several entry points. They share a SQLite database and run as
separate systemd units, so a failed run cannot take down the dashboard or the approval bot.

## Processes

| Unit | Command | Job |
|---|---|---|
| `parlaybot-picks-early`, `-evening` | `python -m parlaybot.daily_picks make early` or `evening` | The day's practice parlays for strategies A, B and C, at 11:30 and 17:52 ET |
| `parlaybot-picks-settle` | `python -m parlaybot.daily_picks settle` | Results of those parlays and final scores, every hour |
| `parlaybot-slate` | `python -m parlaybot slate` | The old picking run with language models. Switched off |
| `parlaybot-bot` | `python -m parlaybot bot` | Telegram approvals, expiry, settlement every 10 minutes, nightly backup |
| `parlaybot-dashboard` | `python -m parlaybot dashboard` | Web pages |
| `parlaybot-lines` | `python -m parlaybot.lines` | Records prop prices every five minutes |
| `parlaybot-lines-sports` | `python -m parlaybot.sports_lines` | Records NFL and soccer prices every five minutes |
| `parlaybot-scores` | `python -m parlaybot.scores` | Records live NBA scores beside the moneyline price every minute |
| `parlaybot-propwatch` | `python -m parlaybot propwatch` | Records hourly how many props each game has |
| `parlaybot-purple-test`, `parlaybot-purple-settle` | `python -m parlaybot.purple_test` | The purple paper test |
| `parlaybot-light-purple-report`, `-collect`, `-record`, `-settle` | `python -m parlaybot.light_purple_test` | The Light purple paper test: injury report, finished games, entries at 17:45 ET, results |
| `parlaybot-light-purple-watchdog` | `python -m parlaybot.light_purple_watchdog` | Alerts at 17:40 ET if the injury list or the last entry check is missing |
| `parlaybot-report@` | `python -m parlaybot.slate_report` | Writes a report 20 minutes after a slate |

`deploy/install.sh` installs only the bot, slate and dashboard units. The others are added by hand.

## Modules

| Area | Files |
|---|---|
| Market access | `pm_client.py` (signed REST client), `markets.py` (discovery and parsing) |
| Research | `research_espn.py`, `injuries.py`, `roles.py`; `research.py` is the optional `nba_api` source |
| Practice picks | `pick_engine.py` (decides), `chances.py` (a player's chance from past games, fees), `team_ratings.py`, `daily_picks.py` (runs, saves and settles them) |
| Rules | `strategy_phase1.py`, `strategy_d.py` (not connected), `purple_rules.py`, `light_purple_rules.py` (locked) |
| Model calls | `picker.py`, `council.py`, `grounding.py`, `llm_budget.py`, `llm_errors.py`, `llm_usage.py` |
| Old slate run | `phase1_slate.py`, `slate.py` (original version; its helpers are still used) |
| Money controls | `pricer.py`, `risk.py`, `executor.py`, `manual_betting.py`, `game_start.py` |
| Results | `settle.py`, `stat_tracking.py`, `performance.py`, `slate_report.py` |
| Recorders | `lines.py`, `sports_lines.py`, `scores.py`, `propwatch.py`, `purple_test.py`, `light_purple_test.py`, `light_purple_watchdog.py` |
| Shared by research | `hit_count_rules.py` (locked), used by `scripts/hit_count_history.py` and Light purple; `swing_rules.py`, `swing_score_rules.py` |
| Interface | `dashboard*.py`, `strategy_page.py`, `prop_board.py`, `lines_page.py`, `sports_data.py`, `player_page.py`, `player_history.py`, `light_purple_page.py`, `assets/`, `telegram.py`, `bot.py` |

## Making picks

`pick_engine.py` decides for strategies A, B and C. It is plain code with no login, and it cannot place an order.

1. Read every open line of the day's games from Polymarket's public pages.
2. Drop the lines that break a rule in the [spec](STRATEGY-SPEC.md), and count why.
3. Give each line a chance: 75% the market's price and 25% our own number, on the odds scale. The own number comes from
   settled lines (`chances.py`) or from this season's scores (`team_ratings.py`).
4. Read the order book of each line that is left. A line costs what 20 contracts really cost, not the best price shown.
   The best price in the book also replaces the one on the game's page, which can be half a minute older.
5. Try every combination the strategy allows, raise the cost of legs that go together, add the fee, and keep the parlays
   with the highest chance for their cost. A parlay is never made twice.

`daily_picks.py` runs this on timers and saves each parlay as `PRACTICE` with `variant` `rules`. The Generate picks button
starts the same code in its own process with `variant` `extra`, so the season's results never stay in the dashboard's
memory. Daily picks ignore generated ones, so clicking cannot change a strategy's own record. Settlements come from
Polymarket. When a player does not play, the leg pays the fraction Polymarket settles it at.

The injury list is the one Light purple saves once a day at about 17:30 ET. Picks made earlier use the list of the day before,
and the page says so. Without a list from the last day, player props are off.

## The old slate run

This has been off since December 29, and the pick engine replaced it on January 1, 2027: see
[decision 9](decisions/0009-rules-pick-the-parlays.md). `phase1_slate.py` runs strategies A, C and B in that order. Each runs twice: once with a single
picker and once with the council, which is always paper.

The council calls seven roles. Four scouts grade every leg, a builder combines them, a skeptic
attacks each candidate, and a judge selects the final picks. Each role's instructions are a
Markdown file in `agents/`, and a hash of each file is stored with its output. A reply that breaks
its JSON schema, uses an unknown leg ID or names a player missing from the supplied rosters gets
one retry. A second failure ends that council run.

`llm_budget.py` stops model calls at a per-run token cap, a daily token cap or a daily dollar cap.

## Pricing in the old slate run

```
market probability = product of the leg prices
probability used   = SHRINK * model + (1 - SHRINK) * market
edge               = probability used - price - fee
```

`SHRINK` defaults to 0.5 because the models' probabilities have not been shown to be calibrated.
Picks that miss only the edge requirement, with an edge of zero or more, go on a watchlist.

## Life of a parlay

```mermaid
stateDiagram-v2
    [*] --> PRACTICE: made by the pick engine
    PRACTICE --> SETTLED: never bet
    [*] --> PENDING: passed every gate
    [*] --> PRICER_REJECTED: failed rules, price or risk
    [*] --> WATCHLIST: short on edge only
    PENDING --> DECLINED
    PENDING --> EXPIRED: game started
    PENDING --> APPROVED
    APPROVED --> FAILED: blocked by a second check
    APPROVED --> EXECUTING
    EXECUTING --> FILLED
    EXECUTING --> NO_FILL
    EXECUTING --> UNKNOWN: outcome unclear
    UNKNOWN --> FILLED: reconciled by hand
    UNKNOWN --> NO_FILL: reconciled by hand
    FILLED --> SETTLED
```

An unclear exchange response becomes `UNKNOWN` and is never retried automatically, because a
retry could buy twice.

## Money controls

- `LIVE_TRADING` is off by default and is checked again at approval, so turning it off blocks older live cards.
- Only strategy A can trade live, and only with a $2 stake and a $16 daily cap.
- Risk limits run before a card is sent and again at approval. A `KILL` file stops slates and approvals.
- Manual betting has its own switch, off by default. It needs a PIN, a loopback or Tailscale address, and has stake and daily caps.

## Dashboard

The dashboard uses HTTP Basic authentication and refuses to start with a password under 12
characters. Pages read the database in read-only mode. Two actions change something, and both
check a CSRF token: Generate picks, which only makes practice parlays, and the manual betting form above. It serves plain HTTP, so
it belongs behind a private network or a tunnel. `DASHBOARD_LOGIN=off` removes the login, and only starts on 127.0.0.1.

## Data

- `data/parlaybot.db` holds runs, inputs, every evaluated leg, model outputs, verdicts, parlays, settlements and final scores.
- `data/lines.db` holds price history. It is separate so the recorder never holds the main database's
  write lock. A row is written only when a market changes, and a second table logs each check, so the
  price at any checked time can still be recovered.

- `data/lines_sports.db` holds NFL and soccer prices. It has its own file and timer, so a problem there cannot affect
  NBA collection, and code that reads the NBA file never sees another sport.
- `data/scores.db` holds live scores and the matching moneyline prices for the Swing v2 test.
- `data/light-purple/` holds the Light purple paper test: its own database, injury reports and locked rules.

None of this data is in the repository.
