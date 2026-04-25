"""AMED scraper — HTML listing.

Japan's AMED publishes English-language programme pages under
``/en/program/``.  We target those tile/link grids; per-programme
detail pages provide og:title and og:description that the AI row
builder can normalise downstream.
"""
from __future__ import annotations

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from sources.scrapers import ScrapeResult
from sources.scrapers._html_listing import scrape_html_listing

SOURCE_ID = "amed"
LISTING_URLS: tuple[str, ...] = (
    "https://www.amed.go.jp/en/program/",
    "https://www.amed.go.jp/en/program/list/",
)

_DETAIL_PREFIX = "/en/program/"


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
        if not parsed.path.startswith(_DETAIL_PREFIX):
            continue
        # Listing roots themselves are not detail pages.
        if parsed.path.rstrip("/") in {_DETAIL_PREFIX.rstrip("/"),
                                       _DETAIL_PREFIX + "list"}:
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
