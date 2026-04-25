"""OPCW scraper — HTML listing.

Parses the OPCW research/programmes listing pages and follows links to
project detail pages.  Selectors target ``<a>`` tags within the main
content region whose href points into the OPCW programme namespace.

Operator note: validate the link count after the first run; if zero,
the OPCW site has redesigned its listing markup and the selector
needs an update.
"""
from __future__ import annotations

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from sources.scrapers import ScrapeResult
from sources.scrapers._html_listing import scrape_html_listing

SOURCE_ID = "opcw"
LISTING_URLS: tuple[str, ...] = (
    "https://www.opcw.org/our-work/preventing-re-emergence-chemical-weapons",
    "https://www.opcw.org/our-work",
)

# Detail URLs we care about live under one of these path prefixes.
# (Audit 2026-04-23: /our-work/research-and-technology returned 404; the
# live landing surfaces content under /resources/, /chemical-weapons-
# convention/, /media-centre/featured-topics/, and the per-programme
# /our-work/ subpages.)
_DETAIL_PREFIXES = (
    "/our-work/",
    "/resources/capacity-building/",
    "/resources/assistance-and-protection/",
    "/resources/declarations/",
    "/chemical-weapons-convention/",
    "/media-centre/featured-topics/",
)


def _extract_links(html: str, base_url: str):
    soup = BeautifulSoup(html, "lxml")
    seen: set[str] = set()
    base_host = urlparse(base_url).netloc
    for a in soup.select("main a[href], article a[href], .content a[href]"):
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
        seen.add(url)
        text = a.get_text(strip=True)[:200]
        yield url, text


def scrape(ctx, *, http=None) -> ScrapeResult:
    return scrape_html_listing(
        ctx,
        source_id=SOURCE_ID,
        listing_urls=LISTING_URLS,
        link_extractor=_extract_links,
        http=http,
    )
