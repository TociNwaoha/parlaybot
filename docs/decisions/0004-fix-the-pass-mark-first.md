# 4. Fix the pass mark before collecting data

**Status:** built, not started

**Context.** Purple props looked good on 101 saved props. A sample that small, found by looking
through many groups, can be luck.

**Decision.** `purple_test.py` states its pass mark in code. After 200 settled purple props, the 95%
range from resampling whole games must be entirely above zero. A hash of the rule files and settings
is locked at the start, and recording stops if it changes. The decision is made once.

**Consequence.** The files listed in `HASHED_FILES` in `purple_rules.py` cannot change during a test.
The test has no results, because it has not been started.
