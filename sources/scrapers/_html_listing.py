"""Generic HTML-listing scraper driver.

Per-site modules supply:
  * ``source_id``
  * ``listing_urls``  — one or more index pages to fetch
  * ``link_extractor(html, base_url) -> Iterable[(detail_url, note)]``
    — site-specific bs4 logic for pulling project/program links

The driver handles the rest:
  * polite session, retry-then-halt on 5xx, 4xx-soft-fail (per
    ``_seed_driven`` precedent, so one rotted detail link doesn't
    nuke the whole run)
  * deduplication of detail URLs across listing pages
  * ``extract_og_meta`` per detail page
  * one JSON file per detail + an ``_index.json`` audit

A site-specific module that needs to do anything beyond "fetch
listings → follow links → grab og meta" should NOT use this helper —
write a dedicated scraper instead, same rationale as ``_seed_driven``.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Iterable

import requests

from src.retry import fetch_with_retry
from sources.scrapers import ScrapeResult
from sources.scrapers._utils import (
    DEFAULT_TIMEOUT_SECONDS,
    extract_og_meta,
    make_session,
    url_to_filename,
)

LinkExtractor = Callable[[str, str], Iterable[tuple[str, str]]]


def scrape_html_listing(
    ctx,
    *,
    source_id: str,
    listing_urls: tuple[str, ...],
    link_extractor: LinkExtractor,
    http: requests.Session | None = None,
) -> ScrapeResult:
    """Fetch each listing, follow extracted detail links, dump JSON."""
    raw_dir = ctx.run_dir / "raw" / source_id
    raw_dir.mkdir(parents=True, exist_ok=True)

    sess = http or make_session()
    written: list[dict[str, str]] = []
    skipped: list[dict[str, str | int]] = []
    listing_audit: list[dict[str, str | int]] = []
    seen_detail: set[str] = set()

    for listing_url in listing_urls:
        ctx.log.info("[%s] fetching listing url=%s", source_id, listing_url)
        listing_resp = _get(sess, source_id, listing_url)
        if listing_resp is None or 400 <= listing_resp.status_code < 500:
            status = listing_resp.status_code if listing_resp is not None else 0
            ctx.log.warning(
                "[%s] listing unreachable (HTTP %d) — skipping: %s",
                source_id, status, listing_url,
            )
            listing_audit.append(
                {"listing_url": listing_url, "http_status": status, "links_found": 0}
            )
            continue

        try:
            extracted = list(link_extractor(listing_resp.text, listing_url))
        except Exception as exc:  # parser bug shouldn't kill the run
            ctx.log.exception(
                "[%s] link_extractor failed on %s: %s", source_id, listing_url, exc,
            )
            extracted = []

        listing_audit.append(
            {"listing_url": listing_url, "http_status": listing_resp.status_code,
             "links_found": len(extracted)}
        )

        for detail_url, note in extracted:
            if detail_url in seen_detail:
                continue
            seen_detail.add(detail_url)

            ctx.log.info("[%s] fetching detail url=%s", source_id, detail_url)
            detail_resp = _get(sess, source_id, detail_url)
            if detail_resp is None:
                # 5xx exhausted retries — driver re-raises via fetch_with_retry,
                # so this branch is only hit on a programming error.  Treated
                # as soft-fail to be conservative.
                skipped.append({"detail_url": detail_url, "http_status": 0, "note": note})
                continue
            if 400 <= detail_resp.status_code < 500:
                ctx.log.warning(
                    "[%s] HTTP %d on detail page — skipping (note=%r): %s",
                    source_id, detail_resp.status_code, note, detail_url,
                )
                skipped.append(
                    {"detail_url": detail_url, "http_status": detail_resp.status_code,
                     "note": note}
                )
                continue

            meta = extract_og_meta(detail_resp.text)
            record = {
                "source_id": source_id,
                "listing_note": note,
                "detail_url": detail_url,
                "fetched_url": detail_resp.url,
                "http_status": detail_resp.status_code,
                "content_type": detail_resp.headers.get("Content-Type", ""),
                "meta": meta,
            }
            out_path = raw_dir / url_to_filename(detail_url)
            out_path.write_text(
                json.dumps(record, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            written.append({"detail_url": detail_url, "out_file": out_path.name})

    _write_index(raw_dir, source_id, listing_urls, listing_audit, written, skipped)
    detail = f"{len(written)} detail page(s) from {len(listing_urls)} listing(s)"
    if skipped:
        detail += f"  ({len(skipped)} skipped on 4xx)"
    return ScrapeResult(
        source_id=source_id,
        projects_written=len(written),
        queries_run=len(listing_urls),
        detail=detail,
    )


def _get(
    sess: requests.Session, source_id: str, url: str,
) -> requests.Response | None:
    """GET with retry-then-halt on 5xx / network; return response otherwise."""
    def _fetch(_url: str = url) -> requests.Response:
        r = sess.get(_url, timeout=DEFAULT_TIMEOUT_SECONDS, allow_redirects=True)
        if r.status_code >= 500:
            r.raise_for_status()
        return r

    return fetch_with_retry(
        f"{source_id}[{url}]", _fetch,
        retry_on=(requests.RequestException,),
    )


def _write_index(
    raw_dir: Path,
    source_id: str,
    listing_urls: tuple[str, ...],
    listing_audit: Iterable[dict],
    records: Iterable[dict],
    skipped: Iterable[dict],
) -> None:
    (raw_dir / "_index.json").write_text(
        json.dumps(
            {
                "source_id": source_id,
                "listing_urls": list(listing_urls),
                "listings": list(listing_audit),
                "records": list(records),
                "skipped_4xx": list(skipped),
            },
            indent=2, ensure_ascii=False,
        ),
        encoding="utf-8",
    )
