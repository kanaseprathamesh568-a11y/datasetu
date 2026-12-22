#!/usr/bin/env python3
"""Rebuild datasetu/data/lgd_districts.json and districts.geojson from public sources.

Codes, names and boundaries come from the Local Government Directory district
layer. Older spellings come from the Census 2001 and 2011 district lists, joined
on the census code, plus the hand-kept list in scripts/aliases.json.

Needs: pip install geopandas pyshp, and mapshaper on PATH (npm i -g mapshaper).

Put these files in one folder and pass it as the first argument:
  LGD_Districts.parquet   github.com/yashveeeeeeer/india-geodata, release admin/districts
  2-district.csv          github.com/planemad/india-local-government-directory (11 Mar 2022)
  2001.dbf, 2011.dbf      github.com/datameet/maps, Districts/Census_2001 and Census_2011
"""

from __future__ import annotations

import csv
import json
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

import geopandas as gpd
import shapefile

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "datasetu" / "data"

# LGD state code -> (name, ISO code, other names in common use)
STATES = {
    1: ("Jammu and Kashmir", "JK", ["J&K", "Jammu & Kashmir"]),
    2: ("Himachal Pradesh", "HP", ["Himachal"]),
    3: ("Punjab", "PB", []),
    4: ("Chandigarh", "CH", ["Chandigarh (UT)"]),
    5: ("Uttarakhand", "UK", ["Uttaranchal", "UA"]),
    6: ("Haryana", "HR", []),
    7: ("Delhi", "DL", ["NCT of Delhi", "NCT Delhi", "Delhi NCT", "Delhi (NCT)", "National Capital Territory of Delhi"]),
    8: ("Rajasthan", "RJ", []),
    9: ("Uttar Pradesh", "UP", ["U.P."]),
    10: ("Bihar", "BR", []),
    11: ("Sikkim", "SK", []),
    12: ("Arunachal Pradesh", "AR", ["Arunachal"]),
    13: ("Nagaland", "NL", []),
    14: ("Manipur", "MN", []),
    15: ("Mizoram", "MZ", []),
    16: ("Tripura", "TR", []),
    17: ("Meghalaya", "ML", []),
    18: ("Assam", "AS", ["Asom"]),
    19: ("West Bengal", "WB", ["W.B.", "Bangla"]),
    20: ("Jharkhand", "JH", []),
    21: ("Odisha", "OD", ["OR", "Orissa"]),
    22: ("Chhattisgarh", "CG", ["CT", "Chhatisgarh"]),
    23: ("Madhya Pradesh", "MP", ["M.P."]),
    24: ("Gujarat", "GJ", []),
    27: ("Maharashtra", "MH", []),
    28: ("Andhra Pradesh", "AP", ["Andhra"]),
    29: ("Karnataka", "KA", ["Karnatak"]),
    30: ("Goa", "GA", []),
    31: ("Lakshadweep", "LD", ["Lakshadweep (UT)"]),
    32: ("Kerala", "KL", []),
    33: ("Tamil Nadu", "TN", ["Tamilnadu"]),
    34: ("Puducherry", "PY", ["Pondicherry", "Puducherry (UT)"]),
    35: ("Andaman and Nicobar Islands", "AN", ["Andaman & Nicobar Islands", "Andaman & Nicobar", "A&N Islands"]),
    36: ("Telangana", "TG", ["TS", "Telengana"]),
    37: ("Ladakh", "LA", []),
    38: (
        "Dadra and Nagar Haveli and Daman and Diu",
        "DH",
        ["DNHDD", "DN", "DD", "Dadra & Nagar Haveli", "Dadra and Nagar Haveli", "Daman & Diu", "Daman and Diu",
         "Dadra & Nagar Haveli and Daman & Diu", "Dadra and Nagar Haveli & Daman and Diu"],
    ),
}
UTS = {1, 4, 7, 31, 34, 35, 37, 38}


# The layer is title-cased by machine; these read wrongly that way.
DISPLAY = {504: "Y.S.R.", 515: "SPSR Nellore", 749: "NTR"}


# Census names of districts that have since been split. The old name covers more
# land than any district today, so it must go to review, not to one of the parts.
SPLIT = {(19, "barddhaman")}


def key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def tidy(name: str) -> str:
    name = re.sub(r"\s+", " ", name.replace("*", "")).strip()
    if name.isupper():
        name = name.title()
    return re.sub(r"\bAnd\b", "and", name)


