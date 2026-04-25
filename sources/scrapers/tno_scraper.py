"""TNO scraper — HTML listing.

TNO's English site groups work under four top-level hubs at
``/en/{safe,healthy,sustainable,digital}/``.  CBRN-relevant content
sits primarily under ``/en/safe/`` (defence & security, public safety,
pandemic preparedness) with adjacent material under ``/en/healthy/``.

(Audit 2026-04-23: the old ``/en/safe-secure-society/`` and
``/en/sustainable/safe-resilient-society/`` paths returned 404; the
post-redesign IA uses single-segment hub paths.)
"""
from __future__ import annotations

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from sources.scrapers import ScrapeResult
from sources.scrapers._html_listing import scrape_html_listing

SOURCE_ID = "tno"
LISTING_URLS: tuple[str, ...] = (
    "https://www.tno.nl/en/safe/",
    "https://www.tno.nl/en/healthy/",
)

_DETAIL_PREFIXES = (
    "/en/safe/",
    "/en/healthy/",
)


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
        if not any(parsed.path.startswith(p) for p in _DETAIL_PREFIXES):
            continue
        if url in seen or url == base_url:
            continue
        # Skip the listing roots themselves.
        if parsed.path.rstrip("/") in {p.rstrip("/") for p in _DETAIL_PREFIXES}:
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
