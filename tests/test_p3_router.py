"""The API over the bundled survey."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from datasetu.db import DatasetStore
from datasetu.normalizer import normalize
from datasetu.router import build_app
from datasetu.sniffer import sniff_bytes


def test_health(client):
    body = client.get("/health").json()
    assert (body["status"], body["rows"], body["districts_in_directory"]) == ("healthy", 707, 783)


def test_paging_sorting_and_fields(client):
    body = client.get("/v1/data?limit=10&page=2&sort=-stunted_pct&fields=district,stunted_pct").json()
    assert body["meta"]["total"] == 707 and body["meta"]["pages"] == 71
    values = [r["stunted_pct"] for r in body["data"]]
    assert values == sorted(values, reverse=True) and set(body["data"][0]) == {"district", "stunted_pct"}


def test_state_filter_takes_names_and_codes(client):
    by_code = client.get("/v1/data?state=KA").json()
    assert by_code["meta"]["total"] == 30
    assert by_code["data"] == client.get("/v1/data?state=karnataka").json()["data"]


def test_number_filters_and_search(client):
    rows = client.get("/v1/data?stunted_pct__gte=50&limit=500").json()["data"]
    assert rows and all(r["stunted_pct"] >= 50 for r in rows)
    assert client.get("/v1/data?q=belgaum").json()["meta"]["total"] == 1


def test_mistakes_are_explained(client):
    assert "Unknown column filter" in client.get("/v1/data?colour=red").json()["detail"]
    assert client.get("/v1/data?stunted_pct__gte=lots").status_code == 400
    assert client.get("/v1/data?format=pdf").status_code == 422


def test_exports(client):
    assert client.get("/v1/data?limit=5&format=csv").text.count("\n") == 6
    assert client.get("/v1/data?limit=5&format=parquet").content[:4] == b"PAR1"
    assert len(client.get("/v1/data?limit=5&format=ndjson").text.split("\n")) == 5
    points = client.get("/v1/geojson?state=Goa").json()["features"]
    assert len(points) == 2 and points[0]["geometry"]["type"] == "Point"


def test_summary(client):
    grouped = client.get("/v1/data/summary?group_by=state&metric=avg:stunted_pct").json()["grouped"]
    assert len(grouped) == 36
    assert client.get("/v1/data/summary?group_by=state&metric=nonsense").status_code == 400


def test_check_and_review(client):
    m = client.get("/v1/check?district=Belgaum&state=Karnataka").json()
    assert (m["verdict"], m["district_code"]) == ("matched", 527)
    r = client.get("/v1/review").json()
    assert r["counts"] == {"matched": 705, "review": 2, "rejected": 0}
    assert {x["district"] for x in r["rows"]} == {"Warangal Urban", "Warangal Rural"}


def test_directory_and_boundaries(client):
    assert client.get("/v1/districts?state=GA").json()["meta"]["total"] == 2
    assert client.get("/v1/districts?state=Narnia").status_code == 400
    codes = {f["properties"]["code"] for f in client.get("/v1/boundaries").json()["features"]}
    listed = {d["district_code"] for d in client.get("/v1/districts").json()["districts"]}
    assert len(listed - codes) <= 1


def test_clean_sample_and_upload(client):
    body = client.get("/v1/clean/messy-example").json()
    assert body["counts"] == {"matched": 6, "review": 4, "rejected": 2}
    before = client.get("/v1/data").json()["meta"]
    r = client.post("/v1/clean?filename=a.csv", content=b"state,district,n\nKA,Mysore,5\nKA,Pune,6\n").json()
    assert r["counts"] == {"matched": 1, "review": 1, "rejected": 0}
    assert client.get("/v1/data").json()["meta"]["total"] == before["total"]  # an upload never replaces the shared table


def test_decisions_are_written_to_the_export(client):
    raw = b"state,district,n\nUP,Kanpur,5\nKA,Pune,6\n"
    lines = client.post("/v1/clean?format=csv&decisions=1:157,2:", content=raw).text.splitlines()
    assert '"decided",9,157,"Kanpur Nagar"' in lines[1] and '"unmatched"' in lines[2]
    assert client.post("/v1/clean?format=csv&decisions=9:157", content=raw).status_code == 400


def test_bad_files_are_explained(client):
    assert "is empty" in client.post("/v1/clean", content=b"").json()["detail"]
    assert "couldn’t be read" in client.post("/v1/clean?filename=a.xlsx", content=b"junk").json()["detail"]


def test_validation_and_source(client):
    checks = {c["id"]: c for c in client.get("/v1/validation").json()["checks"]}
    assert all(c["agree"] + len(c["differences"]) == c["compared"] for c in checks.values())
    assert client.get("/v1/source").json()["licence"] == "CC BY 4.0"


def test_page_makes_no_official_claims(client):
    page = client.get("/").text
    for text in (page, client.get("/static/app.js").text):
        assert "Government of India" not in text and "MeitY" not in text
    assert "independent student project" in page


def test_docs_describe_the_real_columns(client):
    assert "stunted_pct" in json.dumps(client.get("/openapi.json").json())
    assert client.get("/docs").status_code == 200


def test_own_file_can_be_served():
    table, report = normalize(sniff_bytes(b"state,district,n\nKA,Mysore,5\n").table)
    store = DatasetStore()
    store.load(table, report)
    c = TestClient(build_app(store, {"source": "mine.csv"}))
    assert c.get("/v1/source").json() == {"bundled": False, "title": "mine.csv", "rows": 1}
    assert c.post("/v1/ask", json={"question": "highest stunting"}).status_code == 404


def test_vercel_entry_restores_paths():
    import importlib.util

    spec = importlib.util.spec_from_file_location("vercel_entry", Path("api/index.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    c = TestClient(mod.app)
    assert c.get("/api/index.py?path=v1/data&state=KA").json()["meta"]["total"] == 30
    assert c.get("/api/index.py?path=").status_code == 200


@pytest.mark.parametrize("path", ["/v1/audit/anomalies", "/v1/future-sync/status", "/v1/webhooks/subscriptions", "/v1/federation/sources"])
def test_simulated_features_are_gone(client, path):
    assert client.get(path).status_code == 404
