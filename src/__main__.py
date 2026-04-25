"""CLI entry point.

Usage:
    python run.py                       # full pipeline (default)
    python run.py preflight             # pre-flight checks only (no API spend)
    python run.py smoketest             # 6-bucket structural fresh-clone check
    python run.py --dry-run             # exercise every stage stub, no API spend
    python run.py --only-sources opcw   # full pipeline restricted to one source

Top-level flags:
    --version           Print package version and exit.
    --help              Show this help.
    --dry-run           Run preflight + skeleton; do not spend or write.
    --no-safety-gate    Skip the deterministic safety gate.
    --only-sources LIST Comma-separated source ids to include.
    --skip-sources LIST Comma-separated source ids to exclude.
"""
from __future__ import annotations

import argparse
import platform
import sys
from importlib import import_module
from importlib.metadata import version as _dist_version

from src import __version__


# (import_name, distribution_name) — these differ for a few packages.
_REQUIRED_RUNTIME_PACKAGES: tuple[tuple[str, str], ...] = (
    ("anthropic",  "anthropic"),
    ("bs4",        "beautifulsoup4"),
    ("lxml",       "lxml"),
    ("openpyxl",   "openpyxl"),
    ("dotenv",     "python-dotenv"),
    ("rapidfuzz",  "rapidfuzz"),
    ("requests",   "requests"),
    ("rich",       "rich"),
    ("tenacity",   "tenacity"),
)


def _smoketest() -> int:
    """Fresh-clone smoke test — no API spend, no `.env` required.

    Six buckets: runtime imports, tree shape, pipeline imports, scraper
    registry, data integrity, .env.example.  Returns 0 if every bucket
    passes; 1 otherwise.
    """
    import json
    from pathlib import Path

    rc = 0

    def _ok(msg: str) -> None:
        print(f"  OK   {msg}")

    def _err(msg: str) -> None:
        nonlocal rc
        print(f"  ERR  {msg}")
        rc = 1

    print(f"cbrn {__version__}  (smoke-test)")
    print(
        f"python  {platform.python_version()}  "
        f"({platform.system()} {platform.machine()})"
    )
    print(f"exec    {sys.executable}")

    # 1. Runtime package imports + versions
    print("\n[1/6] runtime imports:")
    for import_name, dist_name in _REQUIRED_RUNTIME_PACKAGES:
        try:
            import_module(import_name)
            _ok(f"{import_name:<14s} {_dist_version(dist_name)}")
        except Exception as exc:  # noqa: BLE001
            _err(f"{import_name}: {exc}")

    # 2. Tree shape — required files/dirs
    from src.paths import CONFIG_DIR, OUTPUT_DIR, REPO_ROOT
    print("\n[2/6] tree shape:")
    required: tuple[Path, ...] = (
        REPO_ROOT / "run.py",
        REPO_ROOT / "requirements.txt",
        REPO_ROOT / "CLAUDE.md",
        REPO_ROOT / ".env.example",
        REPO_ROOT / ".gitignore",
        REPO_ROOT / "sources" / "scrapers" / "__init__.py",
        REPO_ROOT / "sources" / "tavily_api" / "tavily.py",
        REPO_ROOT / "sources" / "tavily_api" / "queries.csv",
        REPO_ROOT / "sources" / "drop_folder" / "ingest.py",
        CONFIG_DIR / "CBRN_Database_Mapping.json",
        CONFIG_DIR / "bias_country_blocklist.json",
        OUTPUT_DIR / "original_CBRN_research_and_development_DB.xlsx",
    )
    for p in required:
        rel = p.relative_to(REPO_ROOT)
        if p.exists():
            _ok(str(rel))
        else:
            _err(f"missing: {rel}")

    # 3. Pipeline + sources modules import
    print("\n[3/6] pipeline imports:")
    for mod in (
        "src.pipeline", "src.preflight", "src.budget", "src.retry",
        "src.run_id", "src.claude", "src.discover", "src.merge",
        "src.synth", "src.factcheck", "src.safety_gate", "src.writer",
        "sources.scrapers", "sources.tavily_api.tavily",
        "sources.drop_folder.ingest", "sources.drop_folder.reader",
        "sources.drop_folder.mapper",
    ):
        try:
            import_module(mod)
            _ok(mod)
        except Exception as exc:  # noqa: BLE001
            _err(f"{mod}: {exc}")

    # 4. Scraper REGISTRY — 18 entries, every entry callable
    print("\n[4/6] scraper registry:")
    try:
        from sources.scrapers import REGISTRY
        if len(REGISTRY) == 18:
            _ok(f"{len(REGISTRY)} scraper(s) registered")
        else:
            _err(f"{len(REGISTRY)} scraper(s) registered (expected 18)")
        for sid, dotted in REGISTRY:
            mod_path, _, fn_name = dotted.partition(":")
            try:
                fn = getattr(import_module(mod_path), fn_name, None)
                if callable(fn):
                    _ok(f"{sid:<16s} -> {dotted}")
                else:
                    _err(f"{sid}: {dotted} not callable")
            except Exception as exc:  # noqa: BLE001
                _err(f"{sid}: {exc}")
    except Exception as exc:  # noqa: BLE001
        _err(f"REGISTRY import failed: {exc}")

    # 5. Data integrity — schema parses; Tavily queries non-empty
    print("\n[5/6] data integrity:")
    schema_path = CONFIG_DIR / "CBRN_Database_Mapping.json"
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        _ok(f"schema parsed ({len(schema)} top-level key(s))")
    except Exception as exc:  # noqa: BLE001
        _err(f"schema: {exc}")
    queries_path = REPO_ROOT / "sources" / "tavily_api" / "queries.csv"
    try:
        lines = [
            line for line in queries_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        ]
        n = max(0, len(lines) - 1)  # subtract header row
        if n > 0:
            _ok(f"tavily queries.csv ({n} query/queries)")
        else:
            _err("tavily queries.csv has no queries")
    except Exception as exc:  # noqa: BLE001
        _err(f"queries.csv: {exc}")

    # 6. .env.example declares both required keys
    print("\n[6/6] .env.example:")
    envex = REPO_ROOT / ".env.example"
    try:
        body = envex.read_text(encoding="utf-8")
        for key in ("ANTHROPIC_API_KEY", "TAVILY_API_KEY"):
            if key in body:
                _ok(f"declares {key}")
            else:
                _err(f"missing {key}")
    except Exception as exc:  # noqa: BLE001
        _err(f".env.example: {exc}")

    print()
    print("OK" if rc == 0 else "FAIL")
    return rc


