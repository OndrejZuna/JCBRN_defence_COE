"""Source scrapers — one submodule per origin.

Each scraper exposes a single callable::

    def scrape(ctx: RunContext, *, http: requests.Session | None = None) -> ScrapeResult

The orchestrator iterates a registry (see :data:`REGISTRY` below) so
adding a source means writing a new submodule and adding one line here.

The ``ctx`` argument is the live :class:`src.pipeline.RunContext`,
giving the scraper:
  * ``ctx.run_dir``  — write raw JSON under ``run_dir/raw/<source_id>/``
  * ``ctx.log``      — structured logger
  * ``ctx.budget``   — record any quota debits (Tavily etc.)
  * ``ctx.only_sources`` / ``ctx.skip_sources`` — allow/deny lists
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ScrapeResult:
    source_id: str
    projects_written: int
    queries_run: int
    detail: str = ""


# Registry of (source_id, "module:callable") pairs.  The orchestrator
# imports each entry lazily, so a broken scraper never breaks startup.
#
# Two-tier source model:
#   * Live-scrape — site exposes a usable JSON or HTML listing we can
#     follow unattended.
#   * Seed-driven — site WAF-blocks, redirects to unrelated content, or
#     has moved its listing path.  Operator curates URLs in
#     ``sources/scrapers/seeds/<source_id>.csv``; an empty seed file is a
#     valid configuration state and yields a zero-record run, not a
#     SourceFetchError.
#
# Per spec: DTRA is intentionally excluded from both tiers.
REGISTRY: tuple[tuple[str, str], ...] = (
    # ── Live-scrape: JSON-API ────────────────────────────────────────
    ("cordis", "sources.scrapers.cordis_scraper:scrape"),

    # ── Live-scrape: HTML listing ────────────────────────────────────
    ("opcw",   "sources.scrapers.opcw_scraper:scrape"),
    ("amed",   "sources.scrapers.amed_scraper:scrape"),
    ("tno",    "sources.scrapers.tno_scraper:scrape"),
    ("resceu", "sources.scrapers.resceu_scraper:scrape"),
    ("barda",  "sources.scrapers.barda_scraper:scrape"),
    ("dstl",   "sources.scrapers.dstl_scraper:scrape"),
    ("arpa_h", "sources.scrapers.arpa_h_scraper:scrape"),
    ("dga",    "sources.scrapers.dga_scraper:scrape"),

    # ── Seed-driven URL fetchers ─────────────────────────────────────
    ("darpa",          "sources.scrapers.darpa_scraper:scrape"),
    ("iaea",           "sources.scrapers.iaea_scraper:scrape"),
    ("eda",            "sources.scrapers.eda_scraper:scrape"),
    ("nato_sto",       "sources.scrapers.nato_sto_scraper:scrape"),
    ("nato_diana",     "sources.scrapers.nato_diana_scraper:scrape"),
    ("jpeo_cbrnd",     "sources.scrapers.jpeo_cbrnd_scraper:scrape"),
    ("fraunhofer_int", "sources.scrapers.fraunhofer_int_scraper:scrape"),
    ("drdc",           "sources.scrapers.drdc_scraper:scrape"),
    ("dstg",           "sources.scrapers.dstg_scraper:scrape"),
)
