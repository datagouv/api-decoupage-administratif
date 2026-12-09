"""Tests for the SQLite-built JSON of /aom and /aom/{code}."""

import pytest
from helpers import assert_feature

AOM_DEFAULT_FIELDS = {"nom", "code", "nbCommunes", "codesDepartements", "codesRegions"}
NO_GEOMETRY = "200026615"  # The only AOM without a geometry in the database.


def test_list_default_fields(get_json):
    body = get_json("/aom")
    assert 700 <= len(body) <= 730
    noms = [aom["nom"] for aom in body]
    assert noms == sorted(noms)
    for aom in body:
        assert set(aom) == AOM_DEFAULT_FIELDS
        assert isinstance(aom["nbCommunes"], int)
        assert aom["codesDepartements"] == sorted(set(aom["codesDepartements"]))
        assert aom["codesRegions"] == sorted(set(aom["codesRegions"]))


def test_list_pages(get_json):
    # Used to answer 500: OFFSET was written before LIMIT.
    full = get_json("/aom")
    assert get_json("/aom?limit=5&offset=10") == full[10:15]
    assert get_json(f"/aom?offset={len(full) - 3}") == full[-3:]


def test_nom_search_pages(get_json):
    full = get_json("/aom?nom=agglo&limit=10")
    assert full and all("_score" in aom for aom in full)
    scores = [aom["_score"] for aom in full]
    assert scores == sorted(scores, reverse=True)
    assert get_json("/aom?nom=agglo&limit=3&offset=2") == full[2:5]


def test_by_code_geometry_fields(get_json):
    code = get_json("/aom?limit=1")[0]["code"]
    body = get_json(f"/aom/{code}?fields=surface,contour,centre,bbox")
    assert set(body) == {"nom", "code", "surface", "contour", "centre", "bbox"}
    assert body["surface"] > 0
    assert body["centre"]["type"] == "Point"
    assert body["bbox"]["type"] == "Polygon"
    # GeoJSON: the centre by default, the contour on request.
    feature = get_json(f"/aom/{code}?format=geojson")
    assert_feature(feature, {"Point"})
    assert feature["geometry"] == body["centre"]
    assert set(feature["properties"]) == AOM_DEFAULT_FIELDS
    feature = get_json(f"/aom/{code}?format=geojson&geometry=contour")
    assert_feature(feature, {"Polygon", "MultiPolygon"})
    assert feature["geometry"] == body["contour"]


def test_by_code_without_geometry(get_json):
    # As before: surface is null, contour / centre / bbox are left out.
    body = get_json(f"/aom/{NO_GEOMETRY}?fields=surface,contour,centre,bbox")
    assert body == {"nom": body["nom"], "code": NO_GEOMETRY, "surface": None}
    assert get_json(f"/aom/{NO_GEOMETRY}?format=geojson")["geometry"] is None


@pytest.mark.parametrize(
    "url", ["/aom?fields=inconnu", "/aom/200053791?fields=inconnu"]
)
def test_unknown_field(get_json, url):
    # As in the legacy API: an unknown field is ignored; nom and code remain.
    body = get_json(url)
    item = body[0] if isinstance(body, list) else body
    assert set(item) == {"nom", "code"}


def test_unknown_code(api_get):
    assert api_get("/aom/000000000").status_code == 404
