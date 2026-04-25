"""IAEA scraper — seed-driven.

The IAEA Coordinated Research Project listing is paginated and detail
pages are AWS-WAF captcha-gated for unattended clients.  Operator
curates relevant CRP URLs in ``sources/scrapers/seeds/iaea.csv``; this
scraper fetches each.

Many fetches will land on the captcha challenge page rather than the
real CRP detail; the AI row-builder downstream uses the seed ``note``
+ URL slug to recover what it can.
"""
from __future__ import annotations

from src.paths import SEEDS_DIR
from sources.scrapers import ScrapeResult
from sources.scrapers._seed_driven import scrape_from_seeds

SOURCE_ID = "iaea"
SEED_FILE = SEEDS_DIR / "iaea.csv"


def scrape(ctx, *, http=None) -> ScrapeResult:
    return scrape_from_seeds(ctx, source_id=SOURCE_ID, seed_path=SEED_FILE, http=http)
