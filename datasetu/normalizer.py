"""Clean values and match districts.

Two rules run through this module:

* Never guess. A district name gets a code only when exactly one district fits.
  Everything else is sent to review with the candidates listed, or rejected.
* Never lose a value silently. A cell that can't be read is reported by row.

``normalize`` takes the all-text table from ``sniffer.sniff`` and returns a typed
table plus a ``NormalizationReport`` describing every change.
"""

from __future__ import annotations

import json
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import pyarrow as pa
from rapidfuzz import fuzz

MATCHED, REVIEW, REJECTED = "matched", "review", "rejected"

# At or above ACCEPT a misspelling is accepted, if the state is known and no
# other district comes close. Between SUGGEST and ACCEPT it is only suggested.
ACCEPT, SUGGEST, MARGIN = 90.0, 75.0, 6.0

# "East Garo Hills" and "West Garo Hills" are 94% alike and are different places.
TELLING_WORDS = {
    "north", "south", "east", "west", "upper", "lower", "central", "new", "old",
    "urban", "rural", "city", "suburban", "gramin", "dehat", "nagar", "metro", "metropolitan",
    "uttar", "dakshin", "purba", "purbi", "paschim", "pashchim",
}


@dataclass
class LGDMatch:
    """The outcome for one district name."""

    state_code: Optional[int]
    district_code: Optional[int]
    canonical_name: Optional[str]
    method: str  # exact, alias, fuzzy or unmatched
    score: float
    state_name: Optional[str] = None
    needs_review: bool = False
    review_reason: Optional[str] = None
    confidence_tier: str = "none"  # high, medium or none
    verdict: str = REJECTED
    candidates: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class ColumnConversionStats:
    original_type: str
    target_type: str
    converted_count: int
    nulled_count: int
    total_count: int
    sample_values: List[Any] = field(default_factory=list)
    examples: List[Dict[str, Any]] = field(default_factory=list)
    unreadable: List[Dict[str, Any]] = field(default_factory=list)
    note: Optional[str] = None


@dataclass
class DistrictMatchStats:
    total_districts: int
    matched_exact: int
    matched_alias: int
    matched_fuzzy: int
    unmatched: int
    needs_review: int = 0
    rejected: int = 0
    safe_matches: int = 0
    unmatched_names: List[str] = field(default_factory=list)


@dataclass
class NormalizationReport:
    """Everything that was changed, and everything that couldn't be."""

    columns_converted: Dict[str, ColumnConversionStats]
    district_stats: DistrictMatchStats
    timings_ms: Dict[str, float]
    total_rows: int
    encoding: Optional[str] = None
    header_row_index: Optional[int] = None
    preamble_rows_stripped: Optional[int] = None
    notes: List[str] = field(default_factory=list)
    district_column: Optional[str] = None
    state_column: Optional[str] = None

    def summary_dict(self) -> Dict[str, Any]:
        d = self.district_stats
        return {
            "total_rows": self.total_rows,
            "encoding": self.encoding,
            "header_row_index": self.header_row_index,
            "preamble_rows_stripped": self.preamble_rows_stripped,
            "district_column": self.district_column,
            "state_column": self.state_column,
            "columns_converted": {
                name: {
                    "original_type": c.original_type,
                    "target_type": c.target_type,
                    "converted_count": c.converted_count,
                    "nulled_count": c.nulled_count,
                    "total_count": c.total_count,
                    "examples": c.examples,
                    "unreadable": c.unreadable,
                    "note": c.note,
                }
                for name, c in self.columns_converted.items()
            },
            "district_stats": {
                "total_districts": d.total_districts,
                "matched": d.safe_matches,
                "matched_exact": d.matched_exact,
                "matched_alias": d.matched_alias,
                "matched_fuzzy": d.matched_fuzzy,
                "needs_review": d.needs_review,
                "rejected": d.rejected,
                "unmatched": d.unmatched,
                "safe_matches": d.safe_matches,
                "unmatched_names": d.unmatched_names,
            },
            "timings_ms": self.timings_ms,
            "notes": self.notes,
        }


