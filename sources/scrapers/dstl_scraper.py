"""DSTL scraper — HTML listing.

DSTL publishes via gov.uk: news, publications, and case studies are
all under ``/government/{news,publications,case-studies}`` filtered to
the DSTL organisation slug.  We start at those filtered listings.
"""
from __future__ import annotations

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from sources.scrapers import ScrapeResult
from sources.scrapers._html_listing import scrape_html_listing

SOURCE_ID = "dstl"
_ORG = "defence-science-and-technology-laboratory"
LISTING_URLS: tuple[str, ...] = (
    f"https://www.gov.uk/search/news-and-communications?organisations%5B%5D={_ORG}",
    f"https://www.gov.uk/search/research-and-statistics?organisations%5B%5D={_ORG}",
)

_DETAIL_PREFIXES = ("/government/news/", "/government/publications/",
                    "/government/case-studies/", "/government/speeches/")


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
