"""Pre-flight checks — run before any API spend.

Five zero-cost gates that fail fast if the environment isn't ready.
Total wall-time budget is ~30s; each individual check has its own
short timeout so a single hung step can't blow the budget.

Gates:
    1. PYTHON       System Python is CPython >= 3.10.
    2. ENV          ANTHROPIC_API_KEY and TAVILY_API_KEY both present.
    3. SOURCES      TCP/443 reachable to CORDIS, NATO STO, Tavily.
    4. DISK         At least ``MIN_FREE_DISK_GB`` free on outputs/'s volume.
    5. OUTPUT       outputs/ writable, and (if any) the latest .xlsx loads
                    cleanly with the two required sheets present.

Exit codes:
    0   all checks passed
    20  at least one check failed
"""
from __future__ import annotations

import os
import shutil
import socket
import sys
import tempfile
import time
from dataclasses import dataclass
from typing import Callable

from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from src.paths import ENV_FILE, OUTPUT_DIR, REPO_ROOT

# ── Tunables (single place) ──────────────────────────────────────────
PREFLIGHT_BUDGET_SECONDS = 30
SOCKET_TIMEOUT_SECONDS = 3
MIN_FREE_DISK_GB = 1.0
REQUIRED_ENV_VARS = ("ANTHROPIC_API_KEY", "TAVILY_API_KEY")
SOURCE_HOSTS = (
    ("CORDIS",   "cordis.europa.eu", 443),
    ("NATO STO", "www.sto.nato.int", 443),
    ("Tavily",   "api.tavily.com",   443),
)
REQUIRED_SHEET_NAMES = ("Projects_Register", "Documents_Outputs")


# ── Result types ─────────────────────────────────────────────────────
@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str
    elapsed_ms: int


# ── Individual checks ────────────────────────────────────────────────
def _check_python() -> CheckResult:
    t0 = time.perf_counter()
    v = sys.version_info
    ok = v.major == 3 and v.minor >= 10
    detail = f"{v.major}.{v.minor}.{v.micro} ({sys.platform})"
    if not ok:
        detail += "  (expected Python >= 3.10)"
    return CheckResult("PYTHON", ok, detail, _ms(t0))


def _check_env() -> CheckResult:
    t0 = time.perf_counter()
    # Load .env without overriding values the user has already exported.
    if ENV_FILE.exists():
        load_dotenv(ENV_FILE, override=False)
    missing = [v for v in REQUIRED_ENV_VARS if not os.environ.get(v, "").strip()]
    if missing:
        return CheckResult(
            "ENV",
            False,
            f"missing: {', '.join(missing)}  (looked in {ENV_FILE})",
            _ms(t0),
        )
    return CheckResult(
        "ENV",
        True,
        f"{', '.join(REQUIRED_ENV_VARS)} present",
        _ms(t0),
    )


def _check_sources() -> CheckResult:
    """TCP/443 reachability — does NOT issue HTTP, so no auth or quota."""
    t0 = time.perf_counter()
    failures: list[str] = []
    for label, host, port in SOURCE_HOSTS:
        try:
            with socket.create_connection((host, port), SOCKET_TIMEOUT_SECONDS):
                pass
        except (OSError, socket.gaierror) as exc:
            failures.append(f"{label} ({host}): {type(exc).__name__}")
    if failures:
        return CheckResult("SOURCES", False, "; ".join(failures), _ms(t0))
    return CheckResult(
        "SOURCES",
        True,
        f"{len(SOURCE_HOSTS)}/{len(SOURCE_HOSTS)} reachable",
        _ms(t0),
    )


def _check_disk() -> CheckResult:
    t0 = time.perf_counter()
    target = OUTPUT_DIR if OUTPUT_DIR.exists() else REPO_ROOT
    free_bytes = shutil.disk_usage(target).free
    free_gb = free_bytes / (1024 ** 3)
    ok = free_gb >= MIN_FREE_DISK_GB
    detail = f"{free_gb:.1f} GB free on {target}"
    if not ok:
        detail += f"  (need {MIN_FREE_DISK_GB:.1f} GB)"
    return CheckResult("DISK", ok, detail, _ms(t0))


