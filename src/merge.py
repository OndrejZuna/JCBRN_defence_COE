"""Merger driver — union-find over (DOI, URL, fuzzy-title) signals.

For 1000-ish records the all-pairs comparison is < 1 s with rapidfuzz,
so we skip blocking and keep the code simple.  If runs ever grow past
~10K records, add a bigram-prefix blocker.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from rapidfuzz import fuzz

TITLE_MATCH_THRESHOLD = 92  # rapidfuzz token_set_ratio out of 100


# ── Public entry point ───────────────────────────────────────────────
@dataclass
class MergeResult:
    inputs: int = 0
    groups: int = 0
    singletons: int = 0
    merged_pairs: int = 0
    detail: str = ""


def merge_run(ctx) -> MergeResult:
    raw_root = ctx.run_dir / "raw"
    ingested_root = ctx.run_dir / "ingested"
    out_root = ctx.run_dir / "merged"
    out_root.mkdir(parents=True, exist_ok=True)

    members: list[_Member] = []
    members.extend(_load_dir(raw_root, layer="raw"))
    members.extend(_load_dir(ingested_root, layer="ingested"))

    result = MergeResult(inputs=len(members))
    if not members:
        result.detail = "no raw/ or ingested/ records to merge"
        return result

    uf = _UnionFind(len(members))
    pair_signals: dict[tuple[int, int], list[str]] = {}

    # ── Exact DOI / URL signals (cheap, deterministic) ──────────────
    by_doi: dict[str, list[int]] = {}
    by_url: dict[str, list[int]] = {}
    for i, m in enumerate(members):
        for doi in m.dois:
            by_doi.setdefault(doi.lower(), []).append(i)
        for url in m.urls:
            by_url.setdefault(url, []).append(i)

    for ids in by_doi.values():
        for i, j in _pairs(ids):
            uf.union(i, j)
            pair_signals.setdefault(_pair_key(i, j), []).append("doi_exact")
    for ids in by_url.values():
        for i, j in _pairs(ids):
            uf.union(i, j)
            pair_signals.setdefault(_pair_key(i, j), []).append("url_exact")

    # ── Fuzzy title signal ──────────────────────────────────────────
    titled_idx = [i for i, m in enumerate(members) if m.title_norm]
    for a in range(len(titled_idx)):
        i = titled_idx[a]
        ti = members[i].title_norm
        for b in range(a + 1, len(titled_idx)):
            j = titled_idx[b]
            if uf.find(i) == uf.find(j):
                continue  # already merged via DOI/URL — skip the cost
            tj = members[j].title_norm
            score = fuzz.token_set_ratio(ti, tj)
            if score >= TITLE_MATCH_THRESHOLD:
                uf.union(i, j)
                pair_signals.setdefault(_pair_key(i, j), []).append(
                    f"title_fuzzy={score}"
                )

    # ── Emit one merged record per group ────────────────────────────
    groups: dict[int, list[int]] = {}
    for i in range(len(members)):
        groups.setdefault(uf.find(i), []).append(i)

    for new_idx, (_root, member_idxs) in enumerate(
        sorted(groups.items(), key=lambda kv: kv[1][0]), start=1,
    ):
        merge_id = f"M-{new_idx:05d}"
        # Collect signals across all member-pairs in this group.
        signals: set[str] = set()
        for i, j in _pairs(member_idxs):
            for sig in pair_signals.get(_pair_key(i, j), ()):
                signals.add(sig)
        if len(member_idxs) > 1:
            result.merged_pairs += len(member_idxs) - 1
        else:
            result.singletons += 1

        merged = {
            "merge_id": merge_id,
            "member_count": len(member_idxs),
            "merge_signals": sorted(signals),
            "members": [
                {
                    "layer": members[i].layer,
                    "source_id": members[i].source_id,
                    "path": str(members[i].path.relative_to(ctx.run_dir)),
                    "title_used_for_match": members[i].title_norm or None,
                    "data": members[i].data,
                }
                for i in member_idxs
            ],
        }
        (out_root / f"{merge_id}.json").write_text(
            json.dumps(merged, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    result.groups = len(groups)
    result.detail = (
        f"{result.inputs} input record(s) -> {result.groups} group(s) "
        f"({result.merged_pairs} merge(s), {result.singletons} singleton(s))"
    )
    return result


# ── Member loading + key extraction ──────────────────────────────────
@dataclass
class _Member:
    path: Path
    layer: str           # "raw" or "ingested"
    source_id: str
    data: dict[str, Any]
    title_norm: str = ""
    urls: list[str] = field(default_factory=list)
    dois: list[str] = field(default_factory=list)


_NON_RECORD = {"_index.json"}


def _load_dir(root: Path, *, layer: str) -> Iterable[_Member]:
    if not root.exists():
        return []
    out: list[_Member] = []
    for source_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for path in sorted(source_dir.glob("*.json")):
            if path.name in _NON_RECORD:
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            out.append(_Member(
                path=path,
                layer=layer,
                source_id=str(data.get("source_id") or source_dir.name),
                data=data,
                title_norm=_extract_title_norm(data),
                urls=_extract_urls(data),
                dois=_extract_dois(data),
            ))
    return out


_PUNCT_RE = re.compile(r"[^\w\s-]+", re.UNICODE)
_WS_RE = re.compile(r"\s+")


def _normalise_title(title: str) -> str:
    if not title:
        return ""
    t = _PUNCT_RE.sub(" ", title).lower().strip()
    t = _WS_RE.sub(" ", t)
    return t


def _extract_title_norm(rec: dict[str, Any]) -> str:
    # Ingested records: explicit canonical field.
    cf = rec.get("canonical_fields")
    if isinstance(cf, dict):
        for key in ("Project_Title", "Acronym"):
            v = cf.get(key)
            if isinstance(v, str) and v.strip():
                return _normalise_title(v)
    # Enriched HTML/seed: meta block.
    meta = rec.get("meta")
    if isinstance(meta, dict):
        for key in ("og:title", "title"):
            v = meta.get(key)
            if isinstance(v, str) and v.strip():
                return _normalise_title(v)
    # CORDIS / OpenAIRE shape.
    title = rec.get("title")
    if isinstance(title, dict):
        v = title.get("$")
        if isinstance(v, str) and v.strip():
            return _normalise_title(v)
    if isinstance(title, str) and title.strip():
        return _normalise_title(title)
    # Listing/seed note as last-resort fingerprint.
    for key in ("listing_note", "seed_note"):
        v = rec.get(key)
        if isinstance(v, str) and v.strip():
            return _normalise_title(v)
    return ""


def _extract_urls(rec: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for key in ("fetched_url", "detail_url", "seed_url"):
        v = rec.get(key)
        if isinstance(v, str) and v.strip():
            out.append(v.strip())
    cf = rec.get("canonical_fields")
    if isinstance(cf, dict):
        v = cf.get("Website_or_Source_URL")
        if isinstance(v, str) and v.strip():
            out.append(v.strip())
    # Dedupe while preserving order.
    seen: set[str] = set()
    unique: list[str] = []
    for u in out:
        if u not in seen:
            seen.add(u)
            unique.append(u)
    return unique


_DOI_RE = re.compile(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+")


def _extract_dois(rec: dict[str, Any]) -> list[str]:
    found: list[str] = []
    # Scan URL-bearing fields too — many records carry doi.org/... links.
    for key in ("fetched_url", "detail_url", "seed_url"):
        v = rec.get(key)
        if isinstance(v, str):
            for m in _DOI_RE.finditer(v):
                found.append(m.group(0).rstrip(".,);]"))
    seen: set[str] = set()
    unique: list[str] = []
    for d in found:
        k = d.lower()
        if k not in seen:
            seen.add(k)
            unique.append(d)
    return unique


# ── Union-find ───────────────────────────────────────────────────────
class _UnionFind:
    def __init__(self, n: int) -> None:
        self._parent = list(range(n))
        self._rank = [0] * n

    def find(self, i: int) -> int:
        while self._parent[i] != i:
            self._parent[i] = self._parent[self._parent[i]]  # path compression
            i = self._parent[i]
        return i

    def union(self, i: int, j: int) -> None:
        ri, rj = self.find(i), self.find(j)
        if ri == rj:
            return
        if self._rank[ri] < self._rank[rj]:
            ri, rj = rj, ri
        self._parent[rj] = ri
        if self._rank[ri] == self._rank[rj]:
            self._rank[ri] += 1


# ── Misc ─────────────────────────────────────────────────────────────
def _pair_key(i: int, j: int) -> tuple[int, int]:
    return (i, j) if i < j else (j, i)


def _pairs(ids: list[int]) -> Iterable[tuple[int, int]]:
    for a in range(len(ids)):
        for b in range(a + 1, len(ids)):
            yield ids[a], ids[b]
