"""Project path constants — single source of truth.

All other modules import from here; nothing else hard-codes filesystem
locations.
"""
from __future__ import annotations

from pathlib import Path

# This file lives at src/paths.py -> repo root is its parent.parent.
REPO_ROOT: Path = Path(__file__).resolve().parent.parent

# Top-level dirs (spec layout).
DATA_DIR: Path = REPO_ROOT / "raw_data"                    # staging (wiped per run)
INPUT_DIR: Path = REPO_ROOT / "sources" / "drop_folder"    # operator-supplied XLSX
OUTPUT_DIR: Path = REPO_ROOT / "outputs"
CONFIG_DIR: Path = REPO_ROOT / "config"
SEEDS_DIR: Path = REPO_ROOT / "sources" / "scrapers" / "seeds"
ENV_FILE: Path = REPO_ROOT / ".env"

# Output filename pattern (per spec: HHMM, no seconds).
OUTPUT_FILENAME_TEMPLATE: str = "CBRN_research_and_development_DB_{stamp}.xlsx"