def main(src: Path) -> None:
    layer = gpd.read_parquet(src / "LGD_Districts.parquet")
    # Two polygons (Muzaffarabad, Mirpur) carry no LGD code. They stay on the
    # map, but they can't be a match target.
    coded = layer[layer.dist_lgd > 0]
    assert coded.dist_lgd.is_unique

    census: dict[int, dict[str, set[str]]] = {2001: defaultdict(set), 2011: defaultdict(set)}
    for rec in shapefile.Reader(str(src / "2011.dbf"), encoding="latin1").iterRecords():
        census[2011][f"{int(rec['censuscode']):03d}"].add(tidy(rec["DISTRICT"]))
    for rec in shapefile.Reader(str(src / "2001.dbf"), encoding="latin1").iterRecords():
        census[2001][(int(rec["ST_CEN_CD"]), int(rec["DT_CEN_CD"]))].add(tidy(rec["DISTRICT"]))
    code_2001, code_2011 = {}, {}
    with open(src / "2-district.csv", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r["Census 2001 Code"].strip():
                code_2001[int(r["District Code"])] = (int(r["State Code"]), int(r["Census 2001 Code"]))
            if r["Census 2011 Code"].strip() not in ("", "0"):
                code_2011[int(r["District Code"])] = f"{int(r['Census 2011 Code']):03d}"
    manual = json.loads((ROOT / "scripts" / "aliases.json").read_text(encoding="utf-8"))

    districts = []
    for row in coded.itertuples():
        lgd, state = int(row.dist_lgd), int(row.state_lgd)
        names: set[str] = set(manual.get(str(lgd), []))
        # A 2001 name only helps where the district kept its own 2011 code too:
        # a carved-out district inherits nothing from its parent.
        c11 = code_2011.get(lgd)
        if c11:
            names |= census[2011].get(c11, set())
            if lgd in code_2001:
                names |= census[2001].get(code_2001[lgd], set())
        point = row.geometry.representative_point()
        districts.append({
            "state_code": state,
            "state_name": STATES[state][0],
            "district_code": lgd,
            "census_2011_code": c11,
            "canonical_name": DISPLAY.get(lgd, tidy(row.dtname)),
            "latitude": round(point.y, 4),
            "longitude": round(point.x, 4),
            "aliases": sorted(names),
        })

    # Never let one name point at two districts in the same state.
    official = {(d["state_code"], key(d["canonical_name"])) for d in districts}
    by_hand = {(d["state_code"], key(a)): d["district_code"]
               for d in districts for a in manual.get(str(d["district_code"]), [])}
    owners = defaultdict(set)
    for d in districts:
        for a in d["aliases"]:
            owners[(d["state_code"], key(a))].add(d["district_code"])
    dropped = 0
    for d in districts:
        keep, seen = [], {key(d["canonical_name"])}
        for a in d["aliases"]:
            k = (d["state_code"], key(a))
            if key(a) in seen or not key(a):
                continue
            shared = len(owners[k]) > 1 and by_hand.get(k) != d["district_code"]
            if k in official or k in SPLIT or shared:
                dropped += 1
                continue
            seen.add(key(a))
            keep.append(a)
        d["aliases"] = keep
    districts.sort(key=lambda d: (d["state_code"], d["canonical_name"]))

    out = {
        "_meta": {
            "source": "Local Government Directory (lgdirectory.gov.in) district layer, via india-geodata",
            "source_url": "https://github.com/yashveeeeeeer/india-geodata/releases/tag/admin%2Fdistricts",
            "snapshot": "2023-24",
            "older_names": "Census of India 2001 and 2011 district lists via DataMeet, joined on census code",
            "note": "Independent copy. Not published or endorsed by the Ministry of Panchayati Raj. "
                    "Districts created, merged or abolished after the snapshot are not reflected.",
            "total_districts": len(districts),
        },
        "states": {
            f"{c:02d}": {"name": n, "iso": iso, "ut": c in UTS, "aliases": [iso, *al]}
            for c, (n, iso, al) in STATES.items()
        },
        "districts": districts,
    }
    (DATA / "lgd_districts.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    names = {d["district_code"]: d["canonical_name"] for d in districts}
    shapes = layer[["dist_lgd", "state_lgd", "dtname", "geometry"]].copy()
    shapes["code"] = shapes.dist_lgd.astype(int)
    shapes["name"] = [names.get(c, tidy(n)) for c, n in zip(shapes.code, shapes.dtname)]
    shapes["state"] = [STATES[int(s)][0] for s in shapes.state_lgd]
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / "raw.geojson"
        shapes[["code", "name", "state", "geometry"]].to_file(raw, driver="GeoJSON")
        subprocess.run(
            ["mapshaper", "-i", str(raw), "snap", "-simplify", "weighted", "1.4%", "keep-shapes", "-clean",
             "-o", str(DATA / "districts.geojson"), "precision=0.001", "format=geojson"],
            check=True,
        )
    print(f"{len(districts)} districts, {sum(len(d['aliases']) for d in districts)} older names, "
          f"{dropped} dropped because they were ambiguous")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
