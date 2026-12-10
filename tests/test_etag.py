"""ETag and 304 answers, through nginx.

The API adds a weak ETag, W/"<DATA_VERSION>", to its 200 answers. nginx
stores it with the cached answer and answers If-None-Match with a 304 itself,
whether the answer is already cached or not: with the cache on, nginx doesn't
pass If-None-Match to the API. Called directly (uvicorn without nginx), the
API never answers 304: these tests are skipped there. See NGINX.md.
"""

import uuid

import pytest
from conftest import API_BASE_URL, TIMEOUT

LIST = "/regions?fields=nom"


@pytest.fixture(scope="module")
def through_nginx(http):
    response = http.get(f"{API_BASE_URL}{LIST}", timeout=TIMEOUT)
    if "X-Cache-Status" not in response.headers:
        pytest.skip("not behind nginx: the API alone never answers 304")


def get(http, path, **headers):
    return http.get(f"{API_BASE_URL}{path}", headers=headers, timeout=TIMEOUT)


def fresh(path):
    """Same answer as path, under a URL nginx hasn't cached yet (an unknown
    query parameter is ignored by the API but is part of the cache key)."""
    sep = "&" if "?" in path else "?"
    return f"{path}{sep}etag_test={uuid.uuid4().hex}"


def test_weak_etag_on_200(http, through_nginx):
    response = get(http, LIST)
    assert response.status_code == 200
    assert response.headers["ETag"].startswith('W/"')
    assert response.headers["Cache-Control"].startswith("public, max-age=")


@pytest.mark.parametrize(
    "path",
    [
        LIST,
        "/communes/75056",
        "/communes?nom=paris&limit=3",
        "/departements/44/communes?fields=nom&format=geojson",
    ],
)
def test_if_none_match_on_cached_answer_is_304(http, through_nginx, path):
    first = get(http, path)
    etag = first.headers["ETag"]
    second = get(http, path, **{"If-None-Match": etag})
    assert second.headers["X-Cache-Status"] == "HIT"
    assert second.status_code == 304
    assert second.content == b""
    assert second.headers["ETag"] == etag
    # Headers a cache needs to keep using its copy.
    assert second.headers["Cache-Control"] == first.headers["Cache-Control"]
    assert second.headers["Access-Control-Allow-Origin"] == "*"


def test_if_none_match_on_uncached_answer_is_304(http, through_nginx):
    etag = get(http, LIST).headers["ETag"]
    response = get(http, fresh(LIST), **{"If-None-Match": etag})
    assert response.headers["X-Cache-Status"] == "MISS"
    assert response.status_code == 304
    assert response.content == b""


def test_other_etag_gets_the_full_answer(http, through_nginx):
    expected = get(http, LIST)
    response = get(http, LIST, **{"If-None-Match": 'W/"another-version"'})
    assert response.status_code == 200
    assert response.content == expected.content


def test_304_without_gzip(http, through_nginx):
    """A client that doesn't accept gzip gets the answer decompressed by
    nginx: same weak ETag, same 304."""
    path = fresh(LIST)
    plain = get(http, path, **{"Accept-Encoding": "identity"})
    assert plain.status_code == 200
    assert "Content-Encoding" not in plain.headers
    etag = plain.headers["ETag"]
    assert etag.startswith('W/"')
    assert etag == get(http, path).headers["ETag"]
    response = get(http, path, **{"Accept-Encoding": "identity", "If-None-Match": etag})
    assert response.status_code == 304


def test_head_if_none_match_is_304(http, through_nginx):
    etag = get(http, LIST).headers["ETag"]
    response = http.head(
        f"{API_BASE_URL}{LIST}", headers={"If-None-Match": etag}, timeout=TIMEOUT
    )
    assert response.status_code == 304


def test_no_etag_on_errors_and_health(http, through_nginx):
    assert "ETag" not in get(http, "/communes/00000").headers
    assert "ETag" not in get(http, "/health").headers
