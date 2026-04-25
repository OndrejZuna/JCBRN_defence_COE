"""Stage 5 — write: append rows, then renumber + annotate + style + validate.

Sections (top-down):
  1. ``_pick_latest_template``        — pick the most recent dated XLSX, else template
  2. ``_load_schema_column_order``    — read column order for both sheets from the mapping JSON
  3. append rows with ``NEW-####`` / ``DOC-NEW-####`` temp IDs (both sheets)
  4. ``renumber``                     — temp IDs → canonical ``PRJ-####`` / ``DOC-####``
  5. ``annotate``                     — append a row to ``_Run_Metadata``
  6. ``style``                        — header bold/fill, freeze pane, enum dropdowns sourced from ``Lookups`` sheet
  7. ``validate``                     — warn-only sanity checks

Public entry point: ``write_run(ctx)`` returns a ``WriteResult`` that rolls
up the append counts with the post-write metrics.
"""
from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from src.paths import CONFIG_DIR, OUTPUT_DIR

PROJECTS_SHEET = "Projects_Register"
DOCUMENTS_SHEET = "Documents_Outputs"
LOOKUPS_SHEET = "Lookups"
METADATA_SHEET = "_Run_Metadata"
CANONICAL_SCHEMA_PATH = CONFIG_DIR / "CBRN_Database_Mapping.json"
ORIGINAL_TEMPLATE = OUTPUT_DIR / "original_CBRN_research_and_development_DB.xlsx"

TEMP_RECORD_ID_PREFIX = "NEW-"
PRJ_PREFIX = "PRJ-"
PRJ_WIDTH = 4
TEMP_DOC_ID_PREFIX = "DOC-NEW-"
DOC_PREFIX = "DOC-"
DOC_WIDTH = 4

# Defaults for the mandatory Source-document row we emit per project.
DOC_DEFAULT_RECORD_TYPE = "Source document"
DOC_DEFAULT_TYPE = "Project page"
DOC_DEFAULT_ACCESS_LEVEL = "Public"

_NEW_RE = re.compile(r"^NEW-(\d{3,})$")
_PRJ_RE = re.compile(r"^PRJ-(\d{3,})$")
_NEW_DOC_RE = re.compile(r"^DOC-NEW-(\d{3,})$")
_DOC_RE = re.compile(r"^DOC-(\d{3,})$")
_DATED_RE = re.compile(
    r"CBRN_research_and_development_DB_(\d{8}_\d{4}[a-z]?)\.xlsx$"
)

HEADER_FILL = PatternFill(start_color="DCE6F1", end_color="DCE6F1",
                          fill_type="solid")
HEADER_FONT = Font(bold=True)

METADATA_HEADERS = (
    "run_id", "build_timestamp_utc", "output_file",
    "rows_added_this_run", "sources_scraped",
    "ai_calls", "ai_usd_spent", "tavily_queries",
    "cbrn_version", "stage_summary",
)


@dataclass
class WriteResult:
    rows_appended: int = 0
    doc_rows_appended: int = 0
    rows_blocked_by_bias: int = 0
    anchor_row: int = 0
    doc_anchor_row: int = 0
    skipped: list[dict[str, Any]] = field(default_factory=list)
    detail: str = ""


# ── 1. template discovery + schema load ──────────────────────────────
def _pick_latest_template(exclude: Path) -> Path | None:
    """Most recent dated XLSX in outputs/, falling back to the original."""
    if not OUTPUT_DIR.exists():
        return None
    dated = []
    for p in OUTPUT_DIR.glob("CBRN_research_and_development_DB_*.xlsx"):
        if p == exclude:
            continue
        m = _DATED_RE.search(p.name)
        if m:
            dated.append((m.group(1), p))
    if dated:
        dated.sort()
        return dated[-1][1]
    if ORIGINAL_TEMPLATE.exists():
        return ORIGINAL_TEMPLATE
    return None


def _load_schema_column_order() -> list[dict[str, Any]]:
    doc = json.loads(CANONICAL_SCHEMA_PATH.read_text(encoding="utf-8"))
    return doc["sheets"][PROJECTS_SHEET]["columns"]


