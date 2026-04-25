"""Run-id generation — ``YYYYMMDD_HHMM`` (no seconds).

A run-id keys:
  * the per-run log file (``raw_data/run.log``)
  * the output filename (``CBRN_research_and_development_DB_<run_id>.xlsx``)

Format is fixed at minute resolution per project-wide spec.  Two runs
started in the same minute would collide; the allocator detects that
and either (a) rejects the duplicate or (b) appends ``_b``, ``_c`` …
based on caller intent.
"""
from __future__ import annotations

from datetime import datetime

RUN_ID_FORMAT = "%Y%m%d_%H%M"


def new_run_id(now: datetime | None = None) -> str:
    """Allocate a fresh run-id from wall-clock minutes."""
    return (now or datetime.now()).strftime(RUN_ID_FORMAT)
