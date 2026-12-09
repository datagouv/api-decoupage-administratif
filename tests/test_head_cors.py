"""HEAD requests and CORS (see HEAD-PREFLY.md).

- HEAD answers like GET (same status, same headers) without a body.
- Every answer allows any origin (Access-Control-Allow-Origin: *) when the
  request has an Origin. Through nginx the header is on every answer, even
  without Origin and even from the cache; the API alone only sends it when the
  request has an Origin, so the tests send one.
- Browser preflight (OPTIONS with Access-Control-Request-Method) is accepted.
"""

import pytest
from conftest import API_BASE_URL, TIMEOUT

ORIGIN = {"Origin": "https://carto.example.org"}

PATHS = [
    "/communes/75056?fields=code,nom",
    "/departements?fields=code,nom",
    "/regions/53",
    "/epcis?limit=3",
    "/aom?limit=3",
    "/groupement_collectivites_territoriales?limit=3",
    "/communes?nom=lyon&limit=2",
]


def url(path: str) -> str:
    return f"{API_BASE_URL}{path}"


@pytest.mark.parametrize("path", [*PATHS, "/communes/99999", "/communes?nom=123"])
def test_head_matches_get(http, path):
    get = http.get(url(path), timeout=TIMEOUT)
    head = http.head(url(path), timeout=TIMEOUT)
    assert head.status_code == get.status_code
    assert head.content == b""
    assert head.headers["content-type"] == get.headers["content-type"]
    if "content-length" in head.headers and "content-encoding" not in get.headers:
        assert int(head.headers["content-length"]) == len(get.content)


@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("path", PATHS)
def test_cors_allows_any_origin(http, method, path):
    response = http.request(method, url(path), headers=ORIGIN, timeout=TIMEOUT)
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "*"


def test_cors_on_errors(http):
    response = http.get(url("/communes/99999"), headers=ORIGIN, timeout=TIMEOUT)
    assert response.status_code == 404
    assert response.headers["access-control-allow-origin"] == "*"


def test_cors_exposes_cache_status(http):
    response = http.get(url(PATHS[0]), headers=ORIGIN, timeout=TIMEOUT)
    assert "x-cache-status" in response.headers["access-control-expose-headers"].lower()


@pytest.mark.parametrize("path", ["/communes/75056", "/departements?fields=code"])
def test_preflight(http, path):
    response = http.options(
        url(path),
        headers={
            **ORIGIN,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "x-requested-with",
        },
        timeout=TIMEOUT,
    )
    # 204 from nginx, 200 from the API alone.
    assert response.status_code in (200, 204)
    assert response.headers["access-control-allow-origin"] == "*"
    assert "GET" in response.headers["access-control-allow-methods"]
    assert (
        "x-requested-with" in response.headers["access-control-allow-headers"].lower()
    )
    assert int(response.headers["access-control-max-age"]) > 0


def test_other_methods_refused(http):
    response = http.post(url("/communes/75056"), timeout=TIMEOUT)
    # 403 from nginx, 405 from the API alone.
    assert response.status_code in (403, 405)
