"""JPEO-CBRND scraper — seed-driven.

The Joint Program Executive Office for CBRN Defense site is
WAF-protected (HTTP 403 to unattended clients).  Operator curates
relevant joint-project URLs in ``sources/scrapers/seeds/jpeo_cbrnd.csv``.
"""
from __future__ import annotations

from src.paths import SEEDS_DIR
from sources.scrapers import ScrapeResult
from sources.scrapers._seed_driven import scrape_from_seeds

SOURCE_ID = "jpeo_cbrnd"
SEED_FILE = SEEDS_DIR / "jpeo_cbrnd.csv"


def scrape(ctx, *, http=None) -> ScrapeResult:
    return scrape_from_seeds(ctx, source_id=SOURCE_ID, seed_path=SEED_FILE, http=http)