def _check_output() -> CheckResult:
    t0 = time.perf_counter()
    if not OUTPUT_DIR.exists():
        return CheckResult(
            "OUTPUT", False, f"outputs/ does not exist: {OUTPUT_DIR}", _ms(t0)
        )

    # Writability: create + delete a tempfile inside outputs/.
    try:
        with tempfile.NamedTemporaryFile(dir=OUTPUT_DIR, delete=True):
            pass
    except OSError as exc:
        return CheckResult(
            "OUTPUT", False, f"not writable: {type(exc).__name__}: {exc}", _ms(t0)
        )

    # Latest canonical XLSX (if any) must load and have the two required
    # sheets.  Exclude operator sidecars (_review, _bias_blocked) — they
    # are intentionally single-sheet QA artefacts, not register files.
    _SIDECAR_SUFFIXES = ("_review.xlsx", "_bias_blocked.xlsx")
    xlsx_files = sorted(
        (
            p for p in OUTPUT_DIR.glob("*.xlsx")
            if not p.name.startswith("~$")
            and not any(p.name.endswith(sfx) for sfx in _SIDECAR_SUFFIXES)
        ),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not xlsx_files:
        return CheckResult(
            "OUTPUT", True, "writable; no prior .xlsx (fresh start)", _ms(t0)
        )

    latest = xlsx_files[0]
    try:
        # Local import: openpyxl is heavy and only needed if a file exists.
        from openpyxl import load_workbook

        wb = load_workbook(latest, read_only=True, data_only=True)
        try:
            sheets = set(wb.sheetnames)
        finally:
            wb.close()
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            "OUTPUT",
            False,
            f"latest {latest.name} unreadable: {type(exc).__name__}: {exc}",
            _ms(t0),
        )

    missing_sheets = [s for s in REQUIRED_SHEET_NAMES if s not in sheets]
    if missing_sheets:
        return CheckResult(
            "OUTPUT",
            False,
            f"latest {latest.name} missing sheet(s): {', '.join(missing_sheets)}",
            _ms(t0),
        )
    return CheckResult(
        "OUTPUT", True, f"writable; latest={latest.name} (sheets OK)", _ms(t0)
    )


# ── Driver ───────────────────────────────────────────────────────────
_CHECKS: tuple[Callable[[], CheckResult], ...] = (
    _check_python,
    _check_env,
    _check_sources,
    _check_disk,
    _check_output,
)


def run_preflight() -> int:
    """Run all checks, print a Rich table, and return an exit code."""
    console = Console()
    t_start = time.perf_counter()
    results: list[CheckResult] = []

    for check in _CHECKS:
        results.append(check())
        if (time.perf_counter() - t_start) > PREFLIGHT_BUDGET_SECONDS:
            results.append(
                CheckResult(
                    "BUDGET",
                    False,
                    f"exceeded {PREFLIGHT_BUDGET_SECONDS}s budget",
                    0,
                )
            )
            break

    table = Table(title="Pre-flight check", show_lines=False)
    table.add_column("Gate")
    table.add_column("Status", justify="center")
    table.add_column("Detail", overflow="fold")
    table.add_column("ms", justify="right")
    for r in results:
        status = "[bold green]PASS[/]" if r.passed else "[bold red]FAIL[/]"
        table.add_row(r.name, status, r.detail, str(r.elapsed_ms))
    console.print(table)

    total_ms = int((time.perf_counter() - t_start) * 1000)
    failed = [r for r in results if not r.passed]
    if failed:
        console.print(
            f"[bold red]Pre-flight FAILED[/] — "
            f"{len(failed)}/{len(results)} gate(s) tripped, total {total_ms} ms."
        )
        return 20
    console.print(
        f"[bold green]Pre-flight OK[/] — "
        f"all {len(results)} gates passed in {total_ms} ms."
    )
    return 0


# ── Helpers ──────────────────────────────────────────────────────────
def _ms(t0: float) -> int:
    return int((time.perf_counter() - t0) * 1000)


if __name__ == "__main__":
    sys.exit(run_preflight())
