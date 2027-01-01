# Parlaybot

[![CI](https://github.com/TociNwaoha/parlaybot/actions/workflows/ci.yml/badge.svg)](https://github.com/TociNwaoha/parlaybot/actions/workflows/ci.yml)

Parlaybot looks for mispriced sports bets on Polymarket US and tests each idea before any money is at
risk. It records live prices, filters NBA player props with fixed rules, works out how likely each one
is, checks what it would really cost, and combines the best into practice parlays. Every pick is stored
and settled, so the results can be measured.

**No strategy here has been shown to make a profit, and the bot has never placed a real-money bet.** Live
trading is switched off. The point of the project is a system that can tell a real edge from a lucky streak.

![A strategy's page with sample data](docs/images/strategy-page.png)

_Strategy A's page, shown with sample data: the players, prices and picks are made up._

![Dashboard home page with sample data](docs/images/dashboard-home.png)

_The home page, shown with sample data: the players, prices and counts are made up._

![Prop board with sample data](docs/images/dashboard-props.png)

_The prop board, shown with sample data. It is a lookup, not a list of picks._

## What is in it

- **Three parlay strategies** that pick on paper every day: rules, a chance for each leg, real order book prices, settlement.
- **Price recorders** for NBA, NFL and soccer lines every five minutes, and live NBA scores every minute.
- **A research process** that fixes the rules and the pass mark before looking at results.
- **A dashboard** built on the Python standard library: a page per strategy that can generate more picks, today's games,
  price moves, players, every pick and its outcome.
- **Safety controls**: paper by default, a person approves any real bet, stake caps, a kill switch, and no automatic retry
  when an order's outcome is unclear.
- **Automated tests** on every push, with a scan of the full history for leaked secrets.

## How an idea is tested

1. **Write the rules first.** Entry rules, fees and the pass mark are written down before any result is calculated.
   For the hit count and Light purple studies, a hash of the rules and code makes later changes visible.
2. **Test on past prices.** Trades use recorded asking prices and pay fees, with a period held out where possible.
3. **Measure the uncertainty.** Whole games are resampled 10,000 times, because props from one game rise and fall together.
4. **Stop or go to paper.** A failed idea is stopped and stays in the repository as a negative result. A survivor must
   still pass a paper test.
5. **Only then discuss real money.** Nothing has reached this step.

## What the tests found

| Idea | Sample | Result after fees | Verdict |
|---|---|---|---|
| [Hit count v1](docs/research/hit-count-v1.md): props a player clears almost every game | 2,623 held-out props | -0.4 cents (95% range -2.1 to +1.3) | Stopped |
| [Swing v1](docs/research/swing-v1.md): buy a favorite that falls behind, sell on the comeback | 132 trades | -6.4 cents (-8.8 to -4.1) | Stopped |
| [Light purple v1](docs/research/light-purple-v1.md): strict player rules on free data | 583 props | 0.0 cents (-4.2 to +3.8) | On paper, unproven |
| [Pick engine v1](docs/research/pick-engine-v1.md): the legs of strategies A, B and C | 1,901 held-out legs | -1.4 cents (-3.5 to +0.8) | On paper, unproven |
| [Swing v2](docs/research/swing-v2-rules.md): the same idea using the real score | None yet | None yet | Recording scores |
| Purple props: the original premium tier | 101 saved props | +8.4 points | A lead, not proof |
| Purple and green props together | Saved props | No edge in the first half of the period | Failed |
| Parlays chosen by the models | 177 decided, 102 won | about -1.5% | No edge shown, replaced by rules |

Results are per $1 contract unless marked. Hit count, Swing, Light purple and Pick engine assume a 0.11 fee rate. Nearly all of the 177
parlays had been rejected by the price gate and were only tracked. They are priced at the product of
their leg prices; a real quote on related legs usually costs more, so -1.5% is likely optimistic.

One lesson repeated: Hit count v1 showed +2.6 cents on the first two weeks and -0.4 on the held-out dates. Pick engine v1 did
the same thing: its legs beat the price shown by 4.8 cents through November and by 1.3 in December, and by nothing at the
price of a real $10. Stopping at the first number would have given the wrong answer both times.

## How a pick flows through the system

This runs every day, on paper only.

```mermaid
flowchart TD
    PM[Polymarket US<br/>games, props, prices] --> F
    SL[Sleeper<br/>daily injury list, positions] --> F
    H[Settled lines<br/>this season's results] --> F
    F[Rule filters<br/>form, cushion, role, injuries] --> P[Chance<br/>75% market price, 25% own number]
    H --> P
    P --> B[Order book<br/>what $10 really costs]
    B --> C[Every allowed combination<br/>best chance for its cost, fee included]
    C --> D[Practice parlays<br/>strategies A, B and C]
    D --> S[Settlement from<br/>exchange results]
    S --> W[Dashboard]
    W -->|Generate picks| F
```

1. **Read.** `pick_engine.py` reads every open line of the day's games from Polymarket's public pages. No login.
2. **Filter.** Each leg has to pass the owner's rules: 8 of the last 10, room to spare, the player's real job, healthy.
3. **Estimate.** `chances.py` works out a chance from past results known only as ranges, and `team_ratings.py` rates teams.
4. **Price.** The best price shown is often for a few cents' worth, so each leg is priced for 20 contracts in its order book.
5. **Combine.** Every combination a strategy allows is tried. The best ones are saved as practice.
6. **Settle.** `daily_picks.py` fills in results from the exchange's own settlements.

An earlier version let language models choose, and tried to reject their parlays on price. That code (`picker.py`,
`council.py`, `pricer.py`, the Telegram approvals) is still here and switched off: [why](docs/decisions/0009-rules-pick-the-parlays.md).

## Stack

Python 3.12, SQLite, Requests, PyNaCl (Ed25519 request signing), pytest, systemd timers, GitHub
Actions. The dashboard is server-rendered with the standard library, with no web framework. The
old picker used DeepSeek by default or OpenRouter; nothing that runs now calls a model.

## Run it locally

Python 3.12 is required: `lines_page.py` uses f-string syntax that older versions reject.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q
```

The tests need no API keys. To use live data, copy `.env.example` to `.env`, fill it in, and run:

```bash
.venv/bin/python -m parlaybot check                 # tests each connection, prints no secrets
.venv/bin/python -m parlaybot discover              # lists tonight's games and markets
.venv/bin/python -m parlaybot.light_purple_test collect   # saves the settled lines of the last four days
.venv/bin/python -m parlaybot.light_purple_test report    # saves today's injury list
.venv/bin/python -m parlaybot.daily_picks try A           # what strategy A would pick now, nothing is saved
```

The picks need at least ten earlier games of a player. The season's history is not in this repository, so on a fresh
clone the second and third commands only find something after `collect` has run daily for a few weeks.

Leave `LIVE_TRADING=false`. The files in `deploy/` assume `/opt/parlaybot` on a Linux server with
systemd. CI does not deploy anything.

## Status

- **Working, on paper:** strategies A, B and C. Each has a page with its rules in plain words, its picks for the day and a
  Generate picks button. On held-out games they were about break-even before fees.
- **Working:** price recorders for NBA, NFL and soccer, live NBA scores, settlement and tracking, the prop board, player
  pages and the dashboard.
- **Switched off:** the first picker and the council of language models. They mostly copied the market's price as their own
  estimate, so the price gate had nothing to approve, and their player stats came from ESPN, which refuses the server.
- **Also on paper:** [Light purple v1](docs/research/light-purple-v1.md), which uses Polymarket lines and Sleeper's free injury list.
  It broke even on past prices (0.0 cents after fees, 95% range -4.2 to +3.8), so it is an unproven experiment.
- **Built but off:** live trading, manual betting, the purple paper test.
- **Unused:** `stats_feed.py`, a BALLDONTLIE client tested only against mocked responses. The owner chose
  not to use its API key. The purple test depends on it and stays off: a study found that Polymarket data alone cannot replace it.
- **Tested and stopped:** Hit count v1 and Swing v1. Neither reached a paper test.
- **Collecting data:** Swing v2, whose rules were written before the first live score was recorded.
- **Not connected:** `strategy_d.py` has rules and tests, but the slate run does not call it.

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Testing and CI](docs/TESTING.md)
- [Development log](docs/DEVLOG.md)
- [Research](docs/research/README.md): each study with its rules, method, results and limits
- [Decision records](docs/decisions/README.md)
- [Project context](docs/context/README.md): the strategy spec and the playbook the models read
