# How DataSetu fits together

```
file ──► sniffer ──► normalizer ──► db ──► router ──► website and API
         all text     typed values   DuckDB
                      + verdicts
```

| File | Job |
|---|---|
| `sniffer.py` | Finds the encoding, delimiter and header. Everything stays text |
| `normalizer.py` | Reads numbers and dates, matches districts, reports every change |
| `clean.py` | Turns one uploaded file into what the page shows. Stores nothing |
| `db.py` | Holds the loaded table and runs queries |
| `ask.py` | Answers questions about the survey with fixed rules |
| `router.py` | The API routes |
| `security.py` | Headers, rate limit, size limit, and which links may be fetched |
| `static/` | The website: plain HTML, CSS and JavaScript, with no build step |
| `api/index.py` | The entry point on Vercel |

## Choices worth knowing

**No code without certainty.** `LGDGazetteer.resolve` returns a district code only for a clear match. A review row carries candidates and a reason, never a likely code, so nobody can use a guess by accident.

**Current and older names are checked together.** Bijapur is one district's name and another's former name. Looking at current names first would match it wrongly when the state is missing.

**Direction words block fuzzy matching.** East and West Garo Hills are 94% alike as text and are different places.

**Brackets depend on the column.** `(24,000)` in accounts is negative. `(76.3)` in a survey percentage marks a small sample.

**Uploads don't touch the shared table.** Each upload is cleaned and returned in one request. Your decisions stay in your browser until you download the file.

**SQL can't leave the table.** DuckDB runs with external access off, extensions off and its settings locked. Only a single `SELECT` is accepted, with a five-second limit. Blocking keywords wouldn't be enough: `SELECT * FROM read_text('/etc/passwd')` contains none.

**Links are limited to government sites.** Otherwise the server could be used to reach private addresses. Every redirect is checked too.

## Rebuilding the data

`scripts/build_lgd.py` makes the district directory and boundaries. `scripts/validate.py` makes the numbers on the Validation page. Each lists the files it needs at the top.