# --------------------------------------------------------------------------
# Text and numbers
# --------------------------------------------------------------------------

@lru_cache(maxsize=20000)
def normalize_text(text: Optional[str]) -> str:
    """Fold a place name for comparison: case, punctuation, '&' and '(U)'/'(R)'."""
    if not text:
        return ""
    s = str(text).replace("\u00a0", " ").lower()
    s = re.sub(r"\(\s*u\s*\)", " urban ", s)
    s = re.sub(r"\(\s*r\s*\)", " rural ", s)
    s = s.replace("&", " and ")
    s = re.sub(r"[^\w\s]|_", " ", s)
    return re.sub(r"\s+", " ", s).strip()


SENTINELS = {
    "", "-", "--", "---", "na", "n.a.", "n.a", "n/a", "nil", "none", "null", "nd", "n.d.",
    "not available", "not applicable", "unspecified", "unknown", "..", "...", "*",
}

UNITS = (
    (re.compile(r"\b(crores?|crs?\.?)(?=\s|$)", re.I), 1e7),
    (re.compile(r"\b(lakhs?|lacs?|lakh?s?\.?)(?=\s|$)", re.I), 1e5),
    (re.compile(r"\b(thousands?)\b", re.I), 1e3),
)


def is_missing(raw: Any) -> bool:
    return raw is None or str(raw).replace("\u00a0", " ").strip().lower() in SENTINELS


