"""NATO STO scraper — seed-driven.

The NATO Science & Technology Organization site (sto.nato.int) returns
HTTP 403 to unattended clients (WAF rule).  Operator curates relevant
ATAS/activity URLs in ``sources/scrapers/seeds/nato_sto.csv``; this scraper
fetches each.  Most fetches will land on the WAF challenge body, which
the AI row builder still extracts the seed note from.
"""
from __future__ import annotations

from src.paths import SEEDS_DIR
from sources.scrapers import ScrapeResult
from sources.scrapers._seed_driven import scrape_from_seeds

SOURCE_ID = "nato_sto"
SEED_FILE = SEEDS_DIR / "nato_sto.csv"


def scrape(ctx, *, http=None) -> ScrapeResult:
    return scrape_from_seeds(ctx, source_id=SOURCE_ID, seed_path=SEED_FILE, http=http)
