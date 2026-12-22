"""Answer plain questions about the bundled survey, or say why not.

This is a set of rules, not a language model. It looks for one or two measures
it knows, any places named, and what's being asked of them. If a word would
change the meaning and there's no data for it, it declines instead of answering
a nearby question.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from datasetu.db import DatasetStore, quote
from datasetu.normalizer import LGDGazetteer, normalize_text

SOURCE = json.loads((Path(__file__).parent / "data" / "source.json").read_text(encoding="utf-8"))
INDICATORS = {i["id"]: i for i in SOURCE["indicators"]}

# Words that ask for something the survey table doesn't hold.
NO_DATA = {
    "men": "men", "male": "men", "males": "men", "boys": "boys only", "boy": "boys only", "girls": "girls only", "girl": "girls only",
    "rural": "rural areas only", "urban": "urban areas only", "village": "villages", "villages": "villages", "block": "blocks",
    "tehsil": "tehsils", "taluka": "talukas", "caste": "caste groups", "religion": "religious groups", "tribal": "tribal groups",
    "today": "the present day", "now": "the present day", "current": "the present day", "currently": "the present day", "latest": "the present day",
    "trend": "change over time", "changed": "change over time", "improved since": "change over time", "forecast": "the future",
    "predict": "the future", "will": "the future", "money": "spending", "spent": "spending", "spending": "spending", "budget": "spending",
    "why": "causes", "cause": "causes", "causes": "causes", "caused": "causes", "because": "causes", "should": "what ought to be done",
}
LOW = {"lowest", "least", "fewest", "bottom", "minimum", "smallest", "low"}
HIGH = {"highest", "most", "top", "maximum", "largest", "high", "biggest"}
BEST, WORST = {"best"}, {"worst"}
LINK = {"relationship", "related", "correlation", "correlate", "linked", "link", "association", "versus", "vs"}
MEAN = {"average", "mean"}
FILLER = set("""a an the is are was were what which who where how many much of in on for to and or with by across all each every
district districts state states india indian has have had do does did show me list tell give find rate rates percentage percent
share level levels number people children child women woman kids population households between compare compared comparison than
their there it its at from that this value values data figure figures please can you i want know about under five years old year
aged survey nfhs""".split())

EXAMPLES = [
    "Which districts have the highest stunting?",
    "Compare Pune and Nashik on anaemia in women",
    "What is the average sanitation in Bihar?",
    "Is sanitation related to stunting?",
]


class AskEngine:
    def __init__(self, store: DatasetStore):
        self.store = store
        self.gaz = LGDGazetteer.load()
        self.phrases = sorted(((w, i["id"]) for i in SOURCE["indicators"] for w in i["words"]), key=lambda p: -len(p[0]))
        self.places: Dict[str, List[Dict[str, Any]]] = {}
        rows = store.query(limit=5000, fields=["state", "district", "lgd_district_code"]).rows
        for r in rows:
            names = {normalize_text(r["district"])}
            d = self.gaz.by_code.get(r["lgd_district_code"])
            if d:
                names |= {normalize_text(n) for n in [d["canonical_name"], *d["aliases"]]}
            for n in names:
                self.places.setdefault(n, []).append(r)
        self.state_rows: Dict[int, List[str]] = {}
        for s in {r["state"] for r in rows}:
            self.state_rows.setdefault(self.gaz.state_code(s), []).append(s)

    # -- reading the question

    def _indicators(self, text: str) -> tuple[List[str], str]:
        found: List[tuple[int, str]] = []
        for phrase, ind in self.phrases:
            m = re.search(rf"\b{re.escape(phrase)}\b", text)
            if m:
                found.append((m.start(), ind))
                text = text[:m.start()] + " " * len(phrase) + text[m.end():]
        return list(dict.fromkeys(i for _, i in sorted(found))), text

    def _states(self, text: str) -> tuple[List[int], str]:
        found = []
        names = sorted(((n, c) for n, c in self.gaz._states.items() if len(n) > 3), key=lambda p: -len(p[0]))
        for name, code in names:
            m = re.search(rf"\b{re.escape(name)}\b", text)
            if m:
                found.append(code)
                text = text[:m.start()] + " " * len(name) + text[m.end():]
        return list(dict.fromkeys(found)), text

    def _districts(self, text: str) -> tuple[List[tuple[str, List[Dict[str, Any]]]], str]:
        words, found, i = text.split(), [], 0
        rest = []
        while i < len(words):
            for size in range(min(5, len(words) - i), 0, -1):
                phrase = " ".join(words[i:i + size])
                if phrase in self.places and phrase not in FILLER and phrase not in NO_DATA:
                    found.append((phrase, self.places[phrase]))
                    i += size
                    break
            else:
                rest.append(words[i])
                i += 1
        return found, " ".join(rest)

    # -- answering

    def ask(self, question: str) -> Dict[str, Any]:
        text = normalize_text(question.replace("'s", "").replace("’s", ""))
        inds, rest = self._indicators(text)
        states, rest = self._states(rest)
        districts, rest = self._districts(rest)
        words = set(rest.split())

        missing = sorted({NO_DATA[w] for w in words if w in NO_DATA})
        if missing:
            return self._decline(question, f"The survey table has nothing on {' or '.join(missing)}, so an answer would be a guess.")
        years = [w for w in words if re.fullmatch(r"(19|20)\d\d", w) and w not in ("2019", "2020", "2021")]
        if years:
            return self._decline(question, f"The survey was done from 2019 to 2021. There are no figures for {years[0]}.")
        words = {w for w in words if not re.fullmatch(r"20(19|20|21)", w)}
        if not inds:
            generic = {"anaemia", "anemia", "anaemic", "anemic"} & words
            return self._decline(question, "That could mean anaemia in children or in women. Say which one." if generic
                                 else "None of the measures in the survey match that question.")

        known = FILLER | LOW | HIGH | BEST | WORST | LINK | MEAN | {"n"}
        ignored = sorted(w for w in words if w not in known and not w.isdigit())
        if ignored:
            return self._decline(question, f"I don’t know what “{' '.join(ignored)}” refers to here, and it could change the answer.")

        clauses, params, scope = [], [], "India"
        if states:
            names = [n for c in states for n in self.state_rows.get(c, [])]
            clauses.append(f"state IN ({', '.join('?' * len(names))})")
            params += names
            scope = " and ".join(names)
        if districts:
            return self._places(question, inds, states, districts)
        if len(inds) == 2 and (words & LINK or "between" in words):
            return self._relation(question, inds, clauses, params, scope)
        if len(inds) > 1:
            return self._decline(question, "Ask about one measure at a time, or ask whether two are related.")
        if words & MEAN or (states and not words & (LOW | HIGH | BEST | WORST)):
            return self._average(question, inds[0], clauses, params, scope)
        number = next((int(w) for w in rest.split() if w.isdigit() and int(w) < 1000), 5)
        return self._ranking(question, inds[0], clauses, params, scope, words, max(1, min(number, 25)))

    def _run(self, sql: str, params: List[Any]) -> tuple[List[Dict[str, Any]], str]:
        cur = self.store.conn.cursor().execute(sql, params)
        cols = [d[0] for d in cur.description]
        shown = sql
        for p in params:
            shown = shown.replace("?", "'" + str(p).replace("'", "''") + "'" if isinstance(p, str) else str(p), 1)
        return [dict(zip(cols, r)) for r in cur.fetchall()], shown

    def _ranking(self, question, ind, clauses, params, scope, words, n):
        meta = INDICATORS[ind]
        if words & BEST:
            down = meta["better"] == "high"
        elif words & WORST:
            down = meta["better"] == "low"
        else:
            down = not words & LOW
        col, flag = quote(ind), quote(ind.replace("_pct", "_flag"))
        where = " AND ".join([*clauses, f"{col} IS NOT NULL"])
        rows, sql = self._run(f"SELECT state, district, {col} AS value, {flag} AS flag, lgd_district_code FROM dataset "
                              f"WHERE {where} ORDER BY {col} {'DESC' if down else 'ASC'}, district LIMIT {n}", params)
        if not rows:
            return self._decline(question, f"There are no figures for {scope}.")
        top = rows[0]
        text = (f"{top['district']}, {top['state']}, is {'highest' if down else 'lowest'} in {scope}, at {top['value']}%. "
                f"This measures: {meta['definition'][0].lower()}{meta['definition'][1:]}.")
        return self._answer(question, text, [meta], rows, sql)

    def _average(self, question, ind, clauses, params, scope):
        meta, col = INDICATORS[ind], quote(ind)
        where = " AND ".join([*clauses, f"{col} IS NOT NULL"])
        rows, sql = self._run(f"SELECT round(avg({col}), 1) AS value, min({col}) AS lowest, max({col}) AS highest, "
                              f"count(*) AS districts FROM dataset WHERE {where}", params)
        r = rows[0]
        if not r["districts"]:
            return self._decline(question, f"There are no figures for {scope}.")
        text = (f"The {r['districts']} districts in {scope} average {r['value']}%, from {r['lowest']}% to {r['highest']}%. "
                f"{meta['definition']}.")
        return self._answer(question, text, [meta], rows, sql,
                            ["This counts every district equally, whatever its population, so it isn’t the official "
                             f"figure for {scope}."])

    def _places(self, question, inds, states, districts):
        picked = []
        for name, rows in districts:
            if states:
                rows = [r for r in rows if self.gaz.state_code(r["state"]) in states] or rows
            if len({(r["state"], r["district"]) for r in rows}) > 1:
                where = " and ".join(sorted({r["state"] for r in rows}))
                return self._decline(question, f"“{name.title()}” is a district in {where}. Add the state.")
            picked.append(rows[0])
        cols = ", ".join(f"{quote(i)}, {quote(i.replace('_pct', '_flag'))}" for i in inds)
        test = " OR ".join("(state = ? AND district = ?)" for _ in picked)
        rows, sql = self._run(f"SELECT state, district, {cols}, lgd_district_code FROM dataset WHERE {test} ORDER BY district",
                              [v for r in picked for v in (r["state"], r["district"])])
        parts = []
        for i in inds:
            each = ", ".join(f"{r['district']} {r[i]}%" if r[i] is not None else f"{r['district']} not published" for r in rows)
            parts.append(f"{INDICATORS[i]['label']}: {each}. {INDICATORS[i]['definition']}.")
        return self._answer(question, " ".join(parts), [INDICATORS[i] for i in inds], rows, sql)

    def _relation(self, question, inds, clauses, params, scope):
        a, b = (quote(i) for i in inds)
        where = " AND ".join([*clauses, f"{a} IS NOT NULL", f"{b} IS NOT NULL"])
        rows, sql = self._run(f"SELECT round(corr({a}, {b}), 2) AS correlation, count(*) AS districts FROM dataset WHERE {where}", params)
        r, n = rows[0]["correlation"], rows[0]["districts"]
        if n < 20 or r is None:
            return self._decline(question, f"Only {n} districts have both figures, which is too few to compare.")
        size = "strongly" if abs(r) >= 0.7 else "moderately" if abs(r) >= 0.4 else "weakly" if abs(r) >= 0.2 else None
        x, y = (INDICATORS[i]["label"].lower() for i in inds)
        text = (f"Across {n} districts in {scope}, {x} and {y} " +
                (f"are {size} linked (correlation {r}). Where one is higher, the other tends to be {'higher' if r > 0 else 'lower'}."
                 if size else f"show almost no link (correlation {r})."))
        return self._answer(question, text, [INDICATORS[i] for i in inds], rows, sql,
                            ["Two things moving together doesn’t show that one causes the other."])

    def _answer(self, question, text, metas, rows, sql, caveats: Optional[List[str]] = None):
        notes = list(caveats or [])
        if any(v == "small_sample" for r in rows for v in r.values()):
            notes.append("Some of these come from a small sample, so treat them as rough.")
        if any(v == "suppressed" for r in rows for v in r.values()):
            notes.append("The survey didn’t publish some of these because the sample was too small.")
        notes.append("These are survey estimates from 2019 to 2021, not today’s figures.")
        return {
            "answered": True, "question": question, "answer": text, "caveats": notes, "sql": sql, "rows": rows,
            "measures": [{"id": m["id"], "label": m["label"], "definition": m["definition"]} for m in metas],
            "source": {k: SOURCE[k] for k in ("title", "publisher", "survey", "via_url", "status")},
            "method": "Fixed rules, not a language model",
        }

    def _decline(self, question, reason):
        return {"answered": False, "question": question, "answer": reason,
                "measures": [{"id": m["id"], "label": m["label"]} for m in SOURCE["indicators"]],
                "examples": EXAMPLES, "method": "Fixed rules, not a language model"}
