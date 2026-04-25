"""Deterministic bias gate driver.

Reads each ``rows/M-*.json`` produced by the row-builder, applies the
five blocking checks, writes:

  * ``reports/bias.json``           — per-row verdict (pass/blocked + reasons)
  * ``reports/bias_passed_ids.json``— allow-list consumed by the writer
  * ``outputs/<dated>_bias_blocked.xlsx`` — operator-facing sidecar
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from openpyxl import Workbook

from src.paths import CONFIG_DIR, OUTPUT_DIR

BLOCKLIST_PATH = CONFIG_DIR / "bias_country_blocklist.json"

CLASSIFICATION_BLOCKED = {
    "Restricted", "Confidential", "Secret", "Top Secret",
}
CLASSIFICATION_PUBLIC_OK = {None, "", "Public"}

MANDATORY_FIELDS = ("Project_Title",)

PII_TEXT_FIELDS = (
    "Project_Title", "Project_Summary", "Objective", "Notes",
    "Lead_Organisation/Country", "Other_Participants_Short",
)

# Word-boundary email; permissive but anchored on @.
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[A-Za-z]{2,}\b")
# Title + capitalised forename + capitalised surname (multi-part allowed).
_NAMED_PERSON_RE = re.compile(
    r"\b(?:Mr|Mrs|Ms|Dr|Prof|Professor)\.?\s+"
    r"[A-Z][A-Za-z'\-]+(?:\s+[A-Z][A-Za-z'\-]+)+\b"
)

COUNTRY_FIELDS = (
    "Lead_Organisation/Country", "Other_Participants_Short",
)


@dataclass
class BiasResult:
    rows_in: int = 0
    rows_passed: int = 0
    rows_blocked: int = 0
    blocks_by_check: dict[str, int] = field(default_factory=dict)
    sidecar_path: str = ""
    detail: str = ""


def check_run(ctx) -> BiasResult:
    rows_dir = ctx.run_dir / "rows"
    reports_dir = ctx.run_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)

    if not rows_dir.exists():
        return BiasResult(detail="no rows/ dir; nothing to gate")

    row_files = sorted(rows_dir.glob("M-*.json"))
    if not row_files:
        return BiasResult(detail="no rows/M-*.json; nothing to gate")

    blocklist = _compile_country_blocklist()

    result = BiasResult(rows_in=len(row_files))
    verdicts: list[dict[str, Any]] = []
    passed_ids: list[str] = []

    for rp in row_files:
        try:
            doc = json.loads(rp.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            ctx.log.warning("[bias] cannot read %s: %s", rp.name, exc)
            # Treat unreadable rows as blocked — fail-safe.
            verdicts.append({
                "merge_id": rp.stem,
                "record_id": None,
                "project_title": None,
                "verdict": "blocked",
                "failures": [{"check": "row_unreadable", "reason": str(exc)}],
            })
            result.rows_blocked += 1
            result.blocks_by_check["row_unreadable"] = (
                result.blocks_by_check.get("row_unreadable", 0) + 1
            )
            continue

        fields_doc = doc.get("fields") or {}
        if not isinstance(fields_doc, dict):
            fields_doc = {}

        failures = _evaluate(fields_doc, blocklist)
        merge_id = doc.get("merge_id") or rp.stem
        if failures:
            result.rows_blocked += 1
            for f in failures:
                result.blocks_by_check[f["check"]] = (
                    result.blocks_by_check.get(f["check"], 0) + 1
                )
            verdict = "blocked"
        else:
            result.rows_passed += 1
            passed_ids.append(merge_id)
            verdict = "pass"

        verdicts.append({
            "merge_id": merge_id,
            "record_id": fields_doc.get("Record_ID"),
            "project_title": fields_doc.get("Project_Title"),
            "verdict": verdict,
            "failures": failures,
        })

    (reports_dir / "bias.json").write_text(
        json.dumps({"verdicts": verdicts}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    (reports_dir / "bias_passed_ids.json").write_text(
        json.dumps({"merge_ids": passed_ids}, indent=2),
        encoding="utf-8",
    )

    sidecar = _write_sidecar(ctx, verdicts)
    result.sidecar_path = str(sidecar) if sidecar else ""

    parts = [
        f"{result.rows_in} row(s) checked",
        f"{result.rows_passed} passed",
        f"{result.rows_blocked} blocked",
    ]
    if result.blocks_by_check:
        parts.append(
            "(" + ", ".join(
                f"{k}={v}" for k, v in sorted(result.blocks_by_check.items())
            ) + ")"
        )
    if sidecar:
        parts.append(f"sidecar={sidecar.name}")
    result.detail = "; ".join(parts)
    return result


# ── Checks ───────────────────────────────────────────────────────────
def _evaluate(
    fields_doc: dict[str, Any],
    blocklist: list[tuple[str, re.Pattern[str]]],
) -> list[dict[str, str]]:
    failures: list[dict[str, str]] = []

    # 1. classification ceiling
    classification = fields_doc.get("Classification_Level")
    if isinstance(classification, str) and classification in CLASSIFICATION_BLOCKED:
        failures.append({
            "check": "classification_ceiling",
            "reason": f"Classification_Level={classification!r} exceeds publishable ceiling",
        })

    # 2. visibility consistency
    pv_raw = fields_doc.get("Public_Visibility")
    pv = pv_raw.strip().lower() if isinstance(pv_raw, str) else ""
    if pv == "yes" and classification not in CLASSIFICATION_PUBLIC_OK:
        failures.append({
            "check": "visibility_inconsistent",
            "reason": (
                f"Public_Visibility=Yes but Classification_Level="
                f"{classification!r}"
            ),
        })

    # 3. mandatory completeness
    missing = [
        f for f in MANDATORY_FIELDS
        if not _is_populated(fields_doc.get(f))
    ]
    if missing:
        failures.append({
            "check": "mandatory_missing",
            "reason": "missing: " + ", ".join(missing),
        })

    # 4. PII leakage
    pii_hits: list[str] = []
    for f in PII_TEXT_FIELDS:
        v = fields_doc.get(f)
        if not isinstance(v, str) or not v:
            continue
        if _EMAIL_RE.search(v):
            pii_hits.append(f"{f}:email")
        if _NAMED_PERSON_RE.search(v):
            pii_hits.append(f"{f}:named_person")
    if pii_hits:
        failures.append({
            "check": "pii_leakage",
            "reason": "; ".join(pii_hits),
        })

    # 5. country of concern
    coc_hits: list[str] = []
    for f in COUNTRY_FIELDS:
        v = fields_doc.get(f)
        if not isinstance(v, str) or not v:
            continue
        for label, pattern in blocklist:
            if pattern.search(v):
                coc_hits.append(f"{f}:{label}")
                break  # one hit per field is enough
    if coc_hits:
        failures.append({
            "check": "country_of_concern",
            "reason": "; ".join(coc_hits),
        })

    return failures


def _is_populated(v: Any) -> bool:
    if v is None:
        return False
    if isinstance(v, str):
        return bool(v.strip())
    if isinstance(v, (list, dict)):
        return bool(v)
    return True


# ── Helpers ──────────────────────────────────────────────────────────
def _compile_country_blocklist() -> list[tuple[str, re.Pattern[str]]]:
    """Read the JSON config and return [(label, compiled_regex), ...]."""
    if not BLOCKLIST_PATH.exists():
        return []
    doc = json.loads(BLOCKLIST_PATH.read_text(encoding="utf-8"))
    out: list[tuple[str, re.Pattern[str]]] = []
    for entry in doc.get("countries", []):
        label = entry.get("name")
        aliases = entry.get("aliases") or []
        if not label or not aliases:
            continue
        pattern = "|".join(re.escape(a) for a in aliases)
        out.append((
            label,
            re.compile(rf"(?<![A-Za-z])(?:{pattern})(?![A-Za-z])", re.IGNORECASE),
        ))
    return out


def _write_sidecar(ctx, verdicts: list[dict[str, Any]]):
    blocked = [v for v in verdicts if v["verdict"] == "blocked"]
    if not blocked:
        return None

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / (ctx.output_path.stem + "_bias_blocked.xlsx")

    wb = Workbook()
    ws = wb.active
    ws.title = "Bias_Blocked"
    ws.append([
        "merge_id", "Record_ID", "Project_Title",
        "check_failed", "reason",
    ])
    for v in blocked:
        for f in v["failures"]:
            ws.append([
                v["merge_id"],
                v.get("record_id"),
                v.get("project_title"),
                f.get("check"),
                f.get("reason"),
            ])
    wb.save(path)
    wb.close()
    return path
