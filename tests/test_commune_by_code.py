"""Tests for GET /communes/{code} (one commune by its INSEE code)."""

import pytest
from helpers import assert_feature

FIELDS_WITH_REGION = (
    "nom,code,codeDepartement,siren,codeEpci,CodeRegion,codesPostaux,population,region"
)


@pytest.mark.parametrize(
    ("url", "expected_nom"),
    [
        ("/communes/44109", "Nantes"),
        ("/communes/49126", "Orée d'Anjou"),
        ("/communes/19146", "Naves"),
        ("/communes/93066", "Saint-Denis"),
        ("/communes/59409", "Monchecourt"),
        ("/communes/2B143", "Linguizzetta"),
        ("/communes/69123", "Lyon"),
        ("/communes/88212", "Grand"),
        # Arrondissements are served by code too.
        ("/communes/75114", "Paris 14e Arrondissement"),
        # `type` does not change a lookup by code.
        (
            "/communes/13210?type=arrondissement-municipal,commune-actuelle",
            "Marseille 10e Arrondissement",
        ),
        ("/communes/69123?type=arrondissement-municipal,commune-actuelle", "Lyon"),
    ],
)
def test_get_commune(get_json, url, expected_nom):
    body = get_json(url)
    assert isinstance(body, dict)
    assert body["code"] == url.split("/")[2].split("?")[0]
    assert body["nom"] == expected_nom
    assert {"codeDepartement", "codeRegion", "codesPostaux", "population"} <= set(body)


def test_get_arrondissement_has_no_siren_nor_epci(get_json):
    body = get_json("/communes/75114")
    assert body["siren"] is None
    assert body["codeEpci"] is None
    assert body["codesPostaux"] == ["75014"]


@pytest.mark.parametrize(
    ("url", "expected_code"),
    [
        (f"/communes/49126?fields={FIELDS_WITH_REGION}", "49126"),
        (f"/communes/44109?fields={FIELDS_WITH_REGION}", "44109"),
    ],
)
def test_get_commune_with_region_field(get_json, url, expected_code):
    body = get_json(url)
    assert body["code"] == expected_code
    assert set(body) == {
        "nom",
        "code",
        "codeDepartement",
        "siren",
        "codeEpci",
        "codesPostaux",
        "population",
        "region",
    }
    assert body["region"] == {"code": "52", "nom": "Pays de la Loire"}


def test_get_commune_restricted_fields(get_json):
    body = get_json("/communes/44109?fields=nom,code,siren")
    assert body == {"nom": "Nantes", "code": "44109", "siren": "214401093"}


@pytest.mark.parametrize(
    ("url", "expected_code", "geometry_types"),
    [
        # `nom` is ignored on a lookup by code.
        (
            "/communes/44109?nom=Versailles&fields=code,nom&geometry=contour&format=geojson",
            "44109",
            {"Polygon", "MultiPolygon"},
        ),
        (
            "/communes/44109?nom=Versailles&fields=code,nom&geometry=bbox&format=geojson",
            "44109",
            {"Polygon"},
        ),
        (
            "/communes/44109?nom=paris&fields=code,nom&geometry=bbox&format=geojson",
            "44109",
            {"Polygon"},
        ),
        (
            "/communes/44109?fields=code,nom&geometry=mairie&format=geojson",
            "44109",
            {"Point"},
        ),
        (
            "/communes/27229?fields=code,nom&geometry=contour&format=geojson",
            "27229",
            {"Polygon", "MultiPolygon"},
        ),
        (
            "/communes/91114?fields=code,nom&geometry=bbox&format=geojson",
            "91114",
            {"Polygon"},
        ),
    ],
)
def test_get_commune_geojson_code_nom(get_json, url, expected_code, geometry_types):
    body = get_json(url)
    assert_feature(body, geometry_types)
    assert set(body["properties"]) == {"code", "nom"}
    assert body["properties"]["code"] == expected_code


@pytest.mark.parametrize(
    ("url", "expected_code"),
    [
        (
            f"/communes/64445?nom=marseille&fields={FIELDS_WITH_REGION}"
            "&format=geojson&geometry=contour",
            "64445",
        ),
        (
            "/communes/44015?fields=nom,code,codeDepartement,siren,codeEpci,CodeRegion,"
            "population&format=geojson&geometry=contour&limit=1",
            "44015",
        ),
    ],
)
def test_get_commune_geojson_contour(get_json, url, expected_code):
    body = get_json(url)
    assert_feature(body, {"Polygon", "MultiPolygon"})
    assert body["properties"]["code"] == expected_code
    assert "CodeRegion" not in body["properties"]


def test_get_commune_not_found_commune_deleguee(api_get):
    # 49069 (Champtoceaux) is a commune déléguée, not a commune: see
    # /communes_associees_deleguees/49069.
    response = api_get("/communes/49069")
    assert response.status_code == 404
    assert "49069" in response.json()["detail"]


@pytest.mark.parametrize(
    ("query", "expected_keys"),
    [
        ("fields=contour", {"nom", "code", "contour"}),
        ("fields=bbox,contour", {"nom", "code", "bbox", "contour"}),
        ("fields=contour,mairie", {"nom", "code", "contour", "mairie"}),
        ("geometry=bbox&fields=contour", {"nom", "code", "contour"}),
    ],
)
def test_get_commune_contour_fields(get_json, query, expected_keys):
    """These used to fail with a 500 (missing centre_geojson / bbox_geojson)."""
    body = get_json(f"/communes/75056?{query}")
    assert set(body) == expected_keys
    assert body["contour"]["type"] in ("Polygon", "MultiPolygon")
