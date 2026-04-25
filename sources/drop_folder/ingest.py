"""Ingest driver — walks ``sources/drop_folder/``, AI-maps headers, writes records.

For each ``sources/drop_folder/*.xlsx`` the operator has dropped:
  1. Read every non-empty sheet and detect the header row.
  2. For each sheet, ask Claude for an ``{input_col → canonical}``
     mapping (one AI call per sheet).
  3. Apply the mapping in pure Python to every data row.
  4. Write one JSON file per row to
     ``raw_data/ingested/<stem>/<row-idx>.json``, plus an
     ``_index.json`` per file with the mapping + Claude notes for audit.

Design: the driver never halts the run.  Per-file errors (corrupt
XLSX, Claude API issue, zero usable columns) are logged and the file
is skipped.  A global catastrophic failure (ANTHROPIC_API_KEY
missing) is surfaced by the caller via the ``StageResult`` so the
orchestrator can render it in the summary table.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.claude import ClaudeKeyMissing
from sources.drop_folder.mapper import MappingResult, map_sheet
from sources.drop_folder.reader import iter_records, scan_workbook
from src.paths import CONFIG_DIR, INPUT_DIR


CANONICAL_SCHEMA_PATH = CONFIG_DIR / "CBRN_Database_Mapping.json"


@dataclass
class IngestResult:
    files_scanned: int = 0
    files_processed: int = 0
    rows_written: int = 0
    sheets_mapped: int = 0
    skipped_files: list[dict[str, Any]] = field(default_factory=list)
    detail: str = ""


def ingest_run(ctx) -> IngestResult:
    out_root = ctx.run_dir / "ingested"
    out_root.mkdir(parents=True, exist_ok=True)

    xlsx_files = sorted(INPUT_DIR.glob("*.xlsx")) if INPUT_DIR.exists() else []
    result = IngestResult(files_scanned=len(xlsx_files))

    if not xlsx_files:
        result.detail = f"no *.xlsx files in {INPUT_DIR}"
        return result

    canonical_columns = _load_canonical_columns()

    for xlsx_path in xlsx_files:
        try:
            _process_file(ctx, xlsx_path, canonical_columns, out_root, result)
        except ClaudeKeyMissing:
            # Catastrophic — no point trying the rest.
            raise
        except Exception as exc:  # noqa: BLE001
            ctx.log.warning(
                "[ingest] skipping %s: %s", xlsx_path.name, exc,
            )
            result.skipped_files.append(
                {"file": xlsx_path.name, "error": str(exc)}
            )

    result.detail = (
        f"{result.files_processed}/{result.files_scanned} files, "
        f"{result.sheets_mapped} sheet(s) mapped, "
        f"{result.rows_written} row(s) written"
    )
    if result.skipped_files:
        result.detail += f"  ({len(result.skipped_files)} skipped)"
    return result


def _process_file(
    ctx,
    xlsx_path: Path,
    canonical_columns: list[dict[str, Any]],
    out_root: Path,
    result: IngestResult,
) -> None:
    ctx.log.info("[ingest] scanning %s", xlsx_path.name)
    samples = scan_workbook(xlsx_path)
    if not samples:
        ctx.log.info("[ingest] %s has no recognisable header rows; skipping",
                     xlsx_path.name)
        result.skipped_files.append(
            {"file": xlsx_path.name, "error": "no recognisable header row"}
        )
        return

    stem_dir = out_root / _safe_stem(xlsx_path)
    stem_dir.mkdir(parents=True, exist_ok=True)

    file_index: dict[str, Any] = {
        "source_file": xlsx_path.name,
        "sheets": [],
    }

    rows_for_this_file = 0

    for sample in samples:
        ctx.log.info(
            "[ingest] %s sheet=%r headers=%d sample_rows=%d total_rows=%d",
            xlsx_path.name, sample.sheet, len(sample.headers_compact()),
            len(sample.sample_rows), sample.total_data_rows,
        )
        mapping = map_sheet(ctx, sample, canonical_columns)
        result.sheets_mapped += 1

        sheet_index_entry = {
            "sheet": sample.sheet,
            "header_row": sample.header_row_idx,
            "total_data_rows": sample.total_data_rows,
            "mapping": mapping.mapping,
            "unmapped_inputs": mapping.unmapped_inputs,
            "notes": mapping.notes,
            "model": mapping.model,
            "input_tokens": mapping.input_tokens,
            "output_tokens": mapping.output_tokens,
        }
        file_index["sheets"].append(sheet_index_entry)

        for row_idx, raw_row in enumerate(iter_records(sample), start=1):
            canonical_row = _apply_mapping(raw_row, mapping, sample.sheet,
                                           xlsx_path.name)
            out_path = stem_dir / f"{_safe_stem_str(sample.sheet)}_r{row_idx:05d}.json"
            out_path.write_text(
                json.dumps(canonical_row, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            rows_for_this_file += 1

    (stem_dir / "_index.json").write_text(
        json.dumps(file_index, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    result.files_processed += 1
    result.rows_written += rows_for_this_file


def _apply_mapping(
    raw_row: dict[str, Any],
    mapping: MappingResult,
    sheet_name: str,
    file_name: str,
) -> dict[str, Any]:
    """Translate one raw row through Claude's column mapping."""
    canonical_fields: dict[str, Any] = {}
    unmapped_fields: dict[str, Any] = {}
    for input_col, value in raw_row.items():
        target = mapping.mapping.get(input_col)
        if target:
            canonical_fields[target] = value
        else:
            unmapped_fields[input_col] = value
    return {
        "source_id": "input",
        "source_file": file_name,
        "sheet": sheet_name,
        "canonical_fields": canonical_fields,
        "unmapped_fields": unmapped_fields,
    }


def _load_canonical_columns() -> list[dict[str, Any]]:
    data = json.loads(CANONICAL_SCHEMA_PATH.read_text(encoding="utf-8"))
    return data["sheets"]["Projects_Register"]["columns"]


def _safe_stem(path: Path) -> str:
    return _safe_stem_str(path.stem)


def _safe_stem_str(s: str) -> str:
    cleaned = []
    for ch in s:
        cleaned.append(ch if ch.isalnum() or ch in ("-", "_") else "_")
    return "".join(cleaned).strip("_") or "file"
