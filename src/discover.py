"""Source-layer Tavily discovery.

Third source tier (alongside the 18 structured scrapers and the
drop-folder ingester).  Reads a small, operator-curated list of CBRN
search queries from ``sources/tavily_api/queries.csv``, runs each one
through Tavily ``/search``, and writes each result as a raw record
under ``raw_data/raw/tavily/<id>.json`` so the merger picks them up
alongside scraper output.

Per-query failures (Tavily soft miss, key missing, quota hit) are
logged and skipped — discovery never halts the run.
"""
from __future__ import annotations

import csv
import hashlib
import json
from dataclasses import dataclass
from typing import Any

from sources.tavily_api.tavily import TavilyKeyMissing, search as tavily_search
from src.budget import TAVILY_QUERIES_CAP_PER_RUN
from src.paths import REPO_ROOT

QUERIES_CSV = REPO_ROOT / "sources" / "tavily_api" / "queries.csv"
MAX_RESULTS_PER_QUERY = 5
SEARCH_DEPTH = "basic"
SOURCE_ID = "tavily"


@dataclass
class DiscoverResult:
    queries_in: int = 0
    queries_run: int = 0
    records_written: int = 0
    skipped_quota: int = 0
    detail: str = ""


def discover_run(ctx) -> DiscoverResult:
    out_root = ctx.run_dir / "raw" / SOURCE_ID
    out_root.mkdir(parents=True, exist_ok=True)

    queries = _load_queries()
    result = DiscoverResult(queries_in=len(queries))
    if not queries:
        result.detail = f"no queries in {QUERIES_CSV.name}"
        return result

    seen_urls: set[str] = set()
    for query in queries:
        if ctx.budget.tavily_queries >= TAVILY_QUERIES_CAP_PER_RUN:
            result.skipped_quota += 1
            continue

        try:
            resp = tavily_search(
                ctx, query,
                max_results=MAX_RESULTS_PER_QUERY,
                search_depth=SEARCH_DEPTH,
            )
        except TavilyKeyMissing as exc:
            ctx.log.warning("[discover] %s — skipping remaining queries", exc)
            result.detail = f"TAVILY_API_KEY missing: {exc}"
            return result

        result.queries_run += 1
        if not resp:
            continue

        for r in resp.get("results") or []:
            url = (r.get("url") or "").strip()
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)

            record: dict[str, Any] = {
                "source_id": SOURCE_ID,
                "tavily_query": query,
                "title": (r.get("title") or "").strip(),
                "fetched_url": url,
                "content": (r.get("content") or "")[:1000],
            }
            score = r.get("score")
            if isinstance(score, (int, float)):
                record["tavily_score"] = float(score)

            slug = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
            (out_root / f"{slug}.json").write_text(
                json.dumps(record, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            result.records_written += 1

    bs = ctx.budget.summary()
    parts = [
        f"{result.records_written} record(s) from {result.queries_run}/{result.queries_in} query/queries",
        f"Tavily {bs['tavily_queries']}/{bs['tavily_cap']}",
    ]
    if result.skipped_quota:
        parts.append(f"{result.skipped_quota} skipped (quota)")
    result.detail = "(" + "; ".join(parts) + ")"
    return result


def _load_queries() -> list[str]:
    if not QUERIES_CSV.exists():
        return []
    out: list[str] = []
    with QUERIES_CSV.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            q = (row.get("query") or "").strip()
            if q and not q.startswith("#"):
                out.append(q)
    return out
