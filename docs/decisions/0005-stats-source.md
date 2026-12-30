# 5. Do not depend on a BALLDONTLIE key

**Status:** decided; replacement being studied

**Context.** The purple test needs player history. A BALLDONTLIE client was written for it and
tested only against mocked responses.

**Decision.** The owner chose not to use a BALLDONTLIE key. Polymarket already supplies the games and
lines, so a replacement based on its data is being studied.

**Consequence.** `stats_feed.py` stays in the repository but is unused, and the purple test cannot
start until its data source is replaced.
