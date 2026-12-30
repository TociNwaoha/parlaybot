# 2. Paper by default, with a person approving each pick

**Status:** in use

**Context.** The system has not shown an edge, and an automated mistake with real money cannot be undone.

**Decision.** `LIVE_TRADING` defaults to false. The bot's picks need approval in Telegram from an
allowlisted user. Only strategy A can go live. Unclear exchange responses are never retried.

**Consequence.** No real-money bet has been placed. Paper fills use the product of the leg prices,
which is usually cheaper than a real combo quote, so paper results lean optimistic.
