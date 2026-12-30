"""Verified public Polymarket US NBA event URL pattern."""
import re


def event_url(slug):
    if not isinstance(slug, str) or not re.fullmatch(r"nba-[a-z0-9-]+", slug):
        return None
    return "https://polymarket.us/sports/nba/" + slug
