"""Pipeline orchestration spine.

Wires the run-id allocator, flat staging directory, budget ledger, and
retry-then-halt machinery into a single ``run()`` entry point.

Top-level shape of one run::

    Pre-flight        ── gate: refuse to spend if any check fails
    Allocate run-id   ── YYYYMMDD_HHMM (with collision suffix)
    Wipe + init dirs  ── raw_data/{raw,ingested,merged,rows,reports}/
    Init log file     ── raw_data/run.log (also -> stderr)
    Init budget       ── BudgetLedger($10 AI, 1000 Tavily caps)
    Source layer      ── scrape       ── 18 structured scrapers
                        discover     ── Tavily OSINT search
                        ingest_drop  ── operator XLSX drop folder
    Pipeline stages   ── merge → synth → factcheck → safety_gate → write
    Summary           ── run-id, durations, budget snapshot, status
"""
from __future__ import annotations

import json
import logging
import shutil
import sys
import time
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path

from rich.console import Console
from rich.table import Table

from src import __version__
from src.budget import BudgetLedger
from src.paths import DATA_DIR, OUTPUT_DIR, OUTPUT_FILENAME_TEMPLATE
from src.preflight import run_preflight
from src.retry import SourceFetchError
from src.run_id import new_run_id
from sources.scrapers import REGISTRY as SCRAPER_REGISTRY


# ── Stage registry ───────────────────────────────────────────────────
@dataclass
class StageResult:
    name: str
    status: str          # "ok", "skip", "stub", "fail"
    detail: str
    elapsed_ms: int


@dataclass
class RunContext:
    """Mutable state threaded through every stage."""

    run_id: str
    run_dir: Path
    output_path: Path
    budget: BudgetLedger
    log: logging.Logger
    dry_run: bool
    skip_safety: bool
    only_sources: tuple[str, ...] | None
    skip_sources: tuple[str, ...] | None
    stage_results: list[StageResult] = field(default_factory=list)


# Stage names — three source-layer tiers, then 5 pipeline stages.
STAGE_NAMES = (
    "scrape",        # source layer — 18 structured scrapers
    "discover",      # source layer — Tavily OSINT search
    "ingest_drop",   # source layer — operator XLSX drop folder (Haiku)
    "merge",         # pipeline 1 — deterministic union-find
    "synth",         # pipeline 2 — Haiku synthesis
    "factcheck",     # pipeline 3 — Haiku fact-check
    "safety_gate",   # pipeline 4 — deterministic gate
    "write",         # pipeline 5 — append + renumber + annotate + style + validate
)


def _dispatch(name: str, ctx: RunContext) -> StageResult:
    if name == "scrape":
        return _stage_scrape(ctx)
    if name == "discover":
        return _stage_discover(ctx)
    if name == "ingest_drop":
        return _stage_ingest_drop(ctx)
    if name == "merge":
        return _stage_merge(ctx)
    if name == "synth":
        return _stage_synth(ctx)
    if name == "factcheck":
        return _stage_factcheck(ctx)
    if name == "safety_gate":
        if ctx.skip_safety:
            return StageResult(name, "skip", "skipped via --no-safety-gate", 0)
        return _stage_safety_gate(ctx)
    if name == "write":
        return _stage_write(ctx)
    return StageResult(name, "stub", "unknown stage", 0)


def _stage_scrape(ctx: RunContext) -> StageResult:
    """Source layer: dispatch to each registered scraper, halt on first failure."""
    if ctx.dry_run:
        return StageResult(
            "scrape", "skip",
            f"dry-run; would dispatch {len(SCRAPER_REGISTRY)} source(s)", 0,
        )

    from importlib import import_module

    only = set(ctx.only_sources) if ctx.only_sources else None
    skip = set(ctx.skip_sources) if ctx.skip_sources else set()

    selected: list[tuple[str, str]] = []
    for source_id, dotted in SCRAPER_REGISTRY:
        if only is not None and source_id not in only:
            continue
        if source_id in skip:
            continue
        selected.append((source_id, dotted))

    if not selected:
        return StageResult("scrape", "skip",
                           "no sources selected (after only/skip filters)", 0)

    totals: dict[str, int] = {}
    for source_id, dotted in selected:
        module_path, _, fn_name = dotted.partition(":")
        ctx.log.info("[scrape] dispatching source=%s", source_id)
        scrape_fn = getattr(import_module(module_path), fn_name)
        result = scrape_fn(ctx)
        totals[source_id] = result.projects_written
        ctx.log.info("[scrape] source=%s wrote %d project(s)",
                     source_id, result.projects_written)

    detail = ", ".join(f"{sid}={n}" for sid, n in totals.items())
    return StageResult(
        "scrape", "ok",
        f"{sum(totals.values())} project(s) across {len(totals)} source(s): {detail}",
        0,
    )


