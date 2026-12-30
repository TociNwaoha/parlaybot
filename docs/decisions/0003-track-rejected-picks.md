# 3. Settle rejected picks too

**Status:** in use

**Context.** The pricer rejects most proposals. Scoring only approved picks would leave almost no
data and would hide whether the gate is right.

**Decision.** Rejected, declined, expired and watchlist picks are stored with their inputs and
settled from exchange results. They stay labelled and separate from fills.

**Consequence.** There are 177 decided picks to study, at 102 won and 75 lost, although almost none
were approved. At the product of leg prices they return about -1.5% after API fees.
