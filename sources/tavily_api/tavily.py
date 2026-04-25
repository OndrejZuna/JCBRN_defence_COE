"""Tavily search backplane wrapper.

Thin client over the Tavily ``/search`` JSON endpoint.  Uses raw
``requests`` rather than ``tavily-python`` so the call gets the same
retry-then-halt + budget-debit treatment as the rest of the pipeline.

Per spec, Tavily is the OSINT search backplane; the API key lives in
``TAVILY_API_KEY``.  Each successful search debits one query from
:class:`src.budget.BudgetLedger`.

A 4xx response (bad query, quota tier, etc.) is treated as a soft
miss — caller gets ``None`` and continues.  5xx / network exhaustion
raises :class:`src.retry.SourceFetchError` like every other fetcher.
"""
from __future__ import annotations

import os
from typing import Any

import requests

from src.retry import fetch_with_retry
from sources.scrapers._utils import DEFAULT_TIMEOUT_SECONDS

TAVILY_URL = "https://api.tavily.com/search"


class TavilyKeyMissing(RuntimeError):
    """Raised when TAVILY_API_KEY isn't set in the environment."""


def search(
    ctx,
    query: str,
    *,
    max_results: int = 5,
    search_depth: str = "basic",
    http: requests.Session | None = None,
) -> dict[str, Any] | None:
    """Run a Tavily search; debit one query against ``ctx.budget``.

    Returns the parsed JSON response, or ``None`` on a 4xx soft miss.
    """
    api_key = os.environ.get("TAVILY_API_KEY", "").strip()
    if not api_key:
        raise TavilyKeyMissing("TAVILY_API_KEY is not set")

    sess = http or requests.Session()
    payload = {
        "api_key": api_key,
        "query": query,
        "max_results": max_results,
        "search_depth": search_depth,
    }

    def _post() -> requests.Response:
        r = sess.post(TAVILY_URL, json=payload, timeout=DEFAULT_TIMEOUT_SECONDS)
        if r.status_code >= 500:
            r.raise_for_status()
        return r

    resp = fetch_with_retry(
        f"tavily[{query[:60]}]", _post,
        retry_on=(requests.RequestException,),
    )

    # Budget debit happens regardless of 4xx vs 200 — Tavily counts
    # rate-limited / refused queries against the operator's tier the
    # same way they count successful ones.
    for warning in ctx.budget.record_tavily():
        ctx.log.warning(warning)

    if 400 <= resp.status_code < 500:
        ctx.log.warning(
            "[tavily] HTTP %d on query=%r — soft miss",
            resp.status_code, query[:80],
        )
        return None

    try:
        return resp.json()
    except ValueError:
        ctx.log.warning("[tavily] non-JSON response on query=%r", query[:80])
        return None
