# 6. Stop Hit count v1 after its historical test

**Status:** decided December 30, 2026

**Context.** Hit count v1 needs only Polymarket data. Its rules set a stop condition in advance: an edge
of zero or below in the held-out period, after the 0.11 fee.

**Decision.** The held-out edge was -0.4 cents, with a 95% range of -2.1 to +1.3, so the paper test was
not started. The rules were not adjusted and retested on the same games.

**Consequence.** The code and results stay in the repository as a negative result. A new idea needs new
rules, written in advance and tested on games that have not been used yet. See
[the study](../research/hit-count-v1.md).
