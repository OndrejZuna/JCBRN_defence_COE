"""rescEU scraper — HTML listing.

rescEU pages live within the EU Civil Protection & Humanitarian Aid
portal under ``/what/civil-protection/``.  We start at the rescEU
landing page and follow sibling capability pages (CBRN stockpile,
medevac, shelter, …).
"""
from __future__ import annotations

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from sources.scrapers import ScrapeResult
from sources.scrapers._html_listing import scrape_html_listing

SOURCE_ID = "resceu"
LISTING_URLS: tuple[str, ...] = (
    "https://civil-protection-humanitarian-aid.ec.europa.eu/what/civil-protection/resceu_en",
    "https://civil-protection-humanitarian-aid.ec.europa.eu/what/civil-protection_en",
)

_DETAIL_HINTS = ("resceu", "civil-protection", "cbrn", "medevac", "stockpile", "shelter")


def _extract_links(html: str, base_url: str):
    soup = BeautifulSoup(html, "lxml")
    seen: set[str] = set()
    base_host = urlparse(base_url).netloc
    for a in soup.select("a[href]"):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        url = urljoin(base_url, href)
        parsed = urlparse(url)
        if parsed.netloc and parsed.netloc != base_host:
            continue
        path_lower = parsed.path.lower()
        if not any(h in path_lower for h in _DETAIL_HINTS):
            continue
        if url in seen or url == base_url:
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
