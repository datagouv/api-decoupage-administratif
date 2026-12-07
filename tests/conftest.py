"""Shared fixtures for the HTTP tests of the API.

The tests call a running instance of the API over HTTP with `requests`.
Point them at the instance with the API_BASE_URL environment variable:

    API_BASE_URL=http://localhost:8000 pytest tests/

Every URL tested comes from urls_to_test.txt: the tests keep the path
and query string exactly as written there (typos included) and only
replace the https://geo.api.gouv.fr host with API_BASE_URL.

Tests marked `spatialite` check answers that only the SpatiaLite lookup
of /communes?lat=&lon= gives (geodesic nearest commune). They run only
when the server uses SpatiaLite (database with communes_geometries.geom,
see build_data/7_load_into_spatialite.py --migrate-spatialite):

    API_SPATIALITE=1 pytest tests/
"""

import os

import pytest
import requests

API_BASE_URL = os.environ.get("API_BASE_URL", "http://localhost:8000").rstrip("/")
TIMEOUT = float(os.environ.get("API_TIMEOUT", "120"))
API_SPATIALITE = os.environ.get("API_SPATIALITE", "").lower() in ("1", "true", "yes")


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "spatialite: needs a server using the SpatiaLite lat/lon lookup "
        "(run with API_SPATIALITE=1)",
    )


def pytest_collection_modifyitems(config, items):
    if API_SPATIALITE:
        return
    skip = pytest.mark.skip(reason="set API_SPATIALITE=1 if the server uses SpatiaLite")
    for item in items:
        if "spatialite" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def http():
    session = requests.Session()
    try:
        session.get(f"{API_BASE_URL}/health", timeout=10)
    except requests.ConnectionError:
        pytest.exit(
            f"API not reachable at {API_BASE_URL}: start it "
            "(uvicorn app.main:app) or set API_BASE_URL",
            returncode=2,
        )
    yield session
    session.close()


@pytest.fixture(scope="session")
def api_get(http):
    """GET a raw path + query string (kept as is, not re-encoded)."""

    def _get(path_and_query: str) -> requests.Response:
        return http.get(f"{API_BASE_URL}{path_and_query}", timeout=TIMEOUT)

    return _get


@pytest.fixture(scope="session")
def get_json(api_get):
    """GET a path, check it answers 200 with JSON, and return the body."""

    def _get_json(path_and_query: str):
        response = api_get(path_and_query)
        assert response.status_code == 200, (
            f"{path_and_query} -> {response.status_code}: {response.text[:500]}"
        )
        assert response.headers["content-type"].startswith("application/json")
        return response.json()

    return _get_json
