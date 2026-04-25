"""Shared helpers for scraper modules.

Intentionally small.  Anything that grows beyond ~80 lines or starts
gaining per-source ``if`` branches should move into the source's own
module instead.
"""
from __future__ import annotations

import csv
import hashlib
import re
import unicodedata
from pathlib import Path
from typing import Iterator
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

DEFAULT_TIMEOUT_SECONDS = 20
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (compatible; JCBRN-COE-CBRN-DB/0.1; "
    "+https://example.invalid/cbrn-research)"
)


def make_session(user_agent: str = DEFAULT_USER_AGENT) -> requests.Session:
    """A requests.Session with a polite UA and JSON+HTML Accept."""
    s = requests.Session()
    s.headers.update(
        {
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "en;q=0.9",
        }
    )
    return s


# ── Seed CSV reader ──────────────────────────────────────────────────
def read_seed_csv(path: Path) -> Iterator[tuple[str, str]]:
    """Yield ``(url, note)`` from a seed CSV, skipping comments and blanks.

    Seed CSVs use a 2-column ``url,note`` schema with a ``#``-prefixed
    comment convention.  The header row is recognised and skipped.
    """
    if not path.exists():
        return
    with path.open(encoding="utf-8") as fp:
        reader = csv.reader(fp)
        for row in reader:
            if not row:
                continue
            first = row[0].strip()
            if not first or first.startswith("#"):
                continue
            if first.lower() == "url":
                # Header row.
                continue
            url = first
            note = row[1].strip() if len(row) > 1 else ""
            yield url, note


# ── HTML metadata extractor ──────────────────────────────────────────
def extract_og_meta(html: str) -> dict[str, str]:
    """Pull ``<meta property="og:*">``, ``<title>``, and a couple of dates.

    Returns only keys that actually had content, so callers can
    cheaply truthy-test.  Works on partial / malformed HTML.
    """
    soup = BeautifulSoup(html, "lxml")
    out: dict[str, str] = {}

    title_tag = soup.find("title")
    if title_tag and title_tag.text:
        out["title"] = title_tag.text.strip()

    # Open Graph (most institutional sites set these).
    for meta in soup.find_all("meta", attrs={"property": True}):
        prop = (meta.get("property") or "").strip().lower()
        content = (meta.get("content") or "").strip()
        if prop.startswith("og:") and content:
            out[prop] = content

    # Twitter / Dublin Core / generic <meta name="…">.
    for meta in soup.find_all("meta", attrs={"name": True}):
        name = (meta.get("name") or "").strip().lower()
        content = (meta.get("content") or "").strip()
        if not content:
            continue
        if name in {"description", "author", "keywords"}:
            out.setdefault(name, content)
        elif name in {"dc.date", "dcterms.created", "dcterms.modified"}:
            out.setdefault(name, content)
        elif name == "article:published_time":
            out.setdefault(name, content)

    # Schema.org JSON-LD `datePublished` / `dateModified`, best-effort.
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        text = (script.string or "").strip()
        if not text:
            continue
        for key in ("datePublished", "dateModified"):
            m = re.search(rf'"{key}"\s*:\s*"([^"]+)"', text)
            if m:
                out.setdefault(key, m.group(1))

    return out


# ── URL → filesystem-safe filename ───────────────────────────────────
_SLUG_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def url_to_filename(url: str, *, ext: str = ".json", maxlen: int = 80) -> str:
    """Deterministic, readable, collision-resistant filename for a URL."""
    parsed = urlparse(url)
    last = parsed.path.rstrip("/").rsplit("/", 1)[-1] or parsed.netloc
    slug = unicodedata.normalize("NFKD", last).encode("ascii", "ignore").decode()
    slug = _SLUG_RE.sub("-", slug).strip("-").lower() or "page"
    if len(slug) > maxlen:
        slug = slug[:maxlen].rstrip("-")
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:8]
    return f"{slug}_{digest}{ext}"
