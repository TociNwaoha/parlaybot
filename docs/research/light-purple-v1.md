# Light purple v1

**December 30, 2026. A paper test is running. No edge has been shown: on past prices it broke even.**

## Idea

The original purple rules need minutes, positions and injuries, which Polymarket
[does not publish](polymarket-only-study.md). Light purple estimates a player's results from settled
Polymarket lines, stands in "had settled props in his team's last five games" for minutes, and takes
positions and injuries from Sleeper's free player list. It has its own record, separate from purple
and from Hit count v1. The full rules are in [the locked rules file](light-purple-v1-rules.md).

## Screen on past prices, December 3 to 29

| | Result |
|---|---|
| Props | 583, in 142 games |
| Hit rate | 85.6% |
| Average ask | 84.2 cents |
| Edge after the 0.11 fee | **0.0 cents** |
| 95% range | -4.2 to +3.8 |
| Edge after the 0.0695 fee | +0.5 cents (-3.6 to +4.3) |

- The rules were written before any result was calculated. The test would have been dropped only if the whole
  range had been below zero, so continuing is not evidence that the strategy works.
- These dates had already been used for Hit count v1, so this is a screen and not a clean held-out test.
- The injury rules could not be applied, because no past injury reports exist in this source.
- Positions are today's, not those on the day of the game.

## Paper test

- **Entries:** one check a day at 17:45 ET. The day's injury report and three earlier ones must be saved,
  so the first entries are due January 2, 2027 at the earliest. A missed report moves that date later.
- **Pass mark:** the first 200 settled entries, with the whole 95% range above zero after fees. It is decided once.
- **Blocked props** are saved separately, to show later whether the injury rules help. They never count towards the pass mark.
- **Locked rules:** the recorder compares a hash of the rules and code with the locked one, and stops if they differ.
  Changing `light_purple_rules.py`, `hit_count_rules.py` or the rules text ends the test.
- It only reads public web pages. It has no login and cannot place an order.

## Alerts

`light_purple_watchdog.py` runs daily at 17:40 ET, before the entry check. It sends one Telegram message
if the day's injury list is missing or has fewer than 300 players on teams, or if the previous evening's
entry check failed or did not run. It is silent otherwise.

It does not watch the jobs that collect finished games or settle entries; their status is only on the
Light purple page. If Telegram fails, the only trace is in the server log. Its tests use a fake
Telegram, and a real message has not been confirmed yet.

## Sleeper data

[Sleeper's documentation](https://docs.sleeper.com/) makes the API free for non-commercial use, asks for
at most one player download a day, and asks commercial users to contact Sleeper about a license. This
project stays within those limits. A paid product would need that license or a different source.

The documentation names only the NFL as supported for player lists. The NBA list works today, but it
could change or stop without notice. If it does, no report is saved and the test records no entries.

## Running it

Code: `parlaybot/light_purple_rules.py`, `light_purple_test.py`, `light_purple_page.py`,
`light_purple_watchdog.py` and `scripts/light_purple_history.py`. A fresh clone cannot record entries: `data/light-purple/` needs the
rules text and `RULES.sha256`, and the collected history is not in this repository.
`deploy/install.sh` does not install its timers.
