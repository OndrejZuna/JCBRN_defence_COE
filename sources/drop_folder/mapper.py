"""AI-driven column mapper for ingested XLSX files.

Given the canonical schema (29 Projects_Register columns) and a small
sample of rows from an arbitrary input spreadsheet, ask Claude to
produce a best-guess ``{input_header: canonical_name | null}`` map.

One AI call per spreadsheet *sheet* (not per row), so cost stays
bounded even when a dropped file has thousands of rows.  The driver
then applies the returned mapping in pure Python.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from src.claude import call_json
from sources.drop_folder.reader import SheetSample


@dataclass
class MappingResult:
    mapping: dict[str, str | None]
    unmapped_inputs: list[str]
    notes: str
    model: str
    input_tokens: int
    output_tokens: int


SYSTEM_PROMPT = (
    "You are a data-mapping assistant for a CBRN research project "
    "database.  Given a canonical target schema and a small sample of "
    "rows from an arbitrary input spreadsheet, produce a JSON object "
    "mapping each input column header to the best-fitting canonical "
    "field name, or to null if there is no reasonable match.  Use "
    "null liberally — a wrong mapping is worse than no mapping.  Your "
    "entire response MUST be a single JSON object."
)


def build_user_prompt(sample: SheetSample, canonical_columns: list[dict[str, Any]]) -> str:
    schema_lines = []
    for c in canonical_columns:
        schema_lines.append(
            f"- {c['name']} ({c['type']}, {c['tier']}): {c.get('description','')}"
        )
    schema_block = "\n".join(schema_lines)

    headers = sample.headers_compact()
    rows_block = "\n".join(
        "\t".join("" if v is None else str(v)[:120] for v in row)
        for row in sample.sample_rows
    )
    return (
        f"Canonical target schema ({len(canonical_columns)} fields):\n"
        f"{schema_block}\n\n"
        f"Input file: {sample.file.name}\n"
        f"Input sheet: {sample.sheet}\n"
        f"Input columns (in order): {json.dumps(headers)}\n"
        f"Sample rows (tab-separated, up to {len(sample.sample_rows)} rows):\n"
        f"{rows_block}\n\n"
        "Return JSON with this exact shape:\n"
        '{\n'
        '  "mapping": {"<input_col_1>": "<canonical_name_or_null>", ...},\n'
        '  "notes": "<short human-readable ambiguity notes>"\n'
        "}\n"
        "Include every input column as a key.  Only use canonical "
        "names that appear in the schema list above; do not invent new "
        "canonical names.  Prefer null when the mapping is unclear."
    )


def map_sheet(
    ctx,
    sample: SheetSample,
    canonical_columns: list[dict[str, Any]],
) -> MappingResult:
    """Ask Claude for a mapping.  Raises on catastrophic failure."""
    user = build_user_prompt(sample, canonical_columns)
    resp = call_json(ctx, system=SYSTEM_PROMPT, user=user)

    canonical_names = {c["name"] for c in canonical_columns}
    raw = resp.parsed if isinstance(resp.parsed, dict) else {}
    mapping_raw = raw.get("mapping") or {}
    notes = str(raw.get("notes") or "").strip()

    mapping: dict[str, str | None] = {}
    unmapped: list[str] = []
    headers = sample.headers_compact()
    for h in headers:
        v = mapping_raw.get(h)
        if isinstance(v, str) and v in canonical_names:
            mapping[h] = v
        else:
            mapping[h] = None
            unmapped.append(h)

    return MappingResult(
        mapping=mapping,
        unmapped_inputs=unmapped,
        notes=notes,
        model=resp.model,
        input_tokens=resp.input_tokens,
        output_tokens=resp.output_tokens,
    )
