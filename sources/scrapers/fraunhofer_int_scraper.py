"""Fraunhofer INT scraper — seed-driven.

``int.fraunhofer.de`` 308-redirects to ``fkie.fraunhofer.de`` (a
different Fraunhofer institute) so a listing crawler can't reliably
land on INT content.  Operator curates relevant INT project URLs in
``sources/scrapers/seeds/fraunhofer_int.csv``.
"""
from __future__ import annotations

from src.paths import SEEDS_DIR
from sources.scrapers import ScrapeResult
from sources.scrapers._seed_driven import scrape_from_seeds

SOURCE_ID = "fraunhofer_int"
SEED_FILE = SEEDS_DIR / "fraunhofer_int.csv"


def scrape(ctx, *, http=None) -> ScrapeResult:
    return scrape_from_seeds(ctx, source_id=SOURCE_ID, seed_path=SEED_FILE, http=http)
