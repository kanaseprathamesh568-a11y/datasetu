import pytest
from fastapi.testclient import TestClient

from datasetu.router import build_app, load_bundled


@pytest.fixture(scope="session")
def client():
    store, info = load_bundled()
    with TestClient(build_app(store, info)) as c:
        yield c