def parse_indian_number(raw: Any, parens_negative: bool = True) -> Optional[Union[int, float]]:
    """Read a number the way Indian government tables write it, or return None.

    >>> parse_indian_number("2.5 Lakhs"), parse_indian_number("12,34,567")
    (250000.0, 1234567)
    >>> parse_indian_number("२,०००/-"), parse_indian_number("(1,234)")
    (2000, -1234)

    Accounts write negatives in brackets. Survey tables use the same brackets to
    mean "small sample", so pass ``parens_negative=False`` for percentages.
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return raw
    if is_missing(raw):
        return None

    s = str(raw).replace("\u00a0", " ").strip()
    s = re.sub(r"[*†‡#^]", "", s).strip()
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative = parens_negative
        s = s[1:-1].strip()
    s = re.sub(r"^(rs\.?|inr|₹)\s*", "", s, flags=re.I)
    if s[:1] in "-−":
        negative = True
        s = s[1:].strip()
    s = re.sub(r"^(rs\.?|inr|₹)\s*", "", s, flags=re.I)
    s = re.sub(r"\s*/-$", "", s)
    s = re.sub(r"\s*%$", "", s)

    multiplier = 1.0
    for pattern, value in UNITS:
        if pattern.search(s):
            multiplier = value
            s = pattern.sub("", s).strip()
            break
    s = s.replace(",", "").strip()
    # \d also covers Devanagari and other Indian digits, which float() reads.
    if not re.fullmatch(r"\d+(\.\d*)?|\.\d+", s):
        return None
    value = float(s) * multiplier
    if multiplier != 1.0:
        value = round(value, 2)
    if negative:
        value = -value
    return value if multiplier != 1.0 or "." in s else int(value)


DATE_FORMATS = ("%Y-%m-%d", "%Y.%m.%d", "%Y/%m/%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y",
                "%d-%m-%y", "%d/%m/%y", "%d.%m.%y", "%d-%b-%Y", "%d %b %Y", "%d-%B-%Y", "%d %B %Y", "%d-%b-%y")


def parse_date(raw: Any) -> Optional[str]:
    """Read a day-first date and return it as YYYY-MM-DD."""
    if is_missing(raw):
        return None
    s = str(raw).strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


# --------------------------------------------------------------------------
# Districts
# --------------------------------------------------------------------------

class LGDGazetteer:
    """The district directory, indexed by name."""

    _cached: Optional["LGDGazetteer"] = None

    def __init__(self, data: Dict[str, Any]):
        self.districts: List[Dict[str, Any]] = data.get("districts", [])
        self.states: Dict[str, Any] = data.get("states", {})
        self.metadata: Dict[str, Any] = data.get("_meta", {})
        self.by_code = {d["district_code"]: d for d in self.districts}
        self._names: Dict[str, List[Tuple[Dict[str, Any], str]]] = defaultdict(list)
        for d in self.districts:
            seen = {normalize_text(d["canonical_name"])}
            self._names[normalize_text(d["canonical_name"])].append((d, "exact"))
            for alias in d.get("aliases", []):
                k = normalize_text(alias)
                if k not in seen:
                    seen.add(k)
                    self._names[k].append((d, "alias"))
        self._states: Dict[str, int] = {}
        for code, info in self.states.items():
            for name in [info["name"], *info.get("aliases", [])]:
                self._states[normalize_text(name)] = int(code)
        self._memo: Dict[Tuple[str, Optional[str]], LGDMatch] = {}

    @classmethod
    def load(cls, path: Optional[Union[str, Path]] = None) -> "LGDGazetteer":
        if path is None:
            if cls._cached is None:
                cls._cached = cls._read(Path(__file__).parent / "data" / "lgd_districts.json")
            return cls._cached
        return cls._read(Path(path))

    @classmethod
    def _read(cls, path: Path) -> "LGDGazetteer":
        if not path.exists():
            raise FileNotFoundError(f"District directory not found at {path}")
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def state_code(self, name: Optional[str]) -> Optional[int]:
        """The code for a state name, short code or older name. None if unknown."""
        k = normalize_text(name)
        if not k:
            return None
        if k in self._states:
            return self._states[k]
        best = sorted(((fuzz.ratio(k, s), c) for s, c in self._states.items() if len(s) > 3), reverse=True)
        return best[0][1] if best and best[0][0] >= 90 else None

    def resolve(self, name: Optional[str], state_hint: Optional[str] = None) -> LGDMatch:
        """Match one name. See the module docstring for the rules."""
        memo_key = (str(name or ""), None if is_missing(state_hint) else str(state_hint))
        if memo_key not in self._memo:
            self._memo[memo_key] = self._resolve(*memo_key)
        return self._memo[memo_key]

    # -- helpers

    @staticmethod
    def _candidate(d: Dict[str, Any], score: float) -> Dict[str, Any]:
        return {"district_code": d["district_code"], "name": d["canonical_name"],
                "state": d["state_name"], "similarity": round(score)}

    @staticmethod
    def _matched(d: Dict[str, Any], method: str, score: float, reason: str) -> LGDMatch:
        return LGDMatch(d["state_code"], d["district_code"], d["canonical_name"], method, score, d["state_name"],
                        False, reason, "medium" if method == "fuzzy" else "high", MATCHED)

    @staticmethod
    def _open(reason: str, candidates: List[Dict[str, Any]]) -> LGDMatch:
        return LGDMatch(None, None, None, "unmatched", 0.0, needs_review=True, review_reason=reason,
                        verdict=REVIEW if candidates else REJECTED, candidates=candidates[:5])

    def _closest(self, k: str, state: Optional[int]) -> List[Tuple[float, Dict[str, Any], str]]:
        scored = []
        for d in self.districts:
            if state is not None and d["state_code"] != state:
                continue
            names = [normalize_text(n) for n in [d["canonical_name"], *d.get("aliases", [])]]
            score, name = max((max(fuzz.ratio(k, n), fuzz.token_sort_ratio(k, n)), n) for n in names)
            scored.append((score, d, name))
        scored.sort(key=lambda t: -t[0])
        return scored

    @staticmethod
    def _shares_name(k: str, d: Dict[str, Any]) -> bool:
        """True for "Kanpur" and Kanpur Nagar, or "Warangal Rural" and Warangal."""
        a = {w for w in k.split() if len(w) > 2} - TELLING_WORDS
        b = {w for w in normalize_text(d["canonical_name"]).split() if len(w) > 2} - TELLING_WORDS
        return bool(a and b) and (a <= b or b <= a)

    def _resolve(self, name: str, state_hint: Optional[str]) -> LGDMatch:
        name = name.strip()
        k = normalize_text(name)
        if is_missing(name) or not k:
            return self._open("The district cell is empty.", [])
        if re.fullmatch(r"(grand |sub |state |district )?totals?( .*)?|all india|india|all districts", k):
            return self._open(f"“{name}” is a total or a whole area, not a district.", [])
        state = self.state_code(state_hint)
        state_name = next((i["name"] for c, i in self.states.items() if int(c) == state), None)

        # "Pune District" and "Dist. Pune" are the same name.
        trimmed = re.sub(r"^(dist|district)\s+|\s+(dist|district)$", "", k)
        hits = self._names.get(k) or self._names.get(trimmed) or []
        k = k if self._names.get(k) else trimmed

        here = [h for h in hits if state is None or h[0]["state_code"] == state]
        if len(here) == 1:
            d, method = here[0]
            why = f"“{name}” is the official name." if method == "exact" else \
                f"“{name}” is an older name or spelling of {d['canonical_name']}."
            why += f" It’s the only one in {state_name}." if state else " No other district in India uses it."
            return self._matched(d, method, 1.0, why)
        if len(here) > 1:
            places = " and ".join(sorted({d["state_name"] for d, _ in here}))
            what = f"The state “{state_hint}” isn’t recognised, and" if state_hint else "No state was given, and"
            return self._open(f"Ambiguous: {what} “{name}” could be a district in {places}. State hint required.",
                              [self._candidate(d, 100) for d, _ in here])
        if hits:
            places = " and ".join(sorted({d["state_name"] for d, _ in hits}))
            return self._open(f"“{name}” is a district in {places}, but the state given is {state_name}.",
                              [self._candidate(d, 100) for d, _ in hits])

        # "Khandwa (East Nimar)": accept it when both halves name the same district.
        halves = re.fullmatch(r"\s*(.+?)\s*\((.+?)\)\s*", name)
        if halves and state is not None:
            found = [{h[0]["district_code"] for h in self._names.get(normalize_text(p), [])
                      if h[0]["state_code"] == state} for p in halves.groups()]
            if len(found[0]) == 1 and found[0] == found[1]:
                d = self.by_code[found[0].pop()]
                return self._matched(d, "alias", 1.0, f"Both names in “{name}” belong to {d['canonical_name']}, {state_name}.")

        ranked = self._closest(k, state)
        if not ranked or ranked[0][0] < ACCEPT:
            sharing = [(s, d) for s, d, _ in ranked if self._shares_name(k, d)]
            if sharing:
                listed = " or ".join(d["canonical_name"] for _, d in sharing[:3])
                return self._open(f"“{name}” isn’t a current district. It could refer to {listed}. Verification needed.",
                                  [self._candidate(d, s) for s, d in sharing])
        close = [(s, d, n) for s, d, n in ranked if s >= SUGGEST]
        if not close:
            where = f" in {state_name}" if state else ""
            nearest = f" The closest is {ranked[0][1]['canonical_name']}, at {ranked[0][0]:.0f}% similar." if ranked else ""
            return self._open(f"No matching district{where}.{nearest}", [])

        score, d, matched_name = close[0]
        candidates = [self._candidate(c, s) for s, c, _ in close]
        rival = close[1] if len(close) > 1 else None
        differs = (set(k.split()) ^ set(matched_name.split())) & TELLING_WORDS
        text = f"“{name}” is {score:.0f}% similar to {d['canonical_name']}"
        if state is None:
            return self._open(f"{text}, but there’s no state to confirm it. Verification needed.", candidates)
        if differs:
            return self._open(f"{text}, but “{'”, “'.join(sorted(differs))}” can mean a different district. "
                              "Verification needed.", candidates)
        if score < ACCEPT:
            return self._open(f"{text}. That’s below the {ACCEPT:.0f}% needed to accept it. Verification needed.", candidates)
        if rival and score - rival[0] < MARGIN:
            return self._open(f"{text}, and {rival[0]:.0f}% similar to {rival[1]['canonical_name']}. "
                              "Verification needed.", candidates)
        return self._matched(d, "fuzzy", round(score / 100, 3),
                             f"{text} in {state_name}, and no other district there is close.")


def _words(column: str) -> List[str]:
    return re.sub(r"[^a-z0-9%]+", " ", column.lower()).split()


def _detect_district_and_state_cols(columns: List[str]) -> Tuple[Optional[str], Optional[str]]:
    """Find the district and state name columns by whole words, not substrings."""

    def pick(wanted: set, avoid: set) -> Optional[str]:
        hits = [c for c in columns if wanted & set(_words(c))]
        named = [c for c in hits if not avoid & set(_words(c))]
        return min(named, key=lambda c: len(_words(c))) if named else None

    ids = {"code", "id", "lgd", "count", "number", "no", "total", "sl", "level", "share"}
    return pick({"district", "districts", "dist", "dtname"}, ids | {"sub"}), \
        pick({"state", "states", "st", "ut", "stname"}, ids | {"status"})


PERCENT = {"%", "pct", "percent", "percentage", "rate"}


def _is_percent(column: str) -> bool:
    return bool(PERCENT & set(_words(column))) or "%" in column or "per cent" in column.lower()


def _header_unit(column: str) -> Optional[str]:
    m = re.search(r"\b(lakhs?|lacs?|crores?|thousands?)\b", column, re.I)
    return m.group(1).lower() if m else None


def _convert(column: str, raw: List[Any], parse, target: str) -> Tuple[List[Any], ColumnConversionStats]:
    values, examples, unreadable, done, seen = [], [], [], 0, set()
    for i, v in enumerate(raw):
        out = parse(v)
        values.append(out)
        if out is None:
            if not is_missing(v) and len(unreadable) < 20:
                unreadable.append({"row": i + 1, "value": str(v)})
            continue
        done += 1
        before = str(v).strip()
        shape = re.sub(r"\d+", "0", before)
        if before != str(out) and shape not in seen and len(examples) < 6:
            seen.add(shape)
            examples.append({"row": i + 1, "before": before, "after": out})
    lost = sum(1 for v, out in zip(raw, values) if out is None and not is_missing(v))
    return values, ColumnConversionStats("string", target, done, lost, len(raw),
                                         [v for v in values if v is not None][:3], examples, unreadable)


def normalize(
    table: pa.Table,
    gazetteer: Optional[LGDGazetteer] = None,
    encoding: Optional[str] = None,
    header_row_index: Optional[int] = None,
    preamble_rows_stripped: Optional[int] = None,
) -> Tuple[pa.Table, NormalizationReport]:
    """Type the columns, match the districts and report on both."""
    started = time.perf_counter()
    gazetteer = gazetteer or LGDGazetteer.load()
    notes: List[str] = []
    rows = len(table)
    dist_col, state_col = _detect_district_and_state_cols(table.column_names)

    # Districts
    matches: List[LGDMatch] = []
    if dist_col is not None:
        states = table[state_col].to_pylist() if state_col else [None] * rows
        matches = [gazetteer.resolve(d, s) for d, s in zip(table[dist_col].to_pylist(), states)]
    by_method = {m: sum(x.method == m for x in matches) for m in ("exact", "alias", "fuzzy", "unmatched")}
    review = sum(m.verdict == REVIEW for m in matches)
    rejected = sum(m.verdict == REJECTED for m in matches)
    stats = DistrictMatchStats(
        len(matches), by_method["exact"], by_method["alias"], by_method["fuzzy"], by_method["unmatched"],
        needs_review=review, rejected=rejected, safe_matches=len(matches) - review - rejected,
        unmatched_names=sorted({str(d).strip() for d, m in zip(table[dist_col].to_pylist(), matches)
                                if m.verdict != MATCHED and d})[:50] if dist_col else [],
    )
    if dist_col is None:
        notes.append("No district column was found, so no districts were matched.")
    elif state_col is None:
        notes.append("There’s no state column, so names used in more than one state go to review.")
    districts_done = time.perf_counter()

    # Values
    arrays: List[pa.Array] = []
    converted: Dict[str, ColumnConversionStats] = {}
    text_words = {"status", "name", "desc", "description", "type", "title", "code", "id", "phone", "mobile", "pin",
                  "pincode", "url", "source", "remarks", "flag", "sha256"}
    for col in table.column_names:
        raw = table[col].to_pylist()
        present = [v for v in raw if not is_missing(v)]
        words = set(_words(col))
        if col in (dist_col, state_col) or not present:
            arrays.append(table[col].combine_chunks() if isinstance(table[col], pa.ChunkedArray) else table[col])
            continue

        if words & {"date", "dated"}:
            month_first = any(re.fullmatch(r"\d{1,2}[-/.](1[3-9]|2\d|3[01])[-/.]\d{2,4}", str(v).strip()) for v in present)
            if month_first:
                notes.append(f"“{col}” mixes day-first and month-first dates, so it was left as text.")
            elif sum(parse_date(v) is not None for v in present) >= 0.8 * len(present):
                values, stat = _convert(col, raw, parse_date, "date (ISO 8601)")
                stat.note = "Dates were read day first, as is usual in India."
                arrays.append(pa.array(values, pa.string()))
                converted[col] = stat
                continue
        elif not words & text_words:
            percent = _is_percent(col)
            values, stat = _convert(col, raw, lambda v, p=percent: parse_indian_number(v, not p), "")
            good = sum(v is not None for v in values)
            if good >= 0.8 * len(present):
                kind = pa.float64() if any(isinstance(v, float) for v in values) else pa.int64()
                if kind == pa.int64() and any(v is not None and abs(v) > 9e18 for v in values):
                    kind = pa.float64()
                stat.target_type = str(kind)
                if percent and any(str(v).strip().startswith("(") for v in present):
                    stat.note = "Brackets in a percentage column mark a small sample, so these stay positive."
                elif _header_unit(col) and not any(p.search(str(v)) for v in present for p, _ in UNITS):
                    stat.note = f"The header says {_header_unit(col)}. The numbers were left in that unit."
                arrays.append(pa.array(values, kind))
                converted[col] = stat
                continue
        arrays.append(table[col].combine_chunks() if isinstance(table[col], pa.ChunkedArray) else table[col])

    names = list(table.column_names)
    if dist_col is not None:
        extra = [
            ("lgd_verdict", pa.string(), [m.verdict for m in matches]),
            ("lgd_state_code", pa.int32(), [m.state_code for m in matches]),
            ("lgd_district_code", pa.int32(), [m.district_code for m in matches]),
            ("lgd_district_name", pa.string(), [m.canonical_name for m in matches]),
            ("lgd_match_method", pa.string(), [m.method for m in matches]),
            ("lgd_match_score", pa.float64(), [m.score for m in matches]),
            ("lgd_confidence_tier", pa.string(), [m.confidence_tier for m in matches]),
            ("lgd_needs_review", pa.bool_(), [m.needs_review for m in matches]),
            ("lgd_reason", pa.string(), [m.review_reason for m in matches]),
            ("lgd_candidates", pa.string(), [
                "; ".join(f"{c['name']}, {c['state']} ({c['district_code']})" for c in m.candidates) or None
                for m in matches]),
        ]
        for name, kind, values in extra:
            if name not in names:
                names.append(name)
                arrays.append(pa.array(values, kind))

    done = time.perf_counter()
    report = NormalizationReport(
        converted, stats,
        {
            "lgd_resolution_ms": round((districts_done - started) * 1000, 2),
            "numeral_parsing_ms": round((done - districts_done) * 1000, 2),
            "total_normalization_ms": round((done - started) * 1000, 2),
        },
        rows, encoding, header_row_index, preamble_rows_stripped, notes, dist_col, state_col,
    )
    return pa.Table.from_arrays(arrays, names=names), report
