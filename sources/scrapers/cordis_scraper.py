"""CORDIS scraper — via the OpenAIRE projects search API.

Why OpenAIRE?  CORDIS itself only ships HTML or whole-dataset JSON
dumps; OpenAIRE indexes every CORDIS project (FP7, H2020, Horizon
Europe, …) and exposes them through a stable JSON search endpoint at
``api.openaire.eu``.  We post-filter to EC-funded projects so we don't
accidentally include non-CORDIS funders that OpenAIRE also indexes
(e.g., the Norwegian Research Council).

Per project memory ("never broad CBRN sweeps") the query set is
deliberately narrow and named.  Edit :data:`QUERIES` to extend.

Output: ``raw_data/raw/cordis/<project_code>.json`` per
project, plus a ``_index.json`` listing every project this run saw
(with its triggering query, for audit).
"""
from __future__ import annotations

import json
from typing import Any

import requests

from src.retry import fetch_with_retry
from sources.scrapers import ScrapeResult


SOURCE_ID = "cordis"
OPENAIRE_URL = "https://api.openaire.eu/search/projects"
USER_AGENT = "JCBRN-COE-CBRN-DB/0.1 (research; openaire-cordis)"
PAGE_TIMEOUT_SECONDS = 20

# Narrow named queries — keep this list small and intentional.
QUERIES: tuple[str, ...] = (
    "CBRN defence",
    "chemical biological radiological nuclear",
    "biosecurity preparedness",
    "medical countermeasures CBRN",
    "rescEU CBRN",
)

DEFAULT_PAGE_SIZE = 50  # OpenAIRE default cap is 50/page on free tier.


def scrape(ctx, *, http: requests.Session | None = None) -> ScrapeResult:
    """CORDIS via OpenAIRE.  Writes raw JSON per project."""
    raw_dir = ctx.run_dir / "raw" / SOURCE_ID
    raw_dir.mkdir(parents=True, exist_ok=True)

    sess = http or requests.Session()
    sess.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})

    seen: dict[str, str] = {}  # project_code -> first triggering query
    queries_run = 0

    for q in QUERIES:
        queries_run += 1
        ctx.log.info("[cordis] query=%r", q)

        def _fetch(_q: str = q) -> dict[str, Any]:
            r = sess.get(
                OPENAIRE_URL,
                params={"keywords": _q, "format": "json", "size": DEFAULT_PAGE_SIZE},
                timeout=PAGE_TIMEOUT_SECONDS,
            )
            r.raise_for_status()
            return r.json()

        payload = fetch_with_retry(
            f"cordis[{q}]", _fetch,
            retry_on=(requests.RequestException,),
        )

        for project in _walk_projects(payload):
            code = _extract_code(project)
            if not code or code in seen:
                continue
            if not _is_ec_funded(project):
                continue
            seen[code] = q
            (raw_dir / f"{code}.json").write_text(
                json.dumps(project, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

    # Audit index: which query first surfaced each project.
    (raw_dir / "_index.json").write_text(
        json.dumps(
            {
                "source_id": SOURCE_ID,
                "queries": list(QUERIES),
                "projects": [
                    {"code": code, "first_seen_in_query": query}
                    for code, query in sorted(seen.items())
                ],
            },
            indent=2, ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    return ScrapeResult(
        source_id=SOURCE_ID,
        projects_written=len(seen),
        queries_run=queries_run,
        detail=f"{len(seen)} EC-funded CORDIS projects across {queries_run} queries",
    )


# ── OpenAIRE response navigation ─────────────────────────────────────
def _walk_projects(payload: dict[str, Any]):
    """Yield each ``oaf:project`` dict from an OpenAIRE search response."""
    results = (
        payload.get("response", {})
               .get("results", {}) or {}
    )
    if not results:
        return
    raw = results.get("result", [])
    # OpenAIRE collapses single-item lists.
    if isinstance(raw, dict):
        raw = [raw]
    for entry in raw:
        try:
            yield entry["metadata"]["oaf:entity"]["oaf:project"]
        except (KeyError, TypeError):
            continue


def _extract_code(project: dict[str, Any]) -> str | None:
    code = project.get("code")
    if isinstance(code, dict):
        code = code.get("$")
    return str(code) if code else None


def _is_ec_funded(project: dict[str, Any]) -> bool:
    """True iff the project's funder is the European Commission."""
    tree = project.get("fundingtree")
    if isinstance(tree, list):
        candidates = tree
    elif isinstance(tree, dict):
        candidates = [tree]
    else:
        return False
    for branch in candidates:
        funder = (branch or {}).get("funder") or {}
        shortname = funder.get("shortname")
        if isinstance(shortname, dict):
            shortname = shortname.get("$")
        if shortname in {"EC", "FP7", "H2020"}:
            return True
    return False
