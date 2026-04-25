"""DARPA scraper — seed-driven.

DARPA's program listing at ``darpa.mil/research/programs`` is a heavy
JS-rendered tile grid; the keyword-search path also misses programs
named obliquely (PALS, BTO, etc.).  Operator curates URLs of CBRN-
relevant programs in ``sources/scrapers/seeds/darpa.csv``; this scraper
fetches each.
"""
from __future__ import annotations

from src.paths import SEEDS_DIR
from sources.scrapers import ScrapeResult
from sources.scrapers._seed_driven import scrape_from_seeds

SOURCE_ID = "darpa"
SEED_FILE = SEEDS_DIR / "darpa.csv"


def scrape(ctx, *, http=None) -> ScrapeResult:
    return scrape_from_seeds(ctx, source_id=SOURCE_ID, seed_path=SEED_FILE, http=http)
