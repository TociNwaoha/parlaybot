# Parlaybot

[![CI](https://github.com/TociNwaoha/parlaybot/actions/workflows/ci.yml/badge.svg)](https://github.com/TociNwaoha/parlaybot/actions/workflows/ci.yml)

An NBA research and paper-trading system for Polymarket US. It finds tonight's games and
player-prop markets, filters them with fixed rules, asks language models to combine the
survivors into parlays, and then tries to reject each parlay on price. Everything it proposes
is stored and settled, including what it rejected, so the results can be measured.

**It has not shown a profit, and it has never placed a real-money bet.** Live trading is switched off.

![Dashboard home page with sample data](docs/images/dashboard-home.png)

_The dashboard, shown with made-up players and prices._

## How a pick flows through the system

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

## Results so far

| Measure | Result | What it means |
|---|---|---|
| Real-money bets | 0 | No live fills and no manual bets |
| Decided picks | 102 won, 75 lost | Nearly all were rejected by the price gate and only tracked |
| Return on those picks | about -1.5% | After API fees, priced at the product of the leg prices |
| Purple props | +8.4 points after fees | Only 101 saved props: a lead, not proof |
| Purple and green together | Failed | The edge had to hold in both halves of the period, and it was zero in the first |

A real quote on correlated legs usually costs more than the product of the leg prices, so the
-1.5% is likely optimistic. A four-week paper test of purple props is built with its pass mark fixed
in advance. It is switched off and has recorded no picks.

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

- **Working:** filters, picker, council, pricing, tracking, dashboard, and a recorder that saves prop prices every five minutes.
- **On paper now:** [Light purple v1](docs/research/light-purple-v1.md), which uses Polymarket lines and Sleeper's free injury list.
  It broke even on past prices (0.0 cents after fees, 95% range -4.2 to +3.8), so it is an unproven experiment.
- **Built but off:** live trading, manual betting, the purple paper test.
- **Unused:** `stats_feed.py`, a BALLDONTLIE client tested only against mocked responses. The owner chose
  not to use its API key. The purple test depends on it and stays off: a study found that Polymarket data alone cannot replace it.
- **Tested and stopped:** Hit count v1, a strategy using only Polymarket data. On 2,623 held-out props its edge was
  -0.4 cents after fees (95% range -2.1 to +1.3), so its paper test was not started.
- **Not connected:** `strategy_d.py` has rules and tests, but the slate run does not call it.

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Testing and CI](docs/TESTING.md)
- [Development log](docs/DEVLOG.md)
- [Research](docs/research/README.md): three studies, including the negative result above
- [Decision records](docs/decisions/README.md)
- [Project context](docs/context/README.md): the strategy spec and the playbook the models read
