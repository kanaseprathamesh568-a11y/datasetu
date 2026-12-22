# DataSetu (डेटासेतु)

DataSetu cleans messy Indian government tables, matches every district to its official code, and serves the result as an API. When it isn't sure about a district, it asks you instead of guessing.

This is an independent student project. It isn't run or endorsed by any government body.

[Live site](https://datasetu-five.vercel.app/) · [API reference](https://datasetu-five.vercel.app/docs)

## The problem

Government spreadsheets are hard to combine:

- Titles and notes sit above the table, and headers span two rows.
- Numbers come as `₹ 4.5 Lakhs`, `12,00,000/-`, `३,८०,०००` or `(24,000)`.
- District names change (Belgaum is now Belagavi) and repeat. There's a Bilaspur in both Himachal Pradesh and Chhattisgarh. Bijapur is a district in Chhattisgarh, and also the old name of Vijayapura in Karnataka.

A wrong district match looks just like a right one, so the error travels unseen.

## What it does

1. **Clean.** Upload a CSV, TSV or Excel file. Each correction is shown beside the original value, and any cell that couldn't be read is listed by row.
2. **Check.** Each district is matched, sent to review or rejected, with the reason. You settle the open ones on a map and download the file with your decisions in it.
3. **Use the API.** Filter, query with SQL, export, or ask a question in plain words.

### How a district gets its verdict

| Verdict | When |
|---|---|
| Matched | Exactly one district has that name or older name. Or the state is known and the spelling is at least 90% alike, with no other district close and no difference in words like East and West |
| Needs review | More than one could fit, the state doesn't agree, or the spelling is only roughly alike. The candidates are listed, and no code is given |
| Rejected | Nothing is close, or the row is a total |

## How well it works

`scripts/validate.py` compares the output with other people's work. None of these files is used to clean the data.

| Check | Result |
|---|---|
| Census codes another project gave the same districts | 614 of 629 agree. 13 of the 15 differences come from how that project numbered Andhra Pradesh |
| Codes on the One District One Product list, which wasn't used while building | 727 of 727 matched districts agree. 25 more were left for review or rejected |
| Survey figures against a separate transcription | 4,060 of 4,060 agree |

### Known limits

- The district list is a 2023–24 snapshot. Later changes aren't in it.
- A match means the same administrative unit, not the same land. Old figures for a district that was later split cover a larger area.
- Spelling rules were tested on the bundled survey, so expect more rows in review on a new file.
- Only districts and states are matched. Blocks, tehsils and villages are left as they are.
- Questions are answered by fixed rules, not a language model. It declines anything outside the 12 survey measures.

## The data that comes with it

Twelve measures of health and living conditions for 707 districts, from the National Family Health Survey of 2019 to 2021. Sources and licences are in [THIRD_PARTY.md](THIRD_PARTY.md).

The "Made-up example" on the site is invented, and says so in its first line.

## Run it

You need Python 3.10 or later.

```bash
git clone https://github.com/kanaseprathamesh568-a11y/datasetu.git
cd datasetu
pip install -e .
datasetu serve                      # the bundled survey, at http://127.0.0.1:8000
```

With your own file:

```bash
datasetu inspect spending.csv       # what would change, and which districts need you
datasetu clean spending.xlsx        # write a cleaned CSV
datasetu serve spending.csv --watch # serve it, and reload when it changes
```

Or with Docker: `docker compose up`

## Use the API

```bash
curl "https://datasetu-five.vercel.app/v1/check?district=Poona&state=Maharashtra"
```

```json
{
  "verdict": "matched",
  "district_code": 490,
  "canonical_name": "Pune",
  "state_name": "Maharashtra",
  "match_method": "alias",
  "reason": "“Poona” is an older name or spelling of Pune. It’s the only one in Maharashtra."
}
```

(Shortened.) The main calls:

| Call | What it gives you |
|---|---|
| `GET /v1/data?state=KA&sort=-stunted_pct` | Rows. Add `format=csv`, `parquet` or `ndjson` to export |
| `GET /v1/check?district=…&state=…` | A verdict on one name |
| `POST /v1/clean?filename=…` | A cleaned file. Send the file as the request body. It isn't stored |
| `GET /v1/review` | Rows that need a person |
| `POST /v1/sql` | One read-only `SELECT` on the table `dataset` |
| `POST /v1/ask` | An answer with its SQL, rows and source, or a reason why not |
| `GET /v1/sdk/python` | A small typed Python client |

## Work on it

```bash
pip install -e ".[dev]"
pytest -q
ruff check .
```

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains how the code fits together.

Code: Apache 2.0.
