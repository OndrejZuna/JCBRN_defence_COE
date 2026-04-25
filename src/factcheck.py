"""Per-row Claude fact-check + ``_review.xlsx`` sidecar writer.

For each ``rows/M-*.json`` we ask the model to compare the synthesised
row against the trimmed source members and flag any field that is:

  * ``hallucination``   — value not present anywhere in members
  * ``unsupported``     — claim weakly inferred without explicit support
  * ``enum_mismatch``   — value not in the canonical lookup list
  * ``date_format``     — date not ISO YYYY-MM-DD
  * ``note``            — minor / informational

Default model: Haiku 4.5 (override via ``CBRN_CORRECTNESS_MODEL``).
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

from openpyxl import Workbook

from src.claude import DEFAULT_MODEL, ClaudeKeyMissing, call_json
from src.paths import CONFIG_DIR, OUTPUT_DIR
from src.synth import _trim_member_data

CANONICAL_SCHEMA_PATH = CONFIG_DIR / "CBRN_Database_Mapping.json"

VALID_SEVERITIES = {
    "hallucination", "unsupported", "enum_mismatch", "date_format", "note",
}

SYSTEM_PROMPT = (
    "You are a quality-assurance auditor for a CBRN research project "
    "database.  You will be given (a) a canonical 29-column schema "
    "with field types and lookup lists, (b) a synthesised row with "
    "its per-field provenance trail, (c) the trimmed source members "
    "the row was built from, and (d) today's date for time-sensitive "
    "comparisons.\n\n"
    "Your job: find every populated field whose value is NOT derivable "
    "from the cited members.  Null values are fine — never flag them.\n"
    "\n"
    "CALIBRATION — read this twice before you start:\n"
    "The row-builder's job IS to infer values for fields that sources "
    "rarely state explicitly.  The following fields are INHERENTLY "
    "INFERENTIAL and almost never have an explicit source quote:\n"
    "  Public_Visibility, Classification_Level, Operational_Domain,\n"
    "  CBRN_Domain_Primary, CBRN_Domain_Secondary, "
    "Supported_Capability_Primary, Supported_Capability_Secondary,\n"
    "  DOTMLPFI_Relevance, Theme_1, Theme_2, Project_Type, "
    "Funding_Model, Status\n"
    "For these fields, a value derived from a defensible heuristic is "
    "CORRECT, not unsupported.  Examples of defensible heuristics that "
    "you must NOT flag:\n"
    "  * Public URL fetched with HTTP 200 -> Public_Visibility=Yes, "
    "Classification_Level=Public\n"
    "  * Multi-national NATO RTG / treaty body -> "
    "Operational_Domain=Cross-domain\n"
    "  * source_id matches an Organisation enum entry -> Organisation "
    "set to that entry\n"
    "  * Project described in present tense in a current-year source -> "
    "Status=Ongoing\n"
    "  * Health-research source under a defence-relevant umbrella -> "
    "CBRN_Domain_Primary=Enabling\n"
    "Flag inferential-field values ONLY when they CONTRADICT the source "
    "(e.g., source says 'completed 2022' but Status=Ongoing).\n\n"
    "ANTI-NOISE RULES — violating any of these is a defect:\n"
    "  1. Do not write an issue whose own text contains 'reasonable', "
    "'reasonable default', 'typical', 'consistent with', 'defensible', "
    "'inferred from'.  If you would write that, the value is correct; "
    "skip it.\n"
    "  2. Do not flag enum_mismatch on a value that appears verbatim in "
    "the lookup list shown in the user prompt.  Re-check the list "
    "before flagging.\n"
    "  3. Do not flag date_format on a value already in YYYY-MM-DD "
    "form.  Source format is irrelevant.\n"
    "  4. For dates: today's date is provided in the user prompt.  A "
    "date earlier than today is in the PAST.  Do not call past dates "
    "'future'.  Only flag a date as future if it is strictly greater "
    "than today.\n"
    "  5. Editorial disagreement is not an issue.  If the row-builder "
    "mapped 'cognitive warfare' to CBRN_Domain_Primary=Enabling and "
    "you would have chosen differently, that is not a defect.  Flag "
    "only outright contradictions of source content.\n\n"
    "Severity scale:\n"
    "- hallucination: value invented; no support in any member.\n"
    "- unsupported:   value contradicts the source.  Heuristic-derived "
    "values for inferential fields are NOT unsupported.\n"
    "- enum_mismatch: value populated and NOT in the canonical lookup "
    "list verbatim.\n"
    "- date_format:   FINAL value not ISO YYYY-MM-DD.\n"
    "- note:          minor / informational.  Use sparingly.\n\n"
    "Return JSON with this exact shape:\n"
    "{\n"
    '  "verdict": "clean" | "flagged",\n'
    '  "issues": [\n'
    '    {\n'
    '      "field": "<canonical_name>",\n'
    '      "severity": "<one of the five>",\n'
    '      "issue": "<one sentence>",\n'
    '      "source_quote": "<short verbatim snippet or empty>"\n'
    '    }\n'
    "  ]\n"
    "}\n"
    "If everything checks out, return verdict=clean and issues=[]."
)


# Deterministic noise filter — drop unsupported issues whose own text
# admits the value is a reasonable inference. Belt-and-suspenders for
# anti-noise rule #1, which Haiku violates ~30% of the time.
_SELF_FLAG_RE = re.compile(
    r"\b("
    r"reasonable\s+default|"
    r"reasonable\s+given|"
    r"reasonable\s+inference|"
    r"is\s+reasonable|"
    r"is\s+a\s+defensible|"
    r"defensible\s+inference|"
    r"consistent\s+with|"
    r"typical\s+(?:default|inference|audit)|"
    r"reasonable\s+to\s+infer"
    r")\b",
    re.IGNORECASE,
)

# Inferential fields where unsupported flags require a contradiction,
# not absence of an explicit quote. Used to drop unsupported issues
# whose source_quote is empty AND issue text doesn't mention a
# contradiction keyword.
_INFERENTIAL_FIELDS = frozenset({
    "Public_Visibility", "Classification_Level", "Operational_Domain",
    "CBRN_Domain_Primary", "CBRN_Domain_Secondary",
    "Supported_Capability_Primary", "Supported_Capability_Secondary",
    "DOTMLPFI_Relevance", "Theme_1", "Theme_2",
    "Project_Type", "Funding_Model", "Status",
})
_CONTRADICTION_RE = re.compile(
    r"\b(contradict|conflict|wrong|incorrect|mismatch|disagree|differs)\b",
    re.IGNORECASE,
)


@dataclass
class CorrectnessResult:
    rows_in: int = 0
    rows_checked: int = 0
    rows_flagged: int = 0
    issues_total: int = 0
    skipped: list[dict[str, Any]] = field(default_factory=list)
    sidecar_path: str = ""
    detail: str = ""


def check_run(ctx) -> CorrectnessResult:
    rows_dir = ctx.run_dir / "rows"
    merged_dir = ctx.run_dir / "merged"
    reports_dir = ctx.run_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)

    if not rows_dir.exists():
        return CorrectnessResult(detail="no rows/ dir; nothing to check")

    row_files = sorted(rows_dir.glob("M-*.json"))
    if not row_files:
        return CorrectnessResult(detail="no rows/M-*.json; nothing to check")

    schema_doc = json.loads(CANONICAL_SCHEMA_PATH.read_text(encoding="utf-8"))
    canonical_columns = schema_doc["sheets"]["Projects_Register"]["columns"]
    lookups = schema_doc.get("lookups", {})

    model = (
        os.environ.get("CBRN_CORRECTNESS_MODEL", "").strip() or DEFAULT_MODEL
    )

    result = CorrectnessResult(rows_in=len(row_files))
    verdicts: list[dict[str, Any]] = []

    for rp in row_files:
        try:
            row_doc = json.loads(rp.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            result.skipped.append({"row_file": rp.name, "error": str(exc)})
            continue

        merge_id = row_doc.get("merge_id") or rp.stem
        merged_path = merged_dir / f"{merge_id}.json"
        members: list[dict[str, Any]] = []
        if merged_path.exists():
            try:
                group = json.loads(merged_path.read_text(encoding="utf-8"))
                members = group.get("members", [])
            except (OSError, ValueError):
                members = []

        try:
            verdict = _check_one(
                ctx, row_doc, members, canonical_columns, lookups, model,
            )
        except ClaudeKeyMissing:
            raise
        except Exception as exc:  # noqa: BLE001
            ctx.log.warning(
                "[correctness] failed on %s: %s", merge_id, exc,
            )
            result.skipped.append({"row_file": rp.name, "error": str(exc)})
            continue

        # The prompt says "only flag populated fields" but the model
        # frequently flags null fields anyway (~72% of enum_mismatch
        # noise observed on Haiku).  Enforce the rule deterministically.
        # Also drop self-admitted "reasonable" unsupported flags and
        # unsupported flags on inferential fields that lack a
        # contradiction keyword (auditor over-firing on inference).
        row_fields = row_doc.get("fields", {}) or {}
        issues = [
            i for i in verdict.get("issues", [])
            if isinstance(i, dict)
            and i.get("severity") in VALID_SEVERITIES
            and row_fields.get(i.get("field")) not in (None, "", [])
            and not _is_noise(i)
        ]
        is_flagged = (
            verdict.get("verdict") == "flagged" or bool(issues)
        )
        if not issues:
            # Re-clean the verdict if the filter cleared every issue.
            is_flagged = False
        result.rows_checked += 1
        if is_flagged:
            result.rows_flagged += 1
            result.issues_total += len(issues)

        verdicts.append({
            "merge_id": merge_id,
            "record_id": row_doc.get("fields", {}).get("Record_ID"),
            "project_title": row_doc.get("fields", {}).get("Project_Title"),
            "verdict": "flagged" if is_flagged else "clean",
            "issues": issues,
        })

    (reports_dir / "correctness.json").write_text(
        json.dumps(
            {"model": model, "verdicts": verdicts}, indent=2, ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    sidecar = _write_sidecar(ctx, verdicts)
    result.sidecar_path = str(sidecar) if sidecar else ""

    bs = ctx.budget.summary()
    parts = [
        f"{result.rows_checked}/{result.rows_in} rows checked",
        f"{result.rows_flagged} flagged ({result.issues_total} issue(s))",
        f"AI ${bs['ai_usd_spent']:.4f}, {bs['ai_calls']} calls cumulative",
    ]
    if result.skipped:
        parts.append(f"{len(result.skipped)} skipped")
    if sidecar:
        parts.append(f"sidecar={sidecar.name}")
    result.detail = "; ".join(parts)
    return result


def _check_one(
    ctx,
    row_doc: dict[str, Any],
    members: list[dict[str, Any]],
    canonical_columns: list[dict[str, Any]],
    lookups: dict[str, Any],
    model: str,
) -> dict[str, Any]:
    user = _build_user_prompt(row_doc, members, canonical_columns, lookups)
    resp = call_json(ctx, system=SYSTEM_PROMPT, user=user, model=model)
    if not isinstance(resp.parsed, dict):
        raise ValueError("model did not return a JSON object")
    return resp.parsed


def _build_user_prompt(
    row_doc: dict[str, Any],
    members: list[dict[str, Any]],
    canonical_columns: list[dict[str, Any]],
    lookups: dict[str, Any],
) -> str:
    schema_block = []
    needed_lookups: set[str] = set()
    for c in canonical_columns:
        line = f"- {c['name']} ({c['type']})"
        if c.get("lookup"):
            line += f"  [enum: {c['lookup']}]"
            needed_lookups.add(c["lookup"])
        schema_block.append(line)

    lookups_block = []
    for lk in sorted(needed_lookups):
        v = lookups.get(lk)
        if isinstance(v, (list, dict)):
            lookups_block.append(f"{lk}: {json.dumps(v)}")

    members_block = json.dumps(
        [
            {
                "layer": m.get("layer"),
                "source_id": m.get("source_id"),
                "path": m.get("path"),
                "data": _trim_member_data(m.get("data", {})),
            }
            for m in members
        ],
        indent=2, ensure_ascii=False,
    )

    row_block = json.dumps(
        {
            "fields": row_doc.get("fields", {}),
            "_provenance": row_doc.get("_provenance", {}),
            "_unresolved": row_doc.get("_unresolved", []),
        },
        indent=2, ensure_ascii=False,
    )

    today_iso = _dt.date.today().isoformat()
    return (
        f"merge_id: {row_doc.get('merge_id')}\n"
        f"today: {today_iso}  "
        f"(use this for any 'past vs future' date check)\n\n"
        f"Canonical schema ({len(canonical_columns)} fields):\n"
        + "\n".join(schema_block)
        + "\n\nLookup lists used by enum fields above:\n"
        + "\n".join(lookups_block)
        + f"\n\nSynthesised row to audit:\n{row_block}\n\n"
        f"Source members the row was built from "
        f"({len(members)}):\n{members_block}\n\n"
        "Return the JSON verdict now."
    )


def _is_noise(issue: dict[str, Any]) -> bool:
    """True if a model-flagged issue is auditor noise we drop."""
    text = (issue.get("issue") or "")
    if _SELF_FLAG_RE.search(text):
        return True
    field_name = issue.get("field")
    sev = issue.get("severity")
    if (
        sev == "unsupported"
        and field_name in _INFERENTIAL_FIELDS
        and not _CONTRADICTION_RE.search(text)
    ):
        return True
    return False


def _write_sidecar(ctx, verdicts: list[dict[str, Any]]):
    """Write _review.xlsx next to the dated XLSX.  None if no flags."""
    flagged = [v for v in verdicts if v["verdict"] == "flagged"]
    if not flagged:
        return None

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    sidecar_path = OUTPUT_DIR / (ctx.output_path.stem + "_review.xlsx")

    wb = Workbook()
    ws = wb.active
    ws.title = "Correctness_Review"
    ws.append([
        "merge_id", "Record_ID", "Project_Title",
        "field", "severity", "issue", "source_quote",
    ])
    for v in flagged:
        for issue in v["issues"]:
            ws.append([
                v["merge_id"],
                v.get("record_id"),
                v.get("project_title"),
                issue.get("field"),
                issue.get("severity"),
                issue.get("issue"),
                issue.get("source_quote"),
            ])
    wb.save(sidecar_path)
    wb.close()
    return sidecar_path
