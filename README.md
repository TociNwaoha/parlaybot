# Parlaybot

[![CI](https://github.com/TociNwaoha/parlaybot/actions/workflows/ci.yml/badge.svg)](https://github.com/TociNwaoha/parlaybot/actions/workflows/ci.yml)

Parlaybot looks for mispriced sports bets on Polymarket US and tests each idea before any money is at
risk. It records live prices, filters NBA player props with fixed rules, asks a council of language
models to build parlays, rejects the ones that are not worth their price, and scores everything it
considered, including what it turned down.

**No strategy here has been shown to make a profit, and the bot has never placed a real-money bet.** Live
trading is switched off. The point of the project is a system that can tell a real edge from a lucky streak.

![Dashboard home page with sample data](docs/images/dashboard-home.png)

_The home page, shown with sample data: the players, prices and counts are made up._

![Prop board with sample data](docs/images/dashboard-props.png)

_The prop board, shown with sample data. It is a lookup, not a list of picks._

## What is in it

- **A full pipeline**, from market data to filters, model council, pricing, risk limits, approval, paper fills and settlement.
- **Price recorders** for NBA, NFL and soccer lines every five minutes, and live NBA scores every minute.
- **A research process** that fixes the rules and the pass mark before looking at results.
- **A dashboard** built on the Python standard library: today's games, price moves, every pick and its outcome.
- **Safety controls**: paper by default, a person approves each pick, stake caps, a kill switch, and no automatic retry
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
| [Swing v2](docs/research/swing-v2-rules.md): the same idea using the real score | None yet | None yet | Recording scores |
| Purple props: the original premium tier | 101 saved props | +8.4 points | A lead, not proof |
| Purple and green props together | Saved props | No edge in the first half of the period | Failed |
| Parlays chosen by the models | 177 decided, 102 won | about -1.5% | No edge shown |

Results are per $1 contract unless marked. Hit count, Swing and Light purple assume a 0.11 fee rate. Nearly all of the 177
parlays had been rejected by the price gate and were only tracked. They are priced at the product of
their leg prices; a real quote on related legs usually costs more, so -1.5% is likely optimistic.

One lesson repeated: Hit count v1 showed +2.6 cents on the first two weeks and -0.4 on the held-out dates. Stopping at the
first number would have given the wrong answer.

## How a pick flows through the system

This is the parlay pipeline as built. It is stopped at the moment; see [Status](#status).

```mermaid
flowchart TD
    PM[Polymarket US<br/>games, props, prices] --> F
    ESPN[ESPN public JSON<br/>game logs, rosters, injuries] --> F
    F[Rule filters<br/>purple, green, yellow, red] --> S[Single picker<br/>one LLM call]
    F --> C[Council<br/>4 scouts, builder, skeptic, judge]
    S --> V[Validation<br/>known market IDs, strategy rules]
    C --> V
    V --> P[Pricer<br/>edge after fees]
    P -->|fails| T[Stored and tracked,<br/>never bet]
    P -->|passes| R[Risk limits] --> TG[Telegram<br/>Approve or Decline]
    TG --> E[Executor<br/>paper fill by default]
    E --> ST[Settlement from<br/>exchange results]
    T --> ST
    ST --> D[Dashboard and<br/>calibration report]
```

1. **Discover.** `markets.py` lists NBA events, then reads each event's detail page for props.
2. **Research.** `research_espn.py` collects game logs, rosters and injuries. Missing data fails the leg.
3. **Filter.** `strategy_phase1.py` checks hit rate, cushion, minutes, role and injuries, and gives each leg a color.
4. **Propose.** A single picker and a seven-role council each work from the legs that passed. They answer
   with IDs from the supplied list; anything else is rejected.
5. **Price.** `pricer.py` averages the model's probability with the market's, subtracts fees, and requires a minimum edge.
6. **Approve.** A pick that passes goes to Telegram, where only allowlisted users can approve it.
7. **Settle.** `settle.py` uses the exchange's own settlements and scores every pick, bet or not.

## Stack

Python 3.12, SQLite, Requests, PyNaCl (Ed25519 request signing), pytest, systemd timers, GitHub
Actions. The dashboard is server-rendered with the standard library, with no web framework. The
models are DeepSeek by default or OpenRouter.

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
.venv/bin/python -m parlaybot slate --no-telegram   # one paper run (needs an LLM key)
```

Leave `LIVE_TRADING=false`. The files in `deploy/` assume `/opt/parlaybot` on a Linux server with
systemd. CI does not deploy anything.

## Status

- **Working:** price recorders for NBA, NFL and soccer, live NBA scores, settlement and tracking, the prop board and the dashboard.
- **Stopped:** the parlay picker and council. They need player stats from ESPN, which refuses requests from the server.
  Before that, the models mostly copied the market's price as their own estimate, so the price gate had nothing to approve.
- **On paper now:** [Light purple v1](docs/research/light-purple-v1.md), which uses Polymarket lines and Sleeper's free injury list.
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
