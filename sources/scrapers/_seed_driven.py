"""Generic seed-driven URL fetcher.

Used by sources whose websites either:
  * 403 / WAF block keyword search (NATO STO, JPEO-CBRND, …),
  * are JS-rendered with no listing API (EDA), or
  * captcha-gate detail pages (IAEA),

so the practical primary input is a hand-curated CSV of URLs the
human operator wants tracked.  Each row in the seed CSV becomes one
record on disk.  Adding URLs is the operator's normal maintenance
loop.

Per-source modules in this directory are thin wrappers that just call
:func:`scrape_from_seeds` with their ``source_id`` and seed path.
Anything that needs source-specific HTML handling should NOT use this
helper — write a dedicated module instead.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

import requests

from src.retry import fetch_with_retry
from sources.scrapers import ScrapeResult
from sources.scrapers._utils import (
    DEFAULT_TIMEOUT_SECONDS,
    extract_og_meta,
    make_session,
    read_seed_csv,
    url_to_filename,
)


def scrape_from_seeds(
    ctx,
    *,
    source_id: str,
    seed_path: Path,
    http: requests.Session | None = None,
) -> ScrapeResult:
    """Fetch every URL listed in ``seed_path`` and dump as JSON.

    Each output JSON contains the seed URL, the operator's note, the
    extracted ``og:*`` / ``<title>`` metadata, and the raw HTTP response
    fields the merger / AI row-builder will need.  No HTML body is
    persisted — callers can re-fetch from the URL if they need it.
    """
    raw_dir = ctx.run_dir / "raw" / source_id
    raw_dir.mkdir(parents=True, exist_ok=True)

    seeds: list[tuple[str, str]] = list(read_seed_csv(seed_path))
    if not seeds:
        ctx.log.info("[%s] no seed URLs in %s — nothing to fetch", source_id, seed_path)
        _write_index(raw_dir, source_id, seed_path, [])
        return ScrapeResult(
            source_id=source_id,
            projects_written=0,
            queries_run=0,
            detail=f"empty seed file: {seed_path.name}",
        )

    sess = http or make_session()
    written: list[dict[str, str]] = []
    skipped: list[dict[str, str | int]] = []

    for url, note in seeds:
        ctx.log.info("[%s] fetching seed url=%s", source_id, url)

        def _fetch(_url: str = url) -> requests.Response:
            r = sess.get(_url, timeout=DEFAULT_TIMEOUT_SECONDS, allow_redirects=True)
            # Only 5xx triggers retry-then-halt.  4xx is treated as a
            # stale-URL maintenance issue (operator updates the seed
            # CSV); we log + skip so one rotted URL doesn't kill the
            # whole pipeline run.
            if r.status_code >= 500:
                r.raise_for_status()
            return r

        resp = fetch_with_retry(
            f"{source_id}[{url}]", _fetch,
            retry_on=(requests.RequestException,),
        )

        if 400 <= resp.status_code < 500:
            ctx.log.warning(
                "[%s] HTTP %d on stale seed URL — skipping (note=%r): %s",
                source_id, resp.status_code, note, url,
            )
            skipped.append(
                {"seed_url": url, "http_status": resp.status_code, "note": note}
            )
            continue

        meta = extract_og_meta(resp.text)
        record = {
            "source_id": source_id,
            "seed_url": url,
            "seed_note": note,
            "fetched_url": resp.url,
            "http_status": resp.status_code,
            "content_type": resp.headers.get("Content-Type", ""),
            "meta": meta,
        }
        out_path = raw_dir / url_to_filename(url)
        out_path.write_text(
            json.dumps(record, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        written.append({"seed_url": url, "out_file": out_path.name})

    _write_index(raw_dir, source_id, seed_path, written, skipped)
    detail = f"{len(written)} URL(s) from {seed_path.name}"
    if skipped:
        detail += f"  ({len(skipped)} skipped on 4xx)"
    return ScrapeResult(
        source_id=source_id,
        projects_written=len(written),
        queries_run=0,
        detail=detail,
    )


def _write_index(
    raw_dir: Path,
    source_id: str,
    seed_path: Path,
    records: Iterable[dict[str, str]],
    skipped: Iterable[dict[str, str | int]] = (),
) -> None:
    (raw_dir / "_index.json").write_text(
        json.dumps(
            {
                "source_id": source_id,
                "seed_file": str(seed_path),
                "records": list(records),
                "skipped_4xx": list(skipped),
            },
            indent=2, ensure_ascii=False,
        ),
        encoding="utf-8",
    )
