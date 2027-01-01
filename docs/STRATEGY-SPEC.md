# Parlaybot Strategy Spec v1.5

Owner: Toci · Written: 2026-11-18 · Updated: 2026-12-31 (v1.5: strategies A, B and C are picked by plain code, see the
next section; v1.4 on 2026-11-20: premium tier, stat-matches-job, consistency, A at 1.5x with stars + 30-min starters,
lineup scout, no invented players, error logging) · Status: A, B and C run on paper through `pick_engine.py`

This is the source of truth for how parlaybot picks bets. Codex builds from it. When a rule
changes, change it here first, bump the version at the top, then build.

---

## v1.5: how A, B and C pick now

The legs, prices and combinations below come from v1.4. What changed is who chooses, and what the rules are measured on.
Where this section and a later one differ, this one is what runs. Parlays made this way are stamped version 15.

| v1.4 | v1.5 | Why |
|---|---|---|
| A model proposes parlays, a council judges them (Section 5) | Code tries every allowed combination and keeps the best value | The models copied the market's price, so nothing could pass |
| Game logs from ESPN | Settled Polymarket lines, as ranges ("15 to 19 points"), this season only | ESPN refuses the server, and Toci chose to stay free |
| Last-10 median | The usual number: an average fitted to those ranges, newer games counting more | Exact results are not known |
| At least 8 of the last 10, 11 of the last 15 | The same shares (80% and 73%) of the games whose result is known, at least 8 of 10 known | Some games had no line close enough to tell |
| Median minutes, 30-minute starters | Had settled lines in 4 of the team's last 5 games; starter = one of the team's top five by points, rebounds and assists | No minutes in the free data |
| Position from ESPN | Position from the saved Sleeper list | Same reason |
| Questionable players allowed with a reason | Anyone with an injury status is skipped | No one is there to judge the reason |
| Returning teammate turns a leg yellow (5d) | The leg is skipped when a teammate with the same top-two stat missed a team game in the last five days and has lines again | Nothing chooses among yellow legs |
| Moneyline left out of A in a close game | The same, at a spread of 4 or less | |
| Stacking one player's PRA on their other stats in C | Not done; other pairs of one player are | Its price cannot be estimated without a real quote |
| p used = half council, half market | 75% the market's price, 25% the player's or team's own results, on the odds scale | Fitted on games through November 30 |
| Leg price = best ask | Average price of 20 contracts in the order book | The best ask is often for a few cents' worth |
| Minimum edge of 4 or 6 points | Not applied on paper: each day gets its best picks | So that every strategy builds a record |
| 8 picks a day in total | A up to 5, C up to 3, B 1 | B came last and would never have had a turn |

Picks are made at 11:30 AM ET for games before 6 PM (with the injury list of the day before) and at 5:52 PM ET for the
rest. The button on a strategy's page makes more with the same rules, kept apart from the daily picks in every total.
How the settings were chosen and what the test on past games showed: [pick engine v1](research/pick-engine-v1.md).

---

## 0. Principles

1. **Strategies are separate products.** Each has its own settings, its own picks, its own
   scoreboard, and its own paper/live switch. A new or changed strategy always starts on paper.
2. **The market price is a probability.** A leg at 0.80 means the market thinks it hits ~80%.
   A bet only makes money long-term if it hits more often than its price plus fees. Every pick
   shows "needs to hit X% to profit · council says Y%".
3. **Objective filters before opinions.** Hard rules (prices, hit rates, roles, injuries) run in
   code before any AI sees a leg. The AI only chooses among legs that already passed.
4. **Nothing is guaranteed.** "Guaranteed" props are legs with a high recent hit rate, not
   certainties. Six 90% legs together hit only about 53% of the time.
5. **Every pick is stamped and kept.** Strategy, spec version, model, rules, and inputs are stored
   with every pick, so results from different versions never get mixed.

---

## 1. Shared rules (all strategies)

