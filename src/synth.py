"""Row-builder driver — one Claude call per merge group.

Default model: Haiku 4.5 (cheap, structured-extraction quality is
adequate when the prompt enumerates the schema + lookups explicitly).
The model is overridable via ``CBRN_ROWBUILD_MODEL`` env var if you
want to spend Sonnet/Opus dollars on a particular run.

Per-group failures (model returns malformed JSON, API hiccup, etc.)
are logged and skipped — the writer just won't see that group.
The row-builder never halts the run.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

from src.claude import DEFAULT_MODEL, ClaudeKeyMissing, call_json
from src.paths import CONFIG_DIR

CANONICAL_SCHEMA_PATH = CONFIG_DIR / "CBRN_Database_Mapping.json"

SYSTEM_PROMPT = (
    "You are a data-curation assistant for a CBRN (Chemical, "
    "Biological, Radiological, Nuclear) research project database.  "
    "Given (a) a canonical 29-column schema with field types and "
    "lookup lists, and (b) a merged record group containing data "
    "from one or more contributing sources, produce a single "
    "canonical row that best represents the project.\n\n"
    "Rules — these are mandatory:\n"
    "1. NEVER invent facts.  If a field cannot be derived from any "
    "member, return null and list the field in _unresolved.\n"
    "2. For enum fields, use ONLY a value that appears VERBATIM in "
    "the provided lookup list.  Do NOT echo the source value if it "
    "is not in the list (e.g. NATO codes like 'HFM', 'RTG', 'NU', "
    "'NS', 'UU', or status words like 'Active', 'Awaiting "
    "Publication').  Do NOT invent close-sounding values.  When the "
    "source value has no canonical equivalent: if the lookup list "
    "contains 'Other', use 'Other' (and explain in Notes when "
    "useful); otherwise return null and add an entry to _unresolved "
    "like: \"<field>: source value '<verbatim>' has no canonical mapping\".\n"
    "3. For mandatory (blue) fields, do your best with what you have; "
    "use null only if truly nothing applies.\n"
    "4. For dates, prefer ISO YYYY-MM-DD.  Convert from any source "
    "format.  Year-only is acceptable as YYYY-01-01 with a note in "
    "_unresolved.\n"
    "5. For Project_Title, prefer the longest authoritative version "
    "from the source organisation; do not paraphrase.\n"
    "6. For Project_Summary, write 1-3 sentences synthesising what the "
    "project does, grounded strictly in the member data.\n"
    "7. Cite provenance: for each populated field, include the source "
    "member layer + path that supplied it.\n\n"
    "Return JSON with this exact shape:\n"
    "{\n"
    '  "fields": { "<canonical_name>": <value or null>, ... },\n'
    '  "_provenance": { "<canonical_name>": "<member-path>", ... },\n'
    '  "_unresolved": ["<canonical_name>: <reason>", ...]\n'
    "}\n"
    "Include every canonical field name as a key in `fields` "
    "(use null if unknown)."
)


@dataclass
class RowBuildResult:
    groups_in: int = 0
    rows_written: int = 0
    title_fallbacks: int = 0
    skipped: list[dict[str, Any]] = field(default_factory=list)
    detail: str = ""


def build_run(ctx) -> RowBuildResult:
    merged_dir = ctx.run_dir / "merged"
    rows_dir = ctx.run_dir / "rows"
    rows_dir.mkdir(parents=True, exist_ok=True)

    if not merged_dir.exists():
        return RowBuildResult(detail="no merged/ dir; nothing to build")

    schema_doc = json.loads(CANONICAL_SCHEMA_PATH.read_text(encoding="utf-8"))
    canonical_columns = schema_doc["sheets"]["Projects_Register"]["columns"]
    lookups = schema_doc.get("lookups", {})

    model = os.environ.get("CBRN_ROWBUILD_MODEL", "").strip() or DEFAULT_MODEL

    merged_files = sorted(merged_dir.glob("M-*.json"))
    result = RowBuildResult(groups_in=len(merged_files))
    if not merged_files:
        result.detail = "no merge groups in merged/"
        return result

    for path in merged_files:
        try:
            group = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            ctx.log.warning("[rowbuild] cannot read %s: %s", path.name, exc)
            result.skipped.append({"group": path.name, "error": str(exc)})
            continue

        try:
            row = _build_one(ctx, group, canonical_columns, lookups, model)
        except ClaudeKeyMissing:
            raise  # catastrophic — bubble to stage handler
        except Exception as exc:  # noqa: BLE001
            ctx.log.warning(
                "[rowbuild] failed on %s: %s", group.get("merge_id"), exc,
            )
            result.skipped.append(
                {"group": group.get("merge_id", path.name), "error": str(exc)}
            )
            continue

        out = {
            "merge_id": group["merge_id"],
            "model": model,
            "member_count": group.get("member_count"),
            "merge_signals": group.get("merge_signals", []),
            "fields": row.get("fields", {}),
            "_provenance": row.get("_provenance", {}),
            "_unresolved": row.get("_unresolved", []),
        }
        if _apply_title_fallback(out, group.get("members", [])):
            result.title_fallbacks += 1
        (rows_dir / f"{group['merge_id']}.json").write_text(
            json.dumps(out, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        result.rows_written += 1

    bs = ctx.budget.summary()
    parts = [
        f"{result.rows_written}/{result.groups_in} rows built",
        f"{len(result.skipped)} skipped",
        f"AI ${bs['ai_usd_spent']:.4f}, {bs['ai_calls']} calls",
    ]
    if result.title_fallbacks:
        parts.append(f"{result.title_fallbacks} title-fallback(s)")
    result.detail = "(" + "; ".join(parts) + ")"
    return result


def _build_one(
    ctx,
    group: dict[str, Any],
    canonical_columns: list[dict[str, Any]],
    lookups: dict[str, Any],
    model: str,
) -> dict[str, Any]:
    user = _build_user_prompt(group, canonical_columns, lookups)
    resp = call_json(ctx, system=SYSTEM_PROMPT, user=user, model=model)
    if not isinstance(resp.parsed, dict):
        raise ValueError("model did not return a JSON object")
    return resp.parsed


def _build_user_prompt(
    group: dict[str, Any],
    canonical_columns: list[dict[str, Any]],
    lookups: dict[str, Any],
) -> str:
    schema_block = []
    for c in canonical_columns:
        line = f"- {c['name']} ({c['type']}, {c['tier']})"
        lk_name = c.get("lookup")
        if lk_name:
            v = lookups.get(lk_name)
            if isinstance(v, list):
                allowed = json.dumps(v, ensure_ascii=False)
                line += (
                    f"  [enum {lk_name} — allowed values, use one VERBATIM "
                    f"or null: {allowed}]"
                )
            elif isinstance(v, dict):
                line += f"  [enum {lk_name}: {json.dumps(v, ensure_ascii=False)}]"
            else:
                line += f"  [enum: {lk_name}]"
        line += f": {c.get('description', '')}"
        schema_block.append(line)

    members_block = json.dumps(
        [
            {
                "layer": m.get("layer"),
                "source_id": m.get("source_id"),
                "path": m.get("path"),
                "data": _trim_member_data(m.get("data", {})),
            }
            for m in group.get("members", [])
        ],
        indent=2, ensure_ascii=False,
    )

    return (
        f"merge_id: {group.get('merge_id')}\n"
        f"merge_signals: {group.get('merge_signals')}\n\n"
        f"Canonical schema ({len(canonical_columns)} fields). "
        f"Allowed enum values are listed inline; use null when the "
        f"source has no canonical match:\n"
        + "\n".join(schema_block)
        + f"\n\nMember records in this group ({group.get('member_count')}):\n"
        + members_block
        + "\n\nReturn the JSON object now."
    )


def _apply_title_fallback(
    out: dict[str, Any],
    members: list[dict[str, Any]],
) -> bool:
    """Populate Project_Title from member metadata if model returned null.

    Walks the members in order, picks the longest title-like string from
    ``meta.og:title`` / ``meta.title`` (with trailing site-name stripped)
    / top-level ``data.title`` / ``title_used_for_match``.  Records the
    fallback in ``_provenance`` and ``Notes``, and removes any
    ``Project_Title:`` entry from ``_unresolved``.

    Returns True if a fallback Title was applied, False otherwise.
    """
    fields = out.get("fields") or {}
    if fields.get("Project_Title"):
        return False
    if not members:
        return False

    candidates: list[tuple[str, str]] = []  # (title, source_path)
    for m in members:
        data = m.get("data") or {}
        meta = data.get("meta") or {} if isinstance(data, dict) else {}
        path = m.get("path") or m.get("source_id") or "?"
        # priority: og:title > title (stripped) > data.title > title_used_for_match
        og = meta.get("og:title") if isinstance(meta, dict) else None
        if isinstance(og, str) and og.strip():
            candidates.append((og.strip(), f"{path} meta.og:title"))
        meta_title = meta.get("title") if isinstance(meta, dict) else None
        if isinstance(meta_title, str) and meta_title.strip():
            site = meta.get("og:site_name") if isinstance(meta, dict) else None
            stripped = _strip_site_suffix(meta_title, site)
            if stripped:
                candidates.append((stripped, f"{path} meta.title"))
        top = data.get("title") if isinstance(data, dict) else None
        if isinstance(top, str) and top.strip():
            candidates.append((top.strip(), f"{path} data.title"))
        match = m.get("title_used_for_match")
        if isinstance(match, str) and match.strip():
            candidates.append((match.strip(), f"{path} title_used_for_match"))

    if not candidates:
        return False

    # prefer the longest non-trivial candidate (acronyms only as last resort)
    candidates.sort(key=lambda t: (-len(t[0]), t[0]))
    chosen, src_path = candidates[0]

    fields["Project_Title"] = chosen
    out["fields"] = fields

    prov = out.get("_provenance") or {}
    prov["Project_Title"] = f"fallback: {src_path}"
    out["_provenance"] = prov

    unresolved = [
        u for u in (out.get("_unresolved") or [])
        if not (isinstance(u, str) and u.lower().startswith("project_title:"))
    ]
    out["_unresolved"] = unresolved

    note_line = (
        f"Project_Title populated by deterministic fallback from "
        f"{src_path}; source provides no expanded title."
    )
    existing_notes = fields.get("Notes")
    if isinstance(existing_notes, str) and existing_notes.strip():
        fields["Notes"] = existing_notes.rstrip() + " | " + note_line
    else:
        fields["Notes"] = note_line
    return True


def _strip_site_suffix(title: str, site_name: str | None) -> str:
    """Drop a trailing ' | <site>' or ' - <site>' suffix from page titles."""
    t = title.strip()
    if not t:
        return ""
    if site_name and isinstance(site_name, str):
        site = site_name.strip()
        for sep in (" | ", " - ", " — ", " – "):
            tail = sep + site
            if t.endswith(tail):
                return t[: -len(tail)].strip()
    # generic strip: " | something" tail (only if pipe present and short
    # tail looks like a site name, i.e., <= 30 chars and no further pipe)
    if " | " in t:
        head, _, tail = t.rpartition(" | ")
        if head and tail and len(tail) <= 30 and " | " not in tail:
            return head.strip()
    return t


# Keep the per-member fields the synthesiser actually uses — IDs,
# scrape provenance, page meta, and the canonical/unmapped maps from
# the drop-folder mapper. Everything else (raw HTML, full text, large
# nested blobs) is dropped to keep the prompt within token budget.
def _trim_member_data(data: dict[str, Any]) -> dict[str, Any]:
    keep_top = {
        "source_id", "source_file", "sheet",
        "seed_url", "seed_note", "listing_note",
        "detail_url", "fetched_url", "http_status", "content_type",
        "code", "title",
        "canonical_fields", "unmapped_fields",
    }
    out: dict[str, Any] = {}
    for k, v in data.items():
        if k in keep_top:
            out[k] = v
    if isinstance(data.get("meta"), dict):
        out["meta"] = data["meta"]
    return out