def _load_schema_doc_column_order() -> list[dict[str, Any]]:
    doc = json.loads(CANONICAL_SCHEMA_PATH.read_text(encoding="utf-8"))
    return doc["sheets"][DOCUMENTS_SHEET]["columns"]


# ── 2. append stage ──────────────────────────────────────────────────
def first_empty_data_row(ws, key_col_idx: int, header_row: int = 1) -> int:
    """Return the 1-based row of the first row whose key-column cell is empty.

    Skips pre-styled blank template rows that inflate ``ws.max_row`` but
    carry no real data, while preserving any rows that do contain data
    (so we never overwrite real records on a continuing run).
    """
    r = header_row + 1
    while True:
        v = ws.cell(row=r, column=key_col_idx).value
        if v is None or (isinstance(v, str) and v.strip() == ""):
            return r
        r += 1


def _next_temp_sequence(ws, *, col_idx: int, prefix: str) -> int:
    """Find the next free <prefix>#### number on the existing sheet."""
    max_seen = 0
    pattern = re.compile(rf"^{re.escape(prefix)}(\d{{3,}})$")
    for row in ws.iter_rows(
        min_row=2, min_col=col_idx, max_col=col_idx, values_only=True
    ):
        v = row[0]
        if not isinstance(v, str):
            continue
        m = pattern.match(v.strip())
        if m:
            n = int(m.group(1))
            if n > max_seen:
                max_seen = n
    return max_seen + 1


def _load_bias_allowlist(ctx) -> set[str] | None:
    """Return the safety-gate-passed merge_id set, or None if no gate ran."""
    path = ctx.run_dir / "reports" / "bias_passed_ids.json"
    if not path.exists():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        ctx.log.warning("[writer] could not parse %s: %s; writing all rows",
                        path.name, exc)
        return None
    ids = doc.get("merge_ids")
    if not isinstance(ids, list):
        return None
    return set(ids)


