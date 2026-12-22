"""Read a messy CSV, TSV or Excel file into a clean all-text table.

Works out the encoding and delimiter, drops banner rows above the header, joins
two-row headers and fills merged Excel cells. Every value stays text here, so
that ``normalizer.normalize`` can report exactly what it changes.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List, Optional, Tuple, Union

import httpx
import openpyxl
import pyarrow as pa

EXCEL = (".xlsx", ".xlsm", ".xltx")


@dataclass
class SniffResult:
    table: pa.Table
    encoding: str
    delimiter: str
    header_row_index: int
    preamble_rows_stripped: int
    merged_header_fixed: bool
    columns: List[str]
    preamble: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    etag: Optional[str] = None
    last_modified: Optional[str] = None


def detect_encoding(raw: bytes) -> Tuple[str, float]:
    """Return the encoding and how sure we are.

    Text that decodes as UTF-8 is UTF-8: other encodings almost never do by
    chance. What's left on Indian portals is Windows-1252 from old Excel exports.
    """
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig", 1.0
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16", 1.0
    try:
        raw.decode("utf-8")
        return "utf-8", 1.0
    except UnicodeDecodeError:
        return "cp1252", 0.9


def detect_delimiter(sample_lines: List[str]) -> str:
    """Pick the delimiter that splits the most lines into the same number of cells."""
    lines = [line for line in sample_lines if line.strip()][:40]
    best, best_score = ",", 0.0
    for delim in (",", "\t", ";", "|"):
        counts = [len(row) for row in csv.reader(lines, delimiter=delim) if row]
        wide = [c for c in counts if c > 1]
        if not wide:
            continue
        common = max(set(wide), key=wide.count)
        score = wide.count(common) / len(counts) + min(common, 20) / 1000
        if score > best_score:
            best, best_score = delim, score
    return best


def _is_preamble_row(row: List[str], width: int, usual: int) -> bool:
    if len(row) <= usual / 2:
        return True  # "Spending by district, 2024-25" splits at its comma
    cells = [c.strip() for c in row if c.strip()]
    if not cells or cells[0].startswith(("#", "//", "/*", "===", "---")):
        return True
    if len(set(cells)) == 1 and len(row) > 1 and len(cells[0]) > 10:
        return True  # a title spread across merged cells
    return len(cells) == 1 and width >= 3


def _unique(headers: List[str]) -> List[str]:
    seen: dict[str, int] = {}
    out = []
    for i, h in enumerate(headers):
        name = h.strip() or f"column_{i + 1}"
        seen[name] = seen.get(name, 0) + 1
        out.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
    return out


def _combine_headers(parents: List[str], children: List[str]) -> List[str]:
    """Join "Financial Overview" over "Total Expenditure" into one name."""
    width = max(len(parents), len(children))
    parents = parents + [""] * (width - len(parents))
    children = children + [""] * (width - len(children))
    out, last = [], ""
    for p, c in zip(parents, children):
        p, c = p.strip(), c.strip()
        last = p or last
        if not c or c.lower() == last.lower() or c.lower() in last.lower():
            out.append(last or c)
        elif not last or last.lower() in c.lower():
            out.append(c)
        else:
            out.append(f"{last} - {c}")
    return _unique(out)


def _read_xlsx(raw: bytes) -> Tuple[List[List[str]], List[str]]:
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
    ws = wb.active
    if ws is None:
        raise ValueError("The workbook has no sheets.")
    merged: dict[Tuple[int, int], Any] = {}
    for rng in ws.merged_cells.ranges:
        top = ws.cell(row=rng.min_row, column=rng.min_col).value
        for r in range(rng.min_row, rng.max_row + 1):
            for c in range(rng.min_col, rng.max_col + 1):
                merged[(r, c)] = top
    rows = []
    for r, row in enumerate(ws.iter_rows(), start=1):
        cells = [merged.get((r, c), cell.value) for c, cell in enumerate(row, start=1)]
        rows.append(["" if v is None else str(v).strip() for v in cells])
    notes = []
    if merged:
        notes.append(f"Filled {len(ws.merged_cells.ranges)} merged cell ranges.")
    if len(wb.sheetnames) > 1:
        notes.append(f"Read only the first of {len(wb.sheetnames)} sheets, “{ws.title}”.")
    return rows, notes


def sniff_bytes(raw: bytes, name: str = "file.csv", content_type: str = "") -> SniffResult:
    """Read a file that's already in memory."""
    if not raw.strip():
        raise ValueError(f"{name} is empty.")
    notes: List[str] = []
    if name.lower().endswith(EXCEL) or "spreadsheetml" in content_type.lower():
        rows, notes = _read_xlsx(raw)
        encoding, delimiter = "binary/xlsx", ","
    else:
        encoding, _ = detect_encoding(raw)
        text = raw.decode(encoding, errors="replace").replace("\x00", "")
        delimiter = detect_delimiter(text.splitlines()[:60])
        rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))

    width = max((len([c for c in r if c.strip()]) for r in rows[:40]), default=0)
    if width < 2:
        raise ValueError(f"{name} doesn’t look like a table. Every line has a single value.")

    lengths = [len(r) for r in rows[:200] if any(c.strip() for c in r)]
    usual = max(set(lengths), key=lengths.count)
    skipped = 0
    while skipped < len(rows) and _is_preamble_row(rows[skipped], width, usual):
        skipped += 1
    preamble = [" ".join(dict.fromkeys(c.strip() for c in r if c.strip())) for r in rows[:skipped]]
    body = rows[skipped:]
    if len(body) < 2:
        raise ValueError(f"{name} has a header but no rows.")

    first, second = body[0], body[1]
    # A real sub-header is full of words under a header that has gaps or repeats.
    named = [c.strip() for c in first if c.strip()]
    gappy = len(named) < len(second) or len(set(named)) < len(named)
    has_number = any(c.strip() and any(ch.isdigit() for ch in c) for c in second)
    joined = len(body) > 2 and gappy and not has_number and sum(bool(c.strip()) for c in second) > 1
    headers = _combine_headers(first, second) if joined else _unique(first)
    data = [r for r in body[2 if joined else 1:] if any(c.strip() for c in r)]
    if not data:
        raise ValueError(f"{name} has a header but no rows.")

    n = len(headers)
    longer = sum(1 for r in data if any(c.strip() for c in r[n:]))
    if longer:
        notes.append(f"{longer} rows have more cells than the header. The extra cells were dropped.")
    padded = [(r + [""] * n)[:n] for r in data]
    columns = [pa.array([row[i] if row[i] != "" else None for row in padded], pa.string()) for i in range(n)]
    return SniffResult(
        pa.Table.from_arrays(columns, names=headers), encoding, delimiter, skipped, skipped, joined, headers,
        [p for p in preamble if p], notes,
    )


def sniff(source: Union[str, Path]) -> SniffResult:
    """Read a local file or an http(s) URL.

    This follows any URL it's given, so call it only with a source the operator
    chose. The public API goes through ``security.fetch_public_file`` instead.
    """
    text = str(source)
    if text.startswith(("http://", "https://")):
        with httpx.Client(timeout=30.0, follow_redirects=True) as client:
            resp = client.get(text)
            resp.raise_for_status()
        result = sniff_bytes(resp.content, Path(text.split("?")[0]).name or "download.csv",
                             resp.headers.get("content-type", ""))
        result.etag = resp.headers.get("etag")
        result.last_modified = resp.headers.get("last-modified")
        return result
    path = Path(source)
    if not path.exists():
        raise FileNotFoundError(f"File not found: {source}")
    result = sniff_bytes(path.read_bytes(), path.name)
    result.last_modified = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()
    return result