def _add_run_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Run preflight + skeleton; do not spend on AI or write XLSX.",
    )
    parser.add_argument(
        "--no-safety-gate", action="store_true",
        help="Skip the deterministic safety gate (otherwise blocks on failure).",
    )
    parser.add_argument(
        "--only-sources", metavar="LIST",
        help="Comma-separated source ids to *include* (default: all).",
    )
    parser.add_argument(
        "--skip-sources", metavar="LIST",
        help="Comma-separated source ids to *exclude*.",
    )


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cbrn", description=__doc__)
    p.add_argument("--version", action="version", version=f"cbrn {__version__}")
    _add_run_flags(p)
    sub = p.add_subparsers(dest="cmd", metavar="<command>")

    sub.add_parser("preflight", help="Run pre-flight checks (no API spend).")
    sub.add_parser("smoketest", help="6-bucket structural fresh-clone check (no API spend).")

    p_run = sub.add_parser("run", help="Run the full pipeline (default).")
    _add_run_flags(p_run)
    return p


def _split_csv(value: str | None) -> tuple[str, ...] | None:
    if not value:
        return None
    return tuple(s.strip() for s in value.split(",") if s.strip())


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.cmd == "smoketest":
        return _smoketest()

    if args.cmd == "preflight":
        from src.preflight import run_preflight
        return run_preflight()

    # Default (no subcommand) and explicit `run` both invoke the pipeline.
    if args.cmd in (None, "run"):
        from src.pipeline import run as run_pipeline
        return run_pipeline(
            dry_run=args.dry_run,
            skip_safety=args.no_safety_gate,
            only_sources=_split_csv(args.only_sources),
            skip_sources=_split_csv(args.skip_sources),
        )

    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
