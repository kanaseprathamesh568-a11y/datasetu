"""Turn an uploaded file into a report the page can show, row by row.

Nothing is stored. The file is read, cleaned and returned in the same request.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Tuple

import pyarrow as pa

from datasetu.normalizer import LGDGazetteer, NormalizationReport, normalize
from datasetu.sniffer import SniffResult, sniff_bytes

DATA = Path(__file__).parent / "data"
MAX_ROWS = 2000

SAMPLES = {
    "messy-example": {
        "file": DATA / "samples" / "messy_example.csv",
        "title": "Made-up example",
        "about": "12 invented rows with the faults that are common in government files.",
        "real": False,
    },
    "nfhs-5": {
        "file": DATA / "nfhs5_districts.csv",
        "title": "NFHS-5 district survey",
        "about": "707 real rows from the National Family Health Survey, 2019 to 2021.",
        "real": True,
    },
}

ENCODINGS = {"cp1252": "Windows-1252", "utf-16": "UTF-16", "utf-8-sig": "UTF-8 with a byte-order mark"}


def clean_bytes(raw: bytes, name: str, content_type: str = "") -> Tuple[SniffResult, pa.Table, NormalizationReport]:
    sniffed = sniff_bytes(raw, name, content_type)
    table, report = normalize(sniffed.table, encoding=sniffed.encoding, header_row_index=sniffed.header_row_index,
                              preamble_rows_stripped=sniffed.preamble_rows_stripped)
    return sniffed, table, report


def apply_decisions(table: pa.Table, decisions: str) -> pa.Table:
    """Write a person's choices, given as "7:157,12:" (row 7 is district 157, row 12 stays unmatched)."""
    if not decisions or "lgd_verdict" not in table.column_names:
        return table
    gaz, cols = LGDGazetteer.load(), {c: table[c].to_pylist() for c in table.column_names if c.startswith("lgd_")}
    for item in decisions.split(","):
        row, _, code = item.partition(":")
        if not row.isdigit() or not 1 <= int(row) <= len(table) or (code and int(code or 0) not in gaz.by_code):
            raise ValueError(f"“{item}” isn’t a valid decision.")
        i, d = int(row) - 1, gaz.by_code.get(int(code)) if code else None
        cols["lgd_verdict"][i] = "decided" if d else "unmatched"
        cols["lgd_district_code"][i] = d["district_code"] if d else None
        cols["lgd_district_name"][i] = d["canonical_name"] if d else None
        cols["lgd_state_code"][i] = d["state_code"] if d else None
        cols["lgd_needs_review"][i] = False
        cols["lgd_reason"][i] = "Decided by a person"
    for name, values in cols.items():
        at = table.column_names.index(name)
        table = table.set_column(at, name, pa.array(values, table.schema.field(name).type))
    return table


def repairs(sniffed: SniffResult, report: NormalizationReport) -> list[Dict[str, Any]]:
    """List what was changed, in plain words."""
    out: list[Dict[str, Any]] = []
    if sniffed.encoding in ENCODINGS:
        out.append({"what": f"Converted the text from {ENCODINGS[sniffed.encoding]} to UTF-8"})
    if sniffed.preamble_rows_stripped:
        n = sniffed.preamble_rows_stripped
        out.append({"what": f"Set aside {n} line{'s' * (n > 1)} above the table", "examples": sniffed.preamble[:4]})
    if sniffed.merged_header_fixed:
        out.append({"what": "Joined a two-row header into one", "examples": sniffed.columns[:3]})
    for col, c in report.columns_converted.items():
        if c.examples or c.unreadable:
            kind = "dates" if c.target_type.startswith("date") else "numbers"
            out.append({"what": f"Read “{col}” as {kind}", "changes": c.examples, "unreadable": c.unreadable, "note": c.note})
        elif c.note:
            out.append({"what": f"Read “{col}” as numbers", "note": c.note})
    out += [{"what": n} for n in [*sniffed.notes, *report.notes]]
    return out


def describe(raw: bytes, name: str, content_type: str = "") -> Dict[str, Any]:
    """Everything the Clean and Check pages need for one file."""
    sniffed, table, report = clean_bytes(raw, name, content_type)
    gaz = LGDGazetteer.load()
    before, after = sniffed.table.slice(0, MAX_ROWS).to_pylist(), table.slice(0, MAX_ROWS).to_pylist()
    rows = []
    for i, (b, a) in enumerate(zip(before, after)):
        row: Dict[str, Any] = {"n": i + 1, "before": list(b.values()), "after": [a[c] for c in sniffed.columns]}
        if report.district_column:
            m = gaz.resolve(b[report.district_column], b[report.state_column] if report.state_column else None)
            row["match"] = {"verdict": m.verdict, "code": m.district_code, "name": m.canonical_name, "state": m.state_name,
                            "method": m.method, "reason": m.review_reason, "candidates": m.candidates}
        rows.append(row)
    summary = report.summary_dict()
    return {
        "name": name,
        "columns": sniffed.columns,
        "district_column": report.district_column,
        "state_column": report.state_column,
        "total_rows": len(table),
        "shown_rows": len(rows),
        "counts": {"matched": report.district_stats.safe_matches, "review": report.district_stats.needs_review,
                   "rejected": report.district_stats.rejected} if report.district_column else None,
        "repairs": repairs(sniffed, report),
        "rows": rows,
        "timings_ms": summary["timings_ms"],
    }
