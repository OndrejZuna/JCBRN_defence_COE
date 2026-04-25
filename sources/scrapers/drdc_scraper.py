"""DRDC scraper — seed-driven.

Defence Research and Development Canada's site returns HTTP/2 stream
errors to unattended clients (CDN protection).  Operator curates
relevant project URLs in ``sources/scrapers/seeds/drdc.csv``.
"""
from __future__ import annotations

from src.paths import SEEDS_DIR
from sources.scrapers import ScrapeResult
from sources.scrapers._seed_driven import scrape_from_seeds

SOURCE_ID = "drdc"
SEED_FILE = SEEDS_DIR / "drdc.csv"


def scrape(ctx, *, http=None) -> ScrapeResult:
    return scrape_from_seeds(ctx, source_id=SOURCE_ID, seed_path=SEED_FILE, http=http)