def _stage_ingest_drop(ctx: RunContext) -> StageResult:
    """Source layer: AI-map XLSX files from sources/drop_folder/."""
    if ctx.dry_run:
        return StageResult(
            "ingest_drop", "skip",
            "dry-run; would ingest sources/drop_folder/*.xlsx via Claude mapper", 0,
        )

    from src.claude import ClaudeKeyMissing
    from sources.drop_folder.ingest import ingest_run

    try:
        result = ingest_run(ctx)
    except ClaudeKeyMissing as exc:
        return StageResult("ingest_drop", "fail",
                           f"ANTHROPIC_API_KEY missing: {exc}", 0)

    if result.files_scanned == 0:
        return StageResult("ingest_drop", "skip", result.detail, 0)
    return StageResult("ingest_drop", "ok", result.detail, 0)


def _stage_merge(ctx: RunContext) -> StageResult:
    """Pipeline 1: deterministic union-find dedup across raw + ingested."""
    if ctx.dry_run:
        return StageResult(
            "merge", "skip",
            "dry-run; would union-find merge raw/ + ingested/", 0,
        )

    from src.merge import merge_run

    result = merge_run(ctx)
    if result.inputs == 0:
        return StageResult("merge", "skip", result.detail, 0)
    return StageResult("merge", "ok", result.detail, 0)


def _stage_discover(ctx: RunContext) -> StageResult:
    """Source layer: Tavily OSINT search over the curated query list."""
    if ctx.dry_run:
        return StageResult(
            "discover", "skip",
            "dry-run; would Tavily-search the curated query list", 0,
        )

    from src.discover import discover_run

    result = discover_run(ctx)
    if result.queries_run == 0:
        return StageResult("discover", "skip", result.detail, 0)
    return StageResult("discover", "ok", result.detail, 0)


def _stage_synth(ctx: RunContext) -> StageResult:
    """Pipeline 2: Claude synthesises one canonical row per merge group."""
    if ctx.dry_run:
        return StageResult(
            "synth", "skip",
            "dry-run; would call Claude per merge group", 0,
        )

    from src.claude import ClaudeKeyMissing
    from src.synth import build_run

    try:
        result = build_run(ctx)
    except ClaudeKeyMissing as exc:
        return StageResult("synth", "fail",
                           f"ANTHROPIC_API_KEY missing: {exc}", 0)

    if result.groups_in == 0:
        return StageResult("synth", "skip", result.detail, 0)
    return StageResult("synth", "ok", result.detail, 0)


def _stage_factcheck(ctx: RunContext) -> StageResult:
    """Pipeline 3: per-row Claude fact-check + ``_review.xlsx`` sidecar."""
    if ctx.dry_run:
        return StageResult(
            "factcheck", "skip",
            "dry-run; would fact-check each row via Claude", 0,
        )

    from src.claude import ClaudeKeyMissing
    from src.factcheck import check_run

    try:
        result = check_run(ctx)
    except ClaudeKeyMissing as exc:
        return StageResult("factcheck", "fail",
                           f"ANTHROPIC_API_KEY missing: {exc}", 0)

    if result.rows_in == 0:
        return StageResult("factcheck", "skip", result.detail, 0)
    return StageResult("factcheck", "ok", result.detail, 0)


def _stage_safety_gate(ctx: RunContext) -> StageResult:
    """Pipeline 4: deterministic 5-check safety/bias gate."""
    if ctx.dry_run:
        return StageResult(
            "safety_gate", "skip",
            "dry-run; would apply 5 deterministic blocking checks", 0,
        )

    from src.safety_gate import check_run

    result = check_run(ctx)
    if result.rows_in == 0:
        return StageResult("safety_gate", "skip", result.detail, 0)
    return StageResult("safety_gate", "ok", result.detail, 0)


def _stage_write(ctx: RunContext) -> StageResult:
    """Pipeline 5: append + renumber + annotate + style + validate."""
    if ctx.dry_run:
        return StageResult(
            "write", "skip",
            "dry-run; would extend latest XLSX in outputs/", 0,
        )

    from src.writer import write_run

    result = write_run(ctx)
    if result.rows_appended == 0:
        return StageResult("write", "skip", result.detail, 0)
    return StageResult("write", "ok", result.detail, 0)