| Rule | Value | Where enforced |
|---|---|---|
| Max price for any single leg | 0.93 (v1.2; pre-game legs above this add almost nothing) | code, before the AI |
| Min price for any single leg | 0.55 | code |
| Leg on a player listed Out or Doubtful | never | code (injury report) |
| Leg on a player listed Questionable / Day-To-Day | allowed only if the council names the risk; shown in yellow | council + display |
| Two legs on the same market | never | code |
| Game starts within 10 minutes | no new picks | code |
| Same parlay already proposed today | not re-proposed | code |
| Payout floor | 1.6x (combined price ≤ 0.625); **A: 1.5x (≤ 0.667)** (v1.4) | code |
| Payout ceiling | 3.0x (combined price ≥ 0.333), unless the strategy says otherwise | code |

All values are per-strategy settings with these as defaults.

---

## 2. Leg quality filters (code, objective)

Computed from each player's game logs (current season, regular season only) before the AI sees
anything. A prop leg must pass ALL of these:

1. **Hit rate on this exact line.** In the player's last 10 games played, the line was cleared in
   at least **8 of 10**. Also check the last 15: at least **11 of 15**. If the player has played
   fewer than 15 games this season (common in November), use all games played and require the
   same rate (at least 73%, rounded up), with a minimum of 10 games played. Settings:
   `PROP_MIN_HITS_L10=8`, `PROP_MIN_HITS_L15=11`, `PROP_MIN_GAMES=10`. (v1.1)
2. **Cushion below the median.** The line is at least **15% below** the player's last-10 median
   for that stat (e.g. median 12 rebounds → line 10 or lower). Setting: `PROP_MIN_CUSHION=0.15`.
   This is Toci's rule: "averaging 12 rebounds, I'll take 8."
3. **Minutes are stable.** Median minutes over the last 5 games ≥ 24, and no game under 15 minutes
   in the last 5 unless that game was a blowout (final margin ≥ 20). Settings:
   `PROP_MIN_MEDIAN_MIN=24`, `PROP_MIN_FLOOR_MIN=15`.
4. **Role rules by stat:**
   - **Rebounds (REB):** player's position contains C, or position contains F AND last-10 rebound
     median ≥ 7. (Centers and power forwards.)
   - **Assists (AST):** the ball has to be in the player's hands. GREEN if position contains G and
     last-10 assist median ≥ 4 (e.g. Stephon Castle, Cade Cunningham). YELLOW if not a guard but
     last-10 assist median ≥ 6.5 (offense runs through him: Draymond, LeBron, Boozer-type); the
     council may promote it with a stated reason. Otherwise no assist legs. (v1.2)
   - **Points (PTS):** last-10 points median ≥ 15 (real scorers).
   - **Threes (3PM):** excluded from all strategies (too up and down). (v1.2)
   - **PRA:** allowed, same hit-rate and cushion rules.
5. **Role changes from injuries count.** If a team's top-2 usage player at the position is Out,
   the research must say who absorbs the role (e.g. Franz Wagner as playmaker when Paolo Banchero
   is out). Phase 1: the matchup analyst reasons about this from the injury report and recent logs.
   Phase 4: measured with usage data.

Moneyline legs: market price 0.55–0.90, and the council must state a specific reason the team
wins (injuries, form, matchup, rest), not "they're better."

5b. **Stat must be the player's job (v1.4).** Compute each player's L10 medians for PTS, REB, AST
   and divide by starter norms (PTS 15, REB 6, AST 4). The two highest ratios are his top-2
   categories. A REB or AST leg is blocked unless that stat is in his top 2 (PTS is always allowed
   for players passing the PTS role rule; PRA allowed for anyone passing hit-rate rules). Log every
   block. Why: Nov 19, Brook Lopez REB 4 (3 reb, 23 pts) and Cedric Coward REB 6 (4 reb, 19 pts)
   missed on the wrong stat. One night is thin evidence, so track whether this rule's blocks would
   have hit.
