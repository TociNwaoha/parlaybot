# 1. Fixed rules run before any model

**Status:** in use

**Context.** Language models invent players, misread statistics and sound confident either way.

**Decision.** Code checks price, hit rate, minutes, role and injuries first. Models choose only from
legs that passed, and refer to them by ID. Replies are checked against a schema and the rosters.

**Consequence.** A model cannot select a market that does not exist. The rules can still discard
good legs, so every evaluated leg is stored for review.
