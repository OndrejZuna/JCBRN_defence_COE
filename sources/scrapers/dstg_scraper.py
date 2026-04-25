"""DSTG scraper — seed-driven.

Australia's Defence Science and Technology Group has moved/removed its
research-listing landing page (HTTP 404 to the previously canonical
URL).  Until DSTG publishes a stable listing path, operator curates
relevant project URLs in ``sources/scrapers/seeds/dstg.csv``.
"""
from __future__ import annotations

from src.paths import SEEDS_DIR
from sources.scrapers import ScrapeResult
from sources.scrapers._seed_driven import scrape_from_seeds

SOURCE_ID = "dstg"
SEED_FILE = SEEDS_DIR / "dstg.csv"


def scrape(ctx, *, http=None) -> ScrapeResult:
    return scrape_from_seeds(ctx, source_id=SOURCE_ID, seed_path=SEED_FILE, http=http)