def _coerce_for_xlsx(value: Any) -> Any:
    """openpyxl accepts str/int/float/bool/datetime; coerce lists to CSV."""
    if isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        return ", ".join(str(v) for v in value if v is not None)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _append_rows(ctx, result: WriteResult) -> Path | None:
    rows_dir = ctx.run_dir / "rows"
    if not rows_dir.exists():
        result.detail = "no rows/ dir; row-builder produced nothing"
        return None

    row_files = sorted(rows_dir.glob("M-*.json"))
    if not row_files:
        result.detail = "no rows/M-*.json; row-builder produced nothing"
        return None

    template_path = _pick_latest_template(ctx.output_path)
    if template_path is None:
        result.detail = "no XLSX template found in outputs/"
        return None

    ctx.log.info("[writer] template=%s -> %s",
                 template_path.name, ctx.output_path.name)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(template_path, ctx.output_path)

    schema_columns = _load_schema_column_order()
    name_to_col_idx = {c["name"]: i + 1 for i, c in enumerate(schema_columns)}

    wb = load_workbook(ctx.output_path)
    for required in (PROJECTS_SHEET, DOCUMENTS_SHEET):
        if required not in wb.sheetnames:
            wb.close()
            result.detail = f"template missing {required!r} sheet"
            return template_path

    ws = wb[PROJECTS_SHEET]
    next_temp_seq = _next_temp_sequence(
        ws, col_idx=name_to_col_idx["Record_ID"], prefix=TEMP_RECORD_ID_PREFIX,
    )
    # Anchor by key-column emptiness (ignores pre-styled blank template rows
    # whose styling inflates ws.max_row but whose key cell is empty).
    next_row = first_empty_data_row(ws, name_to_col_idx["Record_ID"])
    result.anchor_row = next_row

    doc_schema_columns = _load_schema_doc_column_order()
    doc_name_to_col_idx = {c["name"]: i + 1 for i, c in enumerate(doc_schema_columns)}
    ws_docs = wb[DOCUMENTS_SHEET]
    next_doc_temp_seq = _next_temp_sequence(
        ws_docs,
        col_idx=doc_name_to_col_idx["Doc_Record_ID"],
        prefix=TEMP_DOC_ID_PREFIX,
    )
    next_doc_row = first_empty_data_row(
        ws_docs, doc_name_to_col_idx["Doc_Record_ID"],
    )
    result.doc_anchor_row = next_doc_row

    allowed_ids = _load_bias_allowlist(ctx)

    for rp in row_files:
        if allowed_ids is not None and rp.stem not in allowed_ids:
            result.rows_blocked_by_bias += 1
            continue
        try:
            doc = json.loads(rp.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            result.skipped.append({"row_file": rp.name, "error": str(exc)})
            continue

        fields = doc.get("fields") or {}
        if not isinstance(fields, dict):
            result.skipped.append(
                {"row_file": rp.name, "error": "fields is not a dict"}
            )
            continue

        record_id = f"{TEMP_RECORD_ID_PREFIX}{next_temp_seq:04d}"
        next_temp_seq += 1
        fields = dict(fields)
        fields["Record_ID"] = record_id

        for col_name, col_idx in name_to_col_idx.items():
            value = fields.get(col_name)
            if value is None:
                continue
            ws.cell(row=next_row, column=col_idx, value=_coerce_for_xlsx(value))
        next_row += 1
        result.rows_appended += 1

        # Emit one Source-document row per project (spec mandatory).
        doc_id = f"{TEMP_DOC_ID_PREFIX}{next_doc_temp_seq:04d}"
        next_doc_temp_seq += 1
        doc_row = _build_source_doc_row(record_id, doc_id, fields)
        for col_name, col_idx in doc_name_to_col_idx.items():
            value = doc_row.get(col_name)
            if value is None or value == "":
                continue
            ws_docs.cell(
                row=next_doc_row, column=col_idx, value=_coerce_for_xlsx(value),
            )
        next_doc_row += 1
        result.doc_rows_appended += 1

    wb.save(ctx.output_path)
    wb.close()
    return template_path


def _build_source_doc_row(
    project_id: str, doc_id: str, project_fields: dict[str, Any],
) -> dict[str, Any]:
    """Construct the canonical Source-document row linked to ``project_id``."""
    return {
        "Doc_Record_ID": doc_id,
        "Project_Record_ID": project_id,
        "Record_Type": DOC_DEFAULT_RECORD_TYPE,
        "Title": project_fields.get("Project_Title") or "",
        "Document_or_Output_Type": DOC_DEFAULT_TYPE,
        "Publication_or_Event_Date": project_fields.get("Last_Validated_Date") or "",
        "Source_Organisation": project_fields.get("Organisation") or "",
        "URL": project_fields.get("Website_or_Source_URL") or "",
        "Access_Level": DOC_DEFAULT_ACCESS_LEVEL,
        "Reference_Code": project_fields.get("Acronym") or "",
        "Notes": "",
    }


# ── 3. renumber temp IDs -> canonical IDs (both sheets) ──────────────
def renumber(xlsx_path: Path) -> tuple[int, int, str]:
    """Renumber Projects_Register and Documents_Outputs in lockstep.

    Returns ``(rows_renamed, doc_rows_renamed, detail)``.
    """
    wb = load_workbook(xlsx_path)
    if PROJECTS_SHEET not in wb.sheetnames:
        wb.close()
        return 0, 0, f"missing {PROJECTS_SHEET!r} sheet; skipped"

    ws = wb[PROJECTS_SHEET]

    max_prj = 0
    for row in ws.iter_rows(
        min_row=2, min_col=1, max_col=1, values_only=True,
    ):
        v = row[0]
        if not isinstance(v, str):
            continue
        m = _PRJ_RE.match(v.strip())
        if m:
            n = int(m.group(1))
            if n > max_prj:
                max_prj = n

    next_seq = max_prj + 1
    rows_renamed = 0
    id_map: dict[str, str] = {}
    for row in ws.iter_rows(min_row=2, min_col=1, max_col=1):
        cell = row[0]
        v = cell.value
        if not isinstance(v, str):
            continue
        stripped = v.strip()
        if _NEW_RE.match(stripped):
            canonical = f"{PRJ_PREFIX}{next_seq:0{PRJ_WIDTH}d}"
            cell.value = canonical
            id_map[stripped] = canonical
            next_seq += 1
            rows_renamed += 1

    # Renumber Documents_Outputs and rewrite Project_Record_ID via id_map.
    doc_rows_renamed = 0
    max_doc = 0
    if DOCUMENTS_SHEET in wb.sheetnames:
        ws_docs = wb[DOCUMENTS_SHEET]
        for row in ws_docs.iter_rows(
            min_row=2, min_col=1, max_col=1, values_only=True,
        ):
            v = row[0]
            if isinstance(v, str):
                m = _DOC_RE.match(v.strip())
                if m:
                    n = int(m.group(1))
                    if n > max_doc:
                        max_doc = n

        next_doc_seq = max_doc + 1
        for row in ws_docs.iter_rows(min_row=2, min_col=1, max_col=2):
            doc_cell, proj_cell = row[0], row[1]
            dv = doc_cell.value
            if isinstance(dv, str) and _NEW_DOC_RE.match(dv.strip()):
                doc_cell.value = f"{DOC_PREFIX}{next_doc_seq:0{DOC_WIDTH}d}"
                next_doc_seq += 1
                doc_rows_renamed += 1
            pv = proj_cell.value
            if isinstance(pv, str) and pv.strip() in id_map:
                proj_cell.value = id_map[pv.strip()]

    if rows_renamed or doc_rows_renamed:
        wb.save(xlsx_path)
    wb.close()

    parts: list[str] = []
    if rows_renamed:
        parts.append(
            f"renumbered {rows_renamed} NEW-#### -> "
            f"PRJ-{max_prj+1:0{PRJ_WIDTH}d}..PRJ-{max_prj+rows_renamed:0{PRJ_WIDTH}d}"
        )
    else:
        parts.append("no NEW-#### rows; nothing to renumber")
    if doc_rows_renamed:
        parts.append(
            f"docs: {doc_rows_renamed} DOC-NEW-#### -> "
            f"DOC-{max_doc+1:0{DOC_WIDTH}d}..DOC-{max_doc+doc_rows_renamed:0{DOC_WIDTH}d}"
        )
    return rows_renamed, doc_rows_renamed, "; ".join(parts)


# ── 4. annotate — append to _Run_Metadata ────────────────────────────
def _extract_sources_scraped(ctx) -> int:
    for r in ctx.stage_results:
        if r.name == "scrape" and r.status == "ok":
            return len(re.findall(r"\b\w+=\d+", r.detail or ""))
    return 0


def annotate(xlsx_path: Path, ctx, *, rows_added: int) -> tuple[bool, str]:
    """Append a row to ``_Run_Metadata``. Returns (appended, detail)."""
    wb = load_workbook(xlsx_path)

    if METADATA_SHEET in wb.sheetnames:
        ws = wb[METADATA_SHEET]
    else:
        ws = wb.create_sheet(METADATA_SHEET)
        ws.append(list(METADATA_HEADERS))
        for cell in ws[1]:
            cell.font = Font(bold=True)

    for row in ws.iter_rows(min_row=2, min_col=1, max_col=1, values_only=True):
        if row[0] == ctx.run_id:
            wb.close()
            return False, f"run_id={ctx.run_id} already in {METADATA_SHEET}; skipped"

    bs = ctx.budget.summary()
    sources_n = _extract_sources_scraped(ctx)
    stage_summary = ", ".join(
        f"{r.name}:{r.status}" for r in ctx.stage_results
    )

    from src import __version__
    ws.append([
        ctx.run_id,
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        ctx.output_path.name,
        rows_added,
        sources_n,
        bs["ai_calls"],
        round(bs["ai_usd_spent"], 4),
        bs["tavily_queries"],
        __version__,
        stage_summary,
    ])
    wb.save(xlsx_path)
    wb.close()
    return True, f"appended {ctx.run_id} to {METADATA_SHEET}"


# ── 5. style — header format + freeze pane + dropdowns ───────────────
def _read_lookups_ranges(wb) -> dict[str, str]:
    """Scan the ``Lookups`` sheet and return a per-list range formula.

    Requires the sheet to exist with headers ``Lookup_Name`` / ``Value``
    in row 1 and contiguous groups of rows per list (as produced by the
    template). Returns ``{list_name: 'Lookups!$B$first:$B$last'}``.
    """
    if LOOKUPS_SHEET not in wb.sheetnames:
        raise ValueError(f"template missing required {LOOKUPS_SHEET!r} sheet")
    ws = wb[LOOKUPS_SHEET]
    ranges: dict[str, tuple[int, int]] = {}
    for i, row in enumerate(
        ws.iter_rows(min_row=2, min_col=1, max_col=2, values_only=True),
        start=2,
    ):
        name, value = row[0], row[1]
        if not name or value is None:
            continue
        key = str(name).strip()
        if not key:
            continue
        if key not in ranges:
            ranges[key] = (i, i)
        else:
            start, _ = ranges[key]
            ranges[key] = (start, i)
    return {
        name: f"{LOOKUPS_SHEET}!$B${s}:$B${e}"
        for name, (s, e) in ranges.items()
    }


def _resolve_lookup_name(raw: str | None, available: dict[str, str]) -> str | None:
    """Extract a clean list name from schema's ``lookup`` field.

    The schema occasionally annotates a lookup with qualifiers such as
    ``'Organisation_List (preferred but free text allowed)'`` — accept
    those by matching on the first whitespace-separated token.
    """
    if not raw or not isinstance(raw, str):
        return None
    head = raw.split()[0].strip()
    if head in available:
        return head
    return None


def _style_sheet(
    ws, columns: list[dict[str, Any]], lookup_ranges: dict[str, str],
) -> tuple[int, int]:
    """Apply header styling + DVs to one sheet. Returns (styled, dvs)."""
    last_row = max(ws.max_row, 2)
    ws.data_validations.dataValidation = []

    styled = 0
    dvs = 0
    for idx, col in enumerate(columns, start=1):
        letter = get_column_letter(idx)
        header_cell = ws.cell(row=1, column=idx)
        header_cell.value = col["name"]
        header_cell.font = HEADER_FONT
        header_cell.fill = HEADER_FILL
        width = max(14, min(50, len(col["name"]) + 6))
        ws.column_dimensions[letter].width = width

        list_name = _resolve_lookup_name(col.get("lookup"), lookup_ranges)
        if list_name is not None:
            dv = DataValidation(
                type="list",
                formula1="=" + lookup_ranges[list_name],
                allow_blank=True,
                showErrorMessage=False,
            )
            dv.add(f"{letter}2:{letter}{max(last_row, 2)}")
            ws.add_data_validation(dv)
            dvs += 1
        styled += 1

    ws.freeze_panes = "A2"
    return styled, dvs


def style(xlsx_path: Path) -> tuple[int, int, str]:
    """Returns (columns_styled, dvs_applied, detail)."""
    schema_doc = json.loads(CANONICAL_SCHEMA_PATH.read_text(encoding="utf-8"))
    proj_columns = schema_doc["sheets"][PROJECTS_SHEET]["columns"]
    doc_columns = schema_doc["sheets"][DOCUMENTS_SHEET]["columns"]

    wb = load_workbook(xlsx_path)
    for required in (PROJECTS_SHEET, DOCUMENTS_SHEET, LOOKUPS_SHEET):
        if required not in wb.sheetnames:
            wb.close()
            return 0, 0, f"missing {required!r} sheet; skipped"

    lookup_ranges = _read_lookups_ranges(wb)

    proj_styled, proj_dvs = _style_sheet(
        wb[PROJECTS_SHEET], proj_columns, lookup_ranges,
    )
    doc_styled, doc_dvs = _style_sheet(
        wb[DOCUMENTS_SHEET], doc_columns, lookup_ranges,
    )

    wb.save(xlsx_path)
    wb.close()

    columns_styled = proj_styled + doc_styled
    dvs_applied = proj_dvs + doc_dvs
    detail = (
        f"styled {columns_styled} column(s) "
        f"(Projects={proj_styled}, Documents={doc_styled}); "
        f"data-validations applied={dvs_applied} "
        f"(Projects={proj_dvs}, Documents={doc_dvs}); "
        f"DV source={LOOKUPS_SHEET}!"
    )
    return columns_styled, dvs_applied, detail


# ── 6. validate — warn-only sanity checks ────────────────────────────
def validate(xlsx_path: Path, log) -> tuple[int, list[str], str]:
    """Returns (rows_checked, issues, detail)."""
    issues: list[str] = []
    rows_checked = 0

    schema_doc = json.loads(CANONICAL_SCHEMA_PATH.read_text(encoding="utf-8"))
    expected_cols = [c["name"] for c in
                     schema_doc["sheets"][PROJECTS_SHEET]["columns"]]

    try:
        wb = load_workbook(xlsx_path, read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        issues.append(f"workbook will not load: {type(exc).__name__}: {exc}")
        for i in issues:
            log.warning("[writer/validate] %s", i)
        return 0, issues, "FAIL: workbook unreadable"

    try:
        sheets = set(wb.sheetnames)
        for required in (PROJECTS_SHEET, DOCUMENTS_SHEET):
            if required not in sheets:
                issues.append(f"missing required sheet {required!r}")

        if PROJECTS_SHEET in sheets:
            ws = wb[PROJECTS_SHEET]
            header = [
                ws.cell(row=1, column=i + 1).value
                for i in range(len(expected_cols))
            ]
            if header != expected_cols:
                issues.append(
                    f"Projects_Register header mismatch "
                    f"(expected {len(expected_cols)} cols)"
                )

            bad_ids = []
            for row in ws.iter_rows(
                min_row=2, min_col=1, max_col=1, values_only=True,
            ):
                v = row[0]
                if v is None or v == "":
                    continue
                rows_checked += 1
                prj_re = re.compile(r"^PRJ-\d{3,}$")
                if not isinstance(v, str) or not prj_re.match(v.strip()):
                    bad_ids.append(str(v))
            if bad_ids:
                preview = ", ".join(bad_ids[:5])
                issues.append(
                    f"{len(bad_ids)} non-canonical Record_ID(s); "
                    f"first: {preview}"
                )

        if DOCUMENTS_SHEET in sheets:
            ws_docs = wb[DOCUMENTS_SHEET]
            bad_doc_ids: list[str] = []
            doc_re = re.compile(r"^DOC-\d{3,}$")
            for row in ws_docs.iter_rows(
                min_row=2, min_col=1, max_col=1, values_only=True,
            ):
                v = row[0]
                if v is None or v == "":
                    continue
                rows_checked += 1
                if not isinstance(v, str) or not doc_re.match(v.strip()):
                    bad_doc_ids.append(str(v))
            if bad_doc_ids:
                preview = ", ".join(bad_doc_ids[:5])
                issues.append(
                    f"{len(bad_doc_ids)} non-canonical Doc_Record_ID(s); "
                    f"first: {preview}"
                )
    finally:
        wb.close()

    if issues:
        for i in issues:
            log.warning("[writer/validate] %s", i)
        detail = f"checked {rows_checked} row(s); {len(issues)} warning(s)"
    else:
        detail = f"checked {rows_checked} row(s); all clean"
    return rows_checked, issues, detail


# ── 7. entry point ───────────────────────────────────────────────────
def write_run(ctx) -> WriteResult:
    result = WriteResult()
    template_path = _append_rows(ctx, result)
    if template_path is None or result.rows_appended == 0:
        # append failed or produced no rows — skip postwrite steps.
        if not result.detail:
            result.detail = "no rows appended; postwrite skipped"
        return result

    append_detail = (
        f"appended {result.rows_appended} project row(s) starting at "
        f"row {result.anchor_row} + {result.doc_rows_appended} "
        f"source-document row(s) starting at row {result.doc_anchor_row} "
        f"in {ctx.output_path.name} (template={template_path.name})"
    )
    if result.rows_blocked_by_bias:
        append_detail += f"  ({result.rows_blocked_by_bias} blocked by safety gate)"
    if result.skipped:
        append_detail += f"  ({len(result.skipped)} skipped)"

    _, _, rn_detail = renumber(ctx.output_path)
    _, an_detail = annotate(ctx.output_path, ctx, rows_added=result.rows_appended)
    _, _, st_detail = style(ctx.output_path)
    _, _, vd_detail = validate(ctx.output_path, ctx.log)

    result.detail = " | ".join(
        p for p in (append_detail, rn_detail, an_detail, st_detail, vd_detail)
        if p
    )
    return result
