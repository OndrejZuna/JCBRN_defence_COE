"""XLSX reader + header-row heuristic.

Input XLSX files come from many sources and often have a few rows of
preamble (title banner, blank rows, merged cells) before the real
header.  We look for the first row whose cells are mostly short
strings and whose subsequent rows are mostly non-empty — that's our
header.

The reader returns structured ``SheetSample`` / ``SheetRecords``
objects; the mapper stage consumes only the sample, while the driver
applies the Claude-produced mapping to every row returned by
:func:`iter_records`.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from openpyxl import load_workbook

MAX_HEADER_SCAN_ROWS = 15
SAMPLE_ROWS_FOR_AI = 8
MIN_HEADER_NONEMPTY_RATIO = 0.6


@dataclass
class SheetSample:
    file: Path
    sheet: str
    header_row_idx: int           # 1-indexed row number of detected header
    headers: list[str]            # non-empty headers in order
    sample_rows: list[list[Any]]  # up to SAMPLE_ROWS_FOR_AI rows (post-header)
    total_data_rows: int          # count of non-empty rows post-header

    def headers_compact(self) -> list[str]:
        return [h for h in self.headers if h]


def scan_workbook(path: Path) -> list[SheetSample]:
    """Return one :class:`SheetSample` per non-empty worksheet."""
    wb = load_workbook(path, read_only=True, data_only=True)
    samples: list[SheetSample] = []
    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows = list(ws.iter_rows(values_only=True))
            if not rows:
                continue
            header_idx = _detect_header_row(rows)
            if header_idx is None:
                continue
            headers = _clean_headers(rows[header_idx])
            if not headers:
                continue
            data_rows = [r for r in rows[header_idx + 1 :]
                         if any(c is not None and str(c).strip() for c in r)]
            samples.append(SheetSample(
                file=path,
                sheet=sheet_name,
                header_row_idx=header_idx + 1,
                headers=headers,
                sample_rows=[list(r[: len(headers)]) for r in data_rows[:SAMPLE_ROWS_FOR_AI]],
                total_data_rows=len(data_rows),
            ))
    finally:
        wb.close()
    return samples


def iter_records(sample: SheetSample) -> Iterator[dict[str, Any]]:
    """Yield ``{header: cell_value}`` for every non-empty post-header row."""
    wb = load_workbook(sample.file, read_only=True, data_only=True)
    try:
        ws = wb[sample.sheet]
        for i, row in enumerate(ws.iter_rows(values_only=True), start=1):
            if i <= sample.header_row_idx:
                continue
            if not any(c is not None and str(c).strip() for c in row):
                continue
            record: dict[str, Any] = {}
            for h, cell in zip(sample.headers, row):
                if h:
                    record[h] = _jsonable(cell)
            yield record
    finally:
        wb.close()


# ── internals ────────────────────────────────────────────────────────
def _detect_header_row(rows: list[tuple]) -> int | None:
    """Return the 0-indexed row that looks most like a header."""
    best_idx: int | None = None
    best_score = -1.0
    scan_upto = min(len(rows), MAX_HEADER_SCAN_ROWS)
    for idx in range(scan_upto):
        row = rows[idx]
        if not row:
            continue
        nonempty = [c for c in row if c is not None and str(c).strip()]
        if len(nonempty) < 3:
            continue
        # "Header-like" = short string cells, very few numbers/dates.
        n_short_str = sum(
            1 for c in nonempty
            if isinstance(c, str) and 1 <= len(c.strip()) <= 80
        )
        ratio = n_short_str / len(row) if row else 0
        if ratio < MIN_HEADER_NONEMPTY_RATIO:
            continue
        # Prefer earlier candidates if scores tie; boost by non-empty count.
        score = ratio + 0.01 * len(nonempty) - 0.001 * idx
        if score > best_score:
            best_score = score
            best_idx = idx
    return best_idx


def _clean_headers(row: tuple) -> list[str]:
    return [
        (str(c).strip() if c is not None else "")
        for c in row
    ]


def _jsonable(value: Any) -> Any:
    """Normalise openpyxl cell values to JSON-friendly types."""
    if value is None:
        return None
    # datetime → ISO string
    iso = getattr(value, "isoformat", None)
    if callable(iso):
        try:
            return iso()
        except Exception:  # noqa: BLE001
            return str(value)
    if isinstance(value, (int, float, bool, str)):
        return value
    return str(value)
