# Architecture

Parlaybot is one Python package with several entry points. They share a SQLite database and run as
separate systemd units, so a failed slate cannot take down the dashboard or the approval bot.

## Processes

| Unit | Command | Job |
|---|---|---|
| `parlaybot-slate` | `python -m parlaybot slate` | One picking run, at 12:15 and 17:45 ET |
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
| Rules | `strategy_phase1.py`, `strategy_d.py` (not connected), `purple_rules.py`, `light_purple_rules.py` (locked) |
| Model calls | `picker.py`, `council.py`, `grounding.py`, `llm_budget.py`, `llm_errors.py`, `llm_usage.py` |
| Slate run | `phase1_slate.py` (current), `slate.py` (original version; its helpers are still used) |
| Money controls | `pricer.py`, `risk.py`, `executor.py`, `manual_betting.py`, `game_start.py` |
| Results | `settle.py`, `stat_tracking.py`, `performance.py`, `slate_report.py` |
| Recorders | `lines.py`, `sports_lines.py`, `scores.py`, `propwatch.py`, `purple_test.py`, `light_purple_test.py`, `light_purple_watchdog.py` |
| Shared by research | `hit_count_rules.py` (locked), used by `scripts/hit_count_history.py` and Light purple; `swing_rules.py`, `swing_score_rules.py` |
| Interface | `dashboard*.py`, `prop_board.py`, `lines_page.py`, `sports_data.py`, `player_history.py`, `light_purple_page.py`, `assets/`, `telegram.py`, `bot.py` |

## The slate run

`phase1_slate.py` runs strategies A, C and B in that order. Each runs twice: once with a single
picker and once with the council, which is always paper.

The council calls seven roles. Four scouts grade every leg, a builder combines them, a skeptic
attacks each candidate, and a judge selects the final picks. Each role's instructions are a
Markdown file in `agents/`, and a hash of each file is stored with its output. A reply that breaks
its JSON schema, uses an unknown leg ID or names a player missing from the supplied rosters gets
one retry. A second failure ends that council run.

`llm_budget.py` stops model calls at a per-run token cap, a daily token cap or a daily dollar cap.

## Pricing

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
check a CSRF token: starting a slate, and the manual betting form above. It serves plain HTTP, so
it belongs behind a private network or a tunnel. `DASHBOARD_LOGIN=off` removes the login, and only starts on 127.0.0.1.

## Data

- `data/parlaybot.db` holds runs, inputs, every evaluated leg, model outputs, verdicts, parlays and settlements.
- `data/lines.db` holds price history. It is separate so the recorder never holds the main database's
  write lock. A row is written only when a market changes, and a second table logs each check, so the
  price at any checked time can still be recovered.

- `data/lines_sports.db` holds NFL and soccer prices. It has its own file and timer, so a problem there cannot affect
  NBA collection, and code that reads the NBA file never sees another sport.
- `data/scores.db` holds live scores and the matching moneyline prices for the Swing v2 test.
- `data/light-purple/` holds the Light purple paper test: its own database, injury reports and locked rules.

None of this data is in the repository.
