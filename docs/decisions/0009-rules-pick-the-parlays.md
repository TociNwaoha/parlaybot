# 9. Rules pick the parlays, not a model

**Status:** decided December 31, 2026

**Context.** Strategies A and C had not made a pick since December 2, and B never made one. The cause was in the
code, not in the strategy documents. The model was shown each leg's price and gave it back as its own estimate on all
157 single-picker parlays since November 22, while the price check asks for an estimate well above the price. B's
candidates were always filtered out first. The picker also stopped at its first step whenever ESPN refused the server.

**Decision.** Keep Toci's rules and replace the choosing step with plain code (`pick_engine.py`). It reads Polymarket's
public pages and the saved injury list, applies the rules, works out a chance, reads what each leg really costs, and
tries every combination a strategy allows. Every pick is practice: the state `PRACTICE` cannot be approved or bought.
The model code stays in the repository but nothing starts it.

**Consequence.** Picks cost nothing to make, so there is a button that makes more. The same inputs always give the same
picks, and the whole thing can be run on past days. Because the market's price is most of the chance, the page usually
shows a small expected loss, which is the honest number. A strategy goes live only when Toci says so.