5c. **Consistency (v1.4).** Store each leg's coefficient of variation (stdev ÷ mean, last 15) for
   its stat. Shown on the leg board. Premium requires CV ≤ 0.30. (Inconsistent scorers, e.g. a
   streaky star, are never premium even at a low line.)
5d. **Returning teammates (v1.4).** Store a daily injury snapshot. A player is "returning" if he was
   Out in any of the last 3 snapshots and is not Out today. When a returning player shares a
   role with a teammate (same top-2 stat), that teammate's legs on that stat drop to YELLOW with
   reason "teammate returning". Nov 19: Kuminga's return cost Ayo Dosunmu his points line.
6. **Blowout rule (v1.2).** If the market spread has a team favored by **8+ points**, that team's
   star PTS and PRA lines must be at or below **75% of the L10 median** (e.g. Wembanyama median
   29.5 → 20+ passes, 25+ does not). Applies ONLY to the favored team's star PTS/PRA legs, never to
   rebounds or assists. Setting: `BLOWOUT_SPREAD=9` (v1.3, was 8), `BLOWOUT_MAX_LINE_PCT=0.75`.
   The council can also call a blowout below 8 points when the opponent isn't competitive (e.g. a
   team "just playing out the season"), and must say why.
7. **Back-to-backs:** ignored (Toci's call, v1.2).

### Leg board (v1.2, premium tier v1.4)

Every evaluated leg gets a color, shown on the dashboard's leg board:
- **PURPLE = premium (v1.4):** green AND player is a star or a starter with L5 median minutes ≥ 30
  AND the stat is in his top 2 AND L10 ≥ 9/10 AND L15 ≥ 13/15 (or ≥ 87% of available games, min 10)
  AND CV ≤ 0.30. Proven stars doing their job (Nov 19: Towns, Wembanyama, Brunson all hit).
  Shown first.
- **GREEN** = passes every check above. These are the main list.
- **YELLOW** = passes price, injury, team and minutes, but has one caution: hits exactly 7 of 10,
  cushion 10–15%, non-guard assist leg (median ≥ 6.5), player listed Questionable/Day-To-Day, or
  blowout rule triggered. Shown with a one-line reason. Builders may use a yellow leg only if the
  council writes why.
- **RED** = everything else. Stored, not shown.

Each leg shows: player, team, stat, line, price, hits L10, hits L15/available, median, cushion,
median minutes, position, color, and reason.

---

## 3. Strategies

### A. Same-Game Correlation — PRIORITY, PAPER

Toci's proven strategy (v1.3). Predict what should happen **inside one game** and stack it.
Predicting across games is harder; inside one game, the legs share a script.

| Setting | Value |
|---|---|
| Legs | **2–5, 3 preferred** (v1.4) |
| Same game | **required** — every leg from one game |
| Moneyline | **optional** (v1.3). Include it when one side has a specific edge (injuries, form). In a close game between two competitive teams (spread ≤ 4, both contenders), skip the moneyline and take props from **both** teams: competitive games mean starters play full minutes |
| Players (v1.4) | **At least one star leg** (top-2 scorer on his team) is required. Every other leg must be a high-minute starter (L5 median minutes ≥ 30) doing his job (top-2 stat). **At most one role player** (24–30 min) per parlay. Role-player legs are optional, never required |
| Combined price | **0.333–0.667 (1.5x–3.0x)** (v1.4). Three ~90% legs ≈ 1.37x (too low): add a 4th leg. Three ~85% legs ≈ 1.63x. If a safer line (Wemby 20 vs 25) drops the payout under 1.5x, add another in-game leg instead of raising the line |
| Diversification | Each team's moneyline appears in **at most one** parlay per day. Player props may repeat across parlays |
| Correlation (v1.4) | Favor legs that rise together (team wins + its star's points + its point guard's assists). **Block teammates on the same REB or AST stat** in one parlay (they compete for it). Teammate PTS/PRA pairs are allowed only when both are stars |
| Moneyline as weakest leg (v1.4) | If the scouts rate the moneyline as the weakest leg, the builder must also propose the same parlay without it (props only, same game) so both versions get priced |
| Examples | Grizzlies ML + Boozer 10+ pts + Boozer 6+ reb · Spurs ML + Wemby 20+ + Castle 10+ · Knicks vs Wolves (close): Brunson 25+ PRA + Towns 8+ reb + McDaniels 10+ pts · Grizzlies ML + Boozer 6+ reb + Coward 6+ reb |
| Watch-out | Blowouts: Section 2 rule 6 at 9+ point spreads (stars only). |
| Mode | PAPER, like the others. Live trading is switched off; if it is ever switched on, $2 a parlay and $16 a day |

### B. Moneylines (straight or 2–3 teams) — RARE, PAPER

Only very strong spots. Straight single moneylines or 2–3 moneylines across different games.

| Setting | Value |
|---|---|
| Legs | 1–3 |
| Same game | not allowed for 2+ legs (different games) |
| Leg price | 0.55–0.85 each |
| Combined price | 0.333–0.625 (a single moneyline must be priced 0.55–0.625) |
| Bar | higher than A: council must agree unanimously, and min edge is 1.5x strategy A's |
| Mode | PAPER |

### C. Props Only (2–6 legs, any games) — PRIORITY, PAPER until proven

Scan all prop candidates that passed Section 2 and combine the strongest, across any games.
Example: Giannis 8+ reb, Giannis 20+ pts, Curry 25+ pts, Luka 30+ pts. Prefer **4–6 legs** built from high-hit-rate legs priced 0.80–0.93 (six 0.90 legs ≈ 1.9x).

| Setting | Value |
|---|---|
| Legs | 2–6 |
| Same game | allowed, not required |
| Leg price | 0.70–0.93 |
| Combined price | 0.333–0.625 (1.6x–3.0x) |
| Legs from one player | unlimited (v1.2). Stacking is encouraged: if he's taken at 15 pts and 7 reb, adding 22+ PRA adds little risk. Real-quote check (Section 4.6) prices the correlation. |
| Max legs from one game | 3 |
| Watch-out | The parlay is only as good as its weakest leg. Show every leg's hit rate; the council must call out the weakest one. |
| Mode | PAPER. Goes live when its scoreboard earns it (Section 7). |

Strategies run in this order every slate: A, C, B. Up to **8 picks per day in total** across
strategies (v1.2): good trades, diversified. Defaults: A up to 5, C up to 3, B up to 1, total cap
`MAX_PICKS_PER_DAY=8`. Fewer is fine; zero is fine when nothing is good.

---

## 4. Pricing and gates

1. **Indicative price** = product of leg prices (what it costs if legs were independent).
2. **Council probability** = the judge's final joint probability (Section 5).
3. **p used** = SHRINK × council + (1 − SHRINK) × market. Default SHRINK 0.5 until 100+ settled
   picks show the council is calibrated.
4. **Needs-to-hit %** = price + fee at that price. Shown on every pick in plain words.
5. **Edge** = p used − price − fee. Gate per strategy: A ≥ 0.04, C ≥ 0.04, B ≥ 0.06 (settings).
6. **Real-quote check (same-game legs, live strategies only):** for picks that pass the gate,
   request a real Polymarket combo quote (create RFQ, read quotes for up to 8 seconds, then delete
   the RFQ without accepting). Recompute edge on the real quote. Only show the pick if it still
   passes. Cap: 5 quote checks per run. Correlated same-game legs usually quote above the product,
   so this is where fake edge gets removed.
7. Rejected picks are still stored and settled (tracked, not bet) so the scoreboard learns from them.
8. **Watchlist (v1.3).** Picks that pass every rule but fall short only on the edge gate (edge ≥ 0)
   are shown on the dashboard as WATCHLIST, not hidden. Toci may take them by hand. Performance
   shows their would-have P&L next to the bot's real picks, so the data decides whether the gate
   is too strict.
9. **Structured reasons (v1.3).** The picker/judge output has required fields per parlay:
   `weakest_leg` (leg id + why), `moneyline_reason` (if a moneyline is included), `blowout_note`
   (if any game has a 9+ spread or the picker expects a blowout). Missing field → re-ask the model
   once with the exact error; if still missing, reject with that reason. Reasons buried in free
   text don't count.

---

## 5. Council and agent files (Phase 2)

Every agent is a plain markdown file in `/opt/parlaybot/agents/` that Toci can read
and edit. The code loads them at run time; nothing about an agent's thinking lives in Python.

```
agents/
  PLAYBOOK.md          Toci's philosophy. Prepended to EVERY agent's instructions.
  stats_scout.md       grades legs from game logs: hit rates, medians, minutes
  lineup_scout.md      (v1.4) who's out, who's returning, minutes changes, who absorbs whose role
  matchup_scout.md     game type, pace, defense, blowout risk
  offense_scout.md     how the team scores, who has the ball (usage when available)
  parlay_builder.md    combines green legs (and justified yellows) into parlays per strategy
  skeptic.md           finds the most likely way each parlay loses; kill or keep
  judge.md             final picks, joint probability, short written case per pick
```

**Grounding (v1.4):** every agent receives both teams' current rosters (ESPN) and the injury
report, and may only name players present in its inputs. Validation rejects output that names a
player not on either roster. (Nov 20: the skeptic invented "Naz Reid" for Charlotte and "Randle and
Porter Jr." for Brooklyn.)

**Errors (v1.4):** every failed LLM call stores the exception type, message, HTTP status, and the
first 300 characters of the response body (never keys), and is retried once after 5 seconds.
Inputs are compact: only GREEN/YELLOW/PURPLE legs, one line each.

Each file has the same sections: **Role**, **Inputs it sees**, **What to do**, **Rules it must
follow**, **Output format** (strict JSON schema). The output schema is enforced in code; bad
output is dropped, never repaired.

**Pipeline (leg-first, Toci's design):**
1. Code filters legs (Section 2) → green / yellow board.
2. The three scouts each grade every green and yellow leg (probability + one-line reason).
3. The parlay builder makes candidate parlays per strategy from the graded legs.
4. The skeptic attacks each candidate; killed parlays are stored with the reason.
5. The judge picks the final parlays (up to the daily cap) and gives a joint probability.
6. Pricer gates (Section 4), then the dashboard.

**Variant test:** run the leg-first pipeline next to the current single-picker ("parlay-first")
on the same slates, as separate strategy variants with separate scoreboards (paper for the new
variant). The numbers pick the winner.

**Versioning:** each run stores a hash of every agent file used. Editing any agent file creates a
new agent version; Performance can filter by it.

Strategy B requires the stats and matchup scouts to both favor the side and the skeptic to keep it.
Until Phase 2 ships, the single picker receives PLAYBOOK.md and per-strategy instructions.

---

## 6. Dashboard

Strategy-first. Telegram becomes notifications only once approvals move to the dashboard.

- **Today:** picks grouped by strategy (A, C, B), each with legs, filter results per leg,
  needs-to-hit %, council probability, edge, real-quote result, and Polymarket links.
- **Approve / Decline on the dashboard:** Phase 3, only after the dashboard is reachable privately
  (Tailscale) or over HTTPS. Until then approvals stay in Telegram.
- **Runs:** every run with its candidates, filters, research, and each council member's output.
- **Performance:** per strategy and overall; live and paper separate; P&L, ROI, hit rate,
  hit rate by leg type, expected vs actual.
- **Strategies page:** current settings per strategy, mode (paper/live), version.

---

## 7. Data, versioning, going live

- **Margin per leg (v1.4):** after settlement, store the player's actual stat and margin
  (actual − line) for every leg, bet or not. Show it in the ledger and run pages. "Hit by 1" and
  "hit by 12" are different evidence.
- **Calibration per tier (v1.4):** Performance shows, for purple / green / yellow legs and for
  parlays per strategy: actual hit rate vs the market's implied probability, with n. Stakes only go
  up on a tier that beats the market over 2–3 weeks.

- Every pick stores: strategy, spec version (`STRATEGY_SPEC_VERSION`, starts at 1), model, rules
  snapshot, settings snapshot, and run inputs.
- Nightly backup of the SQLite database to `data/backups/` (keep 30 days).
- Performance can filter by strategy and spec version.
- **A strategy moves from paper to live when:** 50+ settled picks on the current version, ROI > 0
  at the prices it would have paid, and the council's accuracy (Brier) beats the market's.
  Toci flips the switch; the bot never promotes itself.

---

## 8. Build phases

### Phase 1 — Strategies and objective filters
- Strategy framework (settings per strategy, mode per strategy, order, max picks).
- Section 1 shared rules and Section 2 leg filters in code, with per-leg filter results stored.
- Strategies A, B, C as defined, with per-strategy picker instructions.
- Needs-to-hit % everywhere edge is shown.
- Stamps (strategy, spec version, snapshots), nightly backup.
- Dashboard: Today grouped by strategy, Strategies page, per-strategy Performance.
- Tests: leg price caps, hit-rate and cushion filters, minutes filter, role rules per stat,
  strategy combined-price windows, same-game rules for A and B, max legs per player/game for C,
  stamping, backup rotation.

### Phase 2 — Council
Five roles from Section 5, outputs stored and shown per pick.

### Phase 3 — Real quotes and dashboard approvals
Real-quote check (Section 4.6). Approve/Decline on the dashboard after private access is set up.

### Phase 4 — Advanced data
Usage rate and play-type data for the team offense analyst, if a source is available.

---

## 9. Open decisions (defaults chosen; change here)

| Question | Default |
|---|---|
| Payout ceiling | 3.0x |
| Straight moneyline price range | 0.55–0.625 |
| Dashboard access for approvals | Tailscale (pending Toci's choice) |
| Better data (usage rate, play types) | Phase 4; ESPN covers game logs + injuries for free today |
| Do cross-game combos and 6-leg combos work on Polymarket US? | Yes: docs allow 2–50 legs across games; same-game sets allowed but individual sets can be rejected |
| How are combos priced? | Separate markets combined; market makers quote the whole combo by RFQ, so they price correlation themselves. Correlation is only an edge where their quote is too cheap. Phase 3 real-quote check measures it |
| Role-player unders | On hold until Codex confirms how Polymarket US settles a player prop when the player doesn't play (void vs No) |


## Strategy D — role-player unders (fillers), optional anchor
- 3–10 legs; cross-game allowed; payout 1.5x–3x. Default all fillers. Up to two optional anchors only when they move payout toward 1.5x–3x without reducing estimated hit chance by over 10 percentage points. Prefer fewer legs at equal payout.
- Anchor: long-side over from the purple/green leg board, price 0.70–0.90.
- Filler under: No/short side of an X+ prop, cost 1 minus bid, price 0.88–0.97. Under in at least 14/15 and 10/10, line at least L10 max; stat outside the role (C: AST, PTS; G/wing: REB; bench with median minutes below 22: PTS and AST also permitted). Player not on injury report; no starter at their position ruled out; no bench unders at spread 10 or more.
- Filler star over: long side, purple tier, price at least 0.90.
- Maximum three fillers from one team, no duplicate player plus stat; maximum two D picks per day.
- D and D-council are paper until explicitly switched live. Settled count, ROI and Brier are information for every strategy, not gates.
