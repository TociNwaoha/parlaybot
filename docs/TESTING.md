# Testing and CI

```bash
.venv/bin/python -m pytest -q
```

Use Python 3.12. No keys are needed. `tests/conftest.py` gives each test a temporary database and a
fake Polymarket client that records every write call, so tests can check that nothing was bought.

## What the tests cover

| Area | Files |
|---|---|
| Pricing, risk, approval and execution | `test_core.py`, `test_game_start.py` |
| Manual betting | `test_manual_betting.py`, `test_manual_event_status.py`, `test_source_access.py` |
| Market and ESPN parsing | `test_markets_espn.py`, `test_slate.py` |
| How strategies A, B and C pick, and their pages | `test_picks.py`, `test_strategy_page.py` |
| Strategy rules | `test_strategy_phase1.py`, `test_strategy_v12.py`, `test_strategy_v13.py`, `test_strategy_v14.py`, `test_strategy_d.py` |
| Model calls and budgets | `test_llm_and_setup.py`, `test_council_slimming.py`, `test_guard_reasoning.py`, `test_budget_fix.py`, `test_llm_usage_accounting.py` |
| Recorders | `test_lines.py`, `test_sports_lines.py`, `test_scores.py`, `test_propwatch.py`, `test_purple_test.py`, `test_light_purple.py`, `test_light_purple_watchdog.py` |
| Player history | `test_player_history.py` |
| Research studies | `test_hit_count_rules.py`, `test_swing_rules.py`, `test_research_scripts.py` |
| Settlement and results | `test_settlement_dates.py`, `test_performance.py`, `test_performance_v2.py`, `test_slate_report.py` |
| Dashboard and history | `test_dashboard.py`, `test_dashboard_home.py`, `test_dashboard_explain.py`, `test_dashboard_fixes.py`, `test_dashboard_redesign.py`, `test_lines_sports.py`, `test_history_speed.py`, `test_parlays_page.py`, `test_proposal_visibility.py`, `test_run_history_rules.py`, `test_filters_dry_run.py` |

## What they do not cover

The live services are not contacted. A change in the ESPN or Polymarket response format will not
fail these tests; `python -m parlaybot probe` checks the live formats. The BALLDONTLIE client has
only ever run against mocked responses.

## CI

`.github/workflows/ci.yml` runs on every push and pull request:

1. **pytest** on Python 3.12.
2. **ruff**, limited to syntax errors, undefined names and similar real faults (`E9,F63,F7,F82`).
3. **gitleaks** over the full Git history.

Actions are pinned to commit hashes, and the gitleaks download is checked against its published
checksum. The workflow has read-only access, uses no repository secrets, and does not deploy.
