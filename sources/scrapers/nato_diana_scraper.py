"""NATO DIANA scraper — seed-driven.

DIANA's challenge/cohort site is WAF-protected (HTTP 403 to unattended
clients).  Operator curates relevant challenge URLs in
``sources/scrapers/seeds/nato_diana.csv``.
"""
from __future__ import annotations

from src.paths import SEEDS_DIR
from sources.scrapers import ScrapeResult
from sources.scrapers._seed_driven import scrape_from_seeds

SOURCE_ID = "nato_diana"
SEED_FILE = SEEDS_DIR / "nato_diana.csv"


def scrape(ctx, *, http=None) -> ScrapeResult:
    return scrape_from_seeds(ctx, source_id=SOURCE_ID, seed_path=SEED_FILE, http=http)
