# 5. Do not depend on a BALLDONTLIE key

**Status:** decided; the original purple test has no replacement source. [Light purple](0007-light-purple-paper-test.md) is a separate strategy that avoids the need for one

**Context.** The purple test needs player history. A BALLDONTLIE client was written for it and
tested only against mocked responses.

**Decision.** The owner chose not to use a BALLDONTLIE key. Polymarket already supplies the games and
lines, so a replacement based on its data was studied.

**Consequence.** Polymarket data alone [cannot run the purple rules](../research/polymarket-only-study.md),
because it has no minutes, positions or injury reports. `stats_feed.py` stays in the repository but is unused, and the purple test cannot
start until its data source is replaced.

**Update, December 31, 2026.** Asked again for player pages, the owner chose to stay with free Polymarket data.
`player_history.py` therefore gives this season only, as ranges, with no minutes and no earlier seasons.