# ── Driver ───────────────────────────────────────────────────────────
def run(
    *,
    dry_run: bool = False,
    skip_safety: bool = False,
    only_sources: tuple[str, ...] | None = None,
    skip_sources: tuple[str, ...] | None = None,
) -> int:
    """Top-level pipeline entry.

    Returns the process exit code (0 OK, 20 preflight, 30 source halt,
    40 budget exceeded — currently unreachable, 50 unexpected error).
    """
    console = Console()
    console.rule(f"[bold]cbrn {__version__}[/]  pipeline")

    # 1. Pre-flight (no API spend yet).
    pre_rc = run_preflight()
    if pre_rc != 0:
        console.print("[bold red]Aborting — pre-flight failed.[/]")
        return 20

    # 2. Allocate run-id; staging is flat in raw_data/ and wiped per run.
    rid = new_run_id()
    if DATA_DIR.exists():
        for child in DATA_DIR.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    run_dir = DATA_DIR
    for sub in ("raw", "ingested", "merged", "rows", "reports"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)

    # 3. Per-run logger (file + stderr).
    log = _make_logger(run_dir / "run.log")
    log.info("run_id=%s  dry_run=%s  skip_safety=%s", rid, dry_run, skip_safety)

    # 4. Output filename.
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    output_path = OUTPUT_DIR / OUTPUT_FILENAME_TEMPLATE.format(stamp=rid)
    log.info("output_path=%s", output_path)

    # 5. Budget ledger.
    budget = BudgetLedger()

    ctx = RunContext(
        run_id=rid,
        run_dir=run_dir,
        output_path=output_path,
        budget=budget,
        log=log,
        dry_run=dry_run,
        skip_safety=skip_safety,
        only_sources=only_sources,
        skip_sources=skip_sources,
    )

    # 6. Stages.
    t_run = time.perf_counter()
    exit_code = 0
    try:
        for name in STAGE_NAMES:
            t0 = time.perf_counter()
            try:
                result = _dispatch(name, ctx)
            except SourceFetchError as exc:
                # Per spec: retry-then-halt — the run stops cleanly here.
                result = StageResult(
                    name, "fail",
                    f"halt: {exc.source} ({exc.attempts} attempts)",
                    int((time.perf_counter() - t0) * 1000),
                )
                ctx.stage_results.append(result)
                log.error("HALT in stage %s: %s", name, exc)
                exit_code = 30
                break
            result.elapsed_ms = int((time.perf_counter() - t0) * 1000)
            ctx.stage_results.append(result)
            log.info("stage %s -> %s (%d ms) %s",
                     result.name, result.status, result.elapsed_ms, result.detail)
    except Exception as exc:  # noqa: BLE001
        log.exception("unexpected error in pipeline: %s", exc)
        console.print_exception()
        exit_code = 50

    total_ms = int((time.perf_counter() - t_run) * 1000)

    # 7. Summary table + JSON sidecar.
    _print_summary(console, ctx, total_ms, exit_code)
    _write_run_summary(ctx, total_ms, exit_code)

    return exit_code


# ── Helpers ──────────────────────────────────────────────────────────
def _make_logger(log_path: Path) -> logging.Logger:
    log = logging.getLogger(f"cbrn.run.{log_path.parent.name}")
    log.setLevel(logging.INFO)
    log.propagate = False
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s")
    fh = RotatingFileHandler(log_path, maxBytes=5_000_000, backupCount=3)
    fh.setFormatter(fmt)
    log.addHandler(fh)
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    sh.setLevel(logging.WARNING)  # stderr stays quiet unless something's off
    log.addHandler(sh)
    return log


def _print_summary(
    console: Console,
    ctx: RunContext,
    total_ms: int,
    exit_code: int,
) -> None:
    table = Table(title=f"Pipeline summary  (run_id={ctx.run_id})")
    table.add_column("Stage")
    table.add_column("Status", justify="center")
    table.add_column("Detail", overflow="fold")
    table.add_column("ms", justify="right")
    for r in ctx.stage_results:
        color = {
            "ok":   "green",
            "stub": "yellow",
            "skip": "cyan",
            "fail": "red",
        }.get(r.status, "white")
        table.add_row(
            r.name,
            f"[bold {color}]{r.status.upper()}[/]",
            r.detail,
            str(r.elapsed_ms),
        )
    console.print(table)

    bs = ctx.budget.summary()
    console.print(
        f"budget   AI ${bs['ai_usd_spent']:.4f} / ${bs['ai_usd_cap']:.2f}  "
        f"({bs['ai_calls']} calls, "
        f"{bs['ai_input_tokens']} in / {bs['ai_output_tokens']} out tokens)   "
        f"Tavily {bs['tavily_queries']} / {bs['tavily_cap']} queries"
    )
    console.print(
        f"output   {ctx.output_path}"
        + ("  [yellow](would be written; --dry-run)[/]" if ctx.dry_run else "")
    )
    console.print(f"log      {ctx.run_dir / 'run.log'}")
    if exit_code == 0:
        console.print(f"[bold green]Run OK[/] in {total_ms} ms.")
    else:
        console.print(f"[bold red]Run FAILED (exit {exit_code})[/] in {total_ms} ms.")


def _write_run_summary(ctx: RunContext, total_ms: int, exit_code: int) -> None:
    summary = {
        "cbrn_version": __version__,
        "run_id": ctx.run_id,
        "exit_code": exit_code,
        "total_ms": total_ms,
        "dry_run": ctx.dry_run,
        "skip_safety": ctx.skip_safety,
        "only_sources": list(ctx.only_sources) if ctx.only_sources else None,
        "skip_sources": list(ctx.skip_sources) if ctx.skip_sources else None,
        "output_path": str(ctx.output_path),
        "budget": ctx.budget.summary(),
        "stages": [
            {
                "name": r.name,
                "status": r.status,
                "detail": r.detail,
                "elapsed_ms": r.elapsed_ms,
            }
            for r in ctx.stage_results
        ],
    }
    (ctx.run_dir / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
