"""What visitors must not be able to do."""

import pytest

from datasetu.security import FetchRefused, _check_address


def test_headers(client):
    h = client.get("/").headers
    assert h["X-Content-Type-Options"] == "nosniff"
    assert "script-src 'self';" in h["Content-Security-Policy"]
    assert int(h["X-RateLimit-Limit"]) == 300


@pytest.mark.parametrize("sql, status", [
    ("SELECT * FROM read_text('/etc/passwd')", 400),
    ("SELECT * FROM read_csv('/etc/passwd')", 400),
    ("SELECT * FROM '/etc/passwd'", 400),
    ("SELECT * FROM glob('/*')", 400),
    ("SELECT * FROM read_csv('https://example.com/a.csv')", 400),
    ("DROP TABLE active_dataset", 403),
    ("COPY dataset TO '/tmp/x.csv'", 403),
    ("ATTACH '/tmp/x.db'", 403),
    ("SET enable_external_access = true", 403),
    ("SELECT 1; DROP TABLE active_dataset", 403),
    ("INSTALL httpfs", 403),
])
def test_sql_cannot_leave_the_table(client, sql, status):
    assert client.post("/v1/sql", json={"query": sql}).status_code == status
    assert client.get("/health").json()["rows"] == 707


def test_long_queries_are_stopped(client):
    r = client.post("/v1/sql", json={"query": "SELECT count(*) FROM range(100000000000) a, range(1000) b"})
    assert r.status_code == 400 and "stopped" in r.json()["detail"]


def test_filters_are_not_sql(client):
    assert client.get("/v1/data", params={"district": "x'; DROP TABLE active_dataset; --"}).json()["meta"]["total"] == 0
    assert client.get("/v1/data", params={"sort": 'district" DESC; --'}).status_code == 400
    assert client.get("/v1/data", params={"q": "a" * 300}).status_code == 422


@pytest.mark.parametrize("url", [
    "http://data.gov.in/a.csv", "https://169.254.169.254/latest", "https://localhost/a", "https://evilgov.in/a.csv",
    "https://gov.in.evil.com/a.csv", "https://user@data.gov.in/a.csv", "https://data.gov.in:8080/a.csv", "file:///etc/passwd",
])
def test_links_outside_government_sites_are_refused(client, url):
    with pytest.raises(FetchRefused):
        _check_address(url)
    assert client.post("/v1/clean-link", json={"url": url}).status_code == 403


def test_redirects_are_checked_too(monkeypatch):
    import httpx

    from datasetu import security

    real = httpx.Client
    monkeypatch.setattr(security.httpx, "Client", lambda **k: real(
        transport=httpx.MockTransport(lambda r: httpx.Response(302, headers={"location": "https://169.254.169.254/"})), **k))
    with pytest.raises(FetchRefused):
        security.fetch_public_file("https://data.gov.in/a.csv")


def test_big_uploads_are_refused(client):
    assert client.post("/v1/clean", content=b"a" * (4 * 1024 * 1024 + 1)).status_code == 413
