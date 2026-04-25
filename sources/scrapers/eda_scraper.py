"""EDA scraper — seed-driven.

EDA's activities-search page is fully JS-rendered, so a listing
crawler can't follow it.  Operator curates activity/project URLs in
``sources/scrapers/seeds/eda.csv``; this scraper fetches each.
"""
from __future__ import annotations

from src.paths import SEEDS_DIR
from sources.scrapers import ScrapeResult
from sources.scrapers._seed_driven import scrape_from_seeds

SOURCE_ID = "eda"
SEED_FILE = SEEDS_DIR / "eda.csv"


def scrape(ctx, *, http=None) -> ScrapeResult:
    return scrape_from_seeds(ctx, source_id=SOURCE_ID, seed_path=SEED_FILE, http=http)
