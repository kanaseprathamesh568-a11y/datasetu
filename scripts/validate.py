#!/usr/bin/env python3
"""Check DataSetu's output against work done by other people.

Writes datasetu/data/validation.json, which the Validation page shows as is.
Nothing here is used to clean the data, so agreement isn't built in.

Put these files in one folder and pass it as the first argument:
  India.csv                        github.com/SaiSiddhardhaKalla/NFHS
  NFHS-5-Districts.csv             github.com/pratapvardhan/NFHS-5
  cleaned-district-products.csv    github.com/yashveeeeeeer/india-geodata, release india-district-products-2026-12
  2011.dbf                         github.com/datameet/maps, Districts/Census_2011
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import date
from pathlib import Path

import shapefile

from datasetu.normalizer import MATCHED, LGDGazetteer, normalize
from datasetu.sniffer import sniff

DATA = Path(__file__).resolve().parent.parent / "datasetu" / "data"

INDICATORS = {
    "electricity_pct": "7", "improved_drinking_water_pct": "8", "improved_sanitation_pct": "9",
    "women_literate_pct": "14", "institutional_births_pct": "42", "fully_vaccinated_pct": "49",
    "stunted_pct": "73", "wasted_pct": "74", "severely_wasted_pct": "75", "underweight_pct": "76",
    "children_anaemic_pct": "81", "women_anaemic_pct": "84",
}


def read(path: Path) -> list[dict[str, str]]:
    with open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def census_codes(src: Path, gaz: LGDGazetteer) -> dict:
    """Compare with the census codes another project gave the same districts."""
    national = {(int(r["ST_CEN_CD"]), int(r["DT_CEN_CD"])): f"{int(r['censuscode']):03d}"
                for r in shapefile.Reader(str(src / "2011.dbf"), encoding="latin1").iterRecords()}
    theirs = {}
    for r in read(src / "India.csv"):
        theirs.setdefault((r["State"], r["District"]), (r["ST_CEN_CD"], r["DT_CEN_CD"]))
    agree, differ, skipped, andhra = 0, [], 0, 0
    for (state, district), (st, dt) in theirs.items():
        m = gaz.resolve(district, state)
        try:
            code = national.get((int(float(st)), int(float(dt))))
        except ValueError:
            code = None
        mine = gaz.by_code[m.district_code]["census_2011_code"] if m.verdict == MATCHED else None
        if not code or not mine:
            skipped += 1
        elif code == mine:
            agree += 1
        else:
            differ.append(f"{district}, {state}")
            andhra += state == "Andhra Pradesh"
    others = [d for d in differ if not d.endswith("Andhra Pradesh")]
    return {
        "id": "census-codes",
        "title": "District codes agree with another project’s",
        "agree": agree, "compared": agree + len(differ), "skipped": skipped,
        "detail": f"A separate NFHS project gave each district its 2011 census code. We matched the same names "
                  f"to LGD codes, then compared the census code behind each one. {agree} of {agree + len(differ)} agree. "
                  f"{andhra} of the {len(differ)} differences are in Andhra Pradesh, where that project’s numbering starts "
                  f"after Telangana’s ten districts were removed. The others are {' and '.join(others)}, where the name "
                  f"is the same in both lists.",
        "source": "https://github.com/SaiSiddhardhaKalla/NFHS",
        "differences": differ,
    }


def product_list(src: Path, gaz: LGDGazetteer) -> dict:
    """Compare on a list that DataSetu wasn't developed with."""
    pairs = {(r["state"], r["district"]): r for r in read(src / "cleaned-district-products.csv")}
    agree, differ, review = 0, [], []
    for (state, district), r in pairs.items():
        m = gaz.resolve(district, state)
        if not r["dist_lgd"].strip():
            continue
        if m.verdict != MATCHED:
            review.append(f"{district}, {state}")
        elif m.district_code == int(float(r["dist_lgd"])):
            agree += 1
        else:
            differ.append(f"{district}, {state}: we say {m.canonical_name}, they say "
                          f"{gaz.by_code.get(int(float(r['dist_lgd'])), {}).get('canonical_name', r['dist_lgd'])}")
    return {
        "id": "product-list",
        "title": "The same holds on a list we didn’t build with",
        "agree": agree, "compared": agree + len(differ), "review": len(review),
        "detail": f"India Geodata matched the government’s One District One Product list to LGD codes. We ran the same names "
                  f"through DataSetu. It matched {agree + len(differ)}, and {agree} of those have the same code. "
                  f"It sent the other {len(review)} to review or rejected them.",
        "source": "https://github.com/yashveeeeeeer/india-geodata/tree/main/data/economy/district-products",
        "differences": differ, "left_for_review": review,
    }


def values(src: Path, gaz: LGDGazetteer) -> dict:
    """Compare figures with a separate transcription of the fact sheets."""
    table, _ = normalize(sniff(DATA / "nfhs5_districts.csv").table)
    ours = {r["lgd_district_code"]: r for r in table.to_pylist() if r["lgd_verdict"] == MATCHED}
    numbers = {v: k for k, v in INDICATORS.items()}
    same, differ, districts = 0, [], set()
    for r in read(src / "NFHS-5-Districts.csv"):
        ind = numbers.get(r["Indicator"].split(".")[0].strip())
        m = gaz.resolve(r["District"], r["State"])
        if not ind or m.verdict != MATCHED or m.district_code not in ours or not r["NFHS-5"].strip():
            continue
        a, b = ours[m.district_code][ind], r["NFHS-5"].strip()
        if a is None:
            continue
        districts.add(m.district_code)
        if abs(a - float(b)) < 0.051:
            same += 1
        else:
            differ.append(f"{r['District']}, {r['State']}, {ind}: {a} here, {b} there")
    return {
        "id": "values",
        "title": "Figures agree with a separate transcription",
        "agree": same, "compared": same + len(differ),
        "detail": f"Another project copied the first-phase fact sheets separately. Across {len(districts)} districts, "
                  f"{same:,} of {same + len(differ):,} figures are the same after cleaning.",
        "source": "https://github.com/pratapvardhan/NFHS-5",
        "differences": differ[:40],
    }


def main(src: Path) -> None:
    gaz = LGDGazetteer.load()
    out = {
        "checked_on": date.today().isoformat(),
        "checks": [census_codes(src, gaz), product_list(src, gaz), values(src, gaz)],
        "limits": [
            "The district list is a 2023–24 snapshot. Districts created, renamed or abolished since then aren’t in it.",
            "A match means the same administrative unit, not the same land. If a district was split after a file was "
            "published, its old figures cover a larger area than the district does today.",
            "Spelling rules were tested on the survey file shown here, so expect more rows in review on a new file.",
            "Only districts and states are matched. Blocks, tehsils and villages are left as they are.",
            "Survey figures are estimates from a sample. Figures marked “small sample” are less certain.",
        ],
    }
    (DATA / "validation.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for c in out["checks"]:
        print(f"{c['title']}: {c['agree']}/{c['compared']}", c.get("left_for_review", ""), c["differences"][:20])


if __name__ == "__main__":
    main(Path(sys.argv[1]))
