"""BARDA scraper — HTML listing.

BARDA's portfolio is published on medicalcountermeasures.gov as a
list of programs/products.  We follow links into the BARDA-prefixed
detail namespace.
"""
from __future__ import annotations

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from sources.scrapers import ScrapeResult
from sources.scrapers._html_listing import scrape_html_listing

SOURCE_ID = "barda"
LISTING_URLS: tuple[str, ...] = (
    "https://medicalcountermeasures.gov/barda/",
    "https://medicalcountermeasures.gov/barda/cbrn/",
)

_DETAIL_PREFIX = "/barda/"


def _extract_links(html: str, base_url: str):
    soup = BeautifulSoup(html, "lxml")
    seen: set[str] = set()
    base_host = urlparse(base_url).netloc
    listing_paths = {urlparse(u).path.rstrip("/") for u in LISTING_URLS}
    for a in soup.select("a[href]"):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        url = urljoin(base_url, href)
        parsed = urlparse(url)
        if parsed.netloc and parsed.netloc != base_host:
            continue
        if not parsed.path.startswith(_DETAIL_PREFIX):
            continue
        if parsed.path.rstrip("/") in listing_paths:
            continue
        if url in seen:
            continue
        seen.add(url)
        yield url, a.get_text(strip=True)[:200]


def scrape(ctx, *, http=None) -> ScrapeResult:
    return scrape_html_listing(
        ctx,
        source_id=SOURCE_ID,
        listing_urls=LISTING_URLS,
        link_extractor=_extract_links,
        http=http,
    )
