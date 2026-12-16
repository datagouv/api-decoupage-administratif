"""Tests for the SQLite-built JSON of /epcis and /groupement_collectivites_territoriales."""

import pytest
from helpers import assert_feature, codes

GRAND_PARIS = "200054781"  # Métropole du Grand Paris (EPCI)
SMTD = "255900441"  # SM des transports du Douaisis (groupement, not an EPCI)
POLYGONS = {"Polygon", "MultiPolygon"}


@pytest.mark.parametrize("base", ["/epcis", "/groupement_collectivites_territoriales"])
def test_list_pages(get_json, base):
    # Used to answer 500: OFFSET was written before LIMIT.
    full = get_json(f"{base}?limit=40")
    assert get_json(f"{base}?limit=5&offset=10") == full[10:15]
    total = len(get_json(base))
    assert len(get_json(f"{base}?offset={total - 3}")) == 3


@pytest.mark.parametrize("base", ["/epcis", "/groupement_collectivites_territoriales"])
def test_nom_search_pages(get_json, base):
    full = get_json(f"{base}?nom=pays&limit=10")
    assert full and all("_score" in item for item in full)
    assert get_json(f"{base}?nom=pays&limit=3&offset=2") == full[2:5]


def test_surface_stored(get_json):
    # surface is computed when loading: same value with or without contour.
    alone = get_json(f"/epcis/{GRAND_PARIS}?fields=surface")["surface"]
    with_contour = get_json(f"/epcis/{GRAND_PARIS}?fields=surface,contour")
    assert alone == with_contour["surface"] == pytest.approx(81509.13)


def test_groupement_by_code(get_json):
    # Used to answer 500 (arguments passed in the wrong order).
    body = get_json(f"/groupement_collectivites_territoriales/{SMTD}?fields=population")
    assert body["code"] == SMTD
    assert body["population"] == 221700  # BANATIC 2026
    assert isinstance(body["population"], int)


@pytest.mark.parametrize(
    "base", [f"/epcis/{GRAND_PARIS}", f"/groupement_collectivites_territoriales/{SMTD}"]
)
@pytest.mark.parametrize(
    ("geometry", "types"),
    [
        (None, {"Point"}),
        ("centre", {"Point"}),
        ("bbox", {"Polygon"}),
        ("contour", POLYGONS),
    ],
)
def test_by_code_geojson_geometry(get_json, base, geometry, types):
    # The Feature geometry follows the geometry parameter (centre by default),
    # with or without fields.
    url = f"{base}?format=geojson" + (f"&geometry={geometry}" if geometry else "")
    feature = get_json(url)
    assert_feature(feature, types)
    assert {"nom", "code"} <= set(feature["properties"])
    expected = get_json(f"{base}?fields={geometry or 'centre'}")[geometry or "centre"]
    assert feature["geometry"] == expected
    with_fields = get_json(url + "&fields=nom,population")
    assert with_fields["geometry"] == expected
    assert set(with_fields["properties"]) == {"nom", "code", "population"}


def test_by_code_geojson_unknown_geometry(get_json):
    # Unknown geometry: centre, the default, like the legacy API.
    assert get_json(f"/epcis/{GRAND_PARIS}?format=geojson&geometry=foo") == get_json(
        f"/epcis/{GRAND_PARIS}?format=geojson"
    )


def test_list_geojson_geometry(get_json):
    body = get_json("/epcis?format=geojson&geometry=bbox&limit=3")
    assert len(body["features"]) == 3
    for feature in body["features"]:
        assert_feature(feature, {"Polygon"})
    assert codes(body) == codes(get_json("/epcis?limit=3"))


# --- /groupement_collectivites_territoriales?type= ----------------------------------

GROUPEMENTS = "/groupement_collectivites_territoriales"


@pytest.fixture(scope="module")
def all_groupement_types(get_json):
    """{code: type} of every groupement, to compare the filtered lists with."""
    return {g["code"]: g["type"] for g in get_json(f"{GROUPEMENTS}?fields=type")}


def test_groupement_types_include_non_epci(all_groupement_types):
    # Any nature is accepted here, not only the EPCI ones.
    assert {"CC", "CA", "SIVU", "SIVOM", "SMF", "PETR"} <= set(
        all_groupement_types.values()
    )


@pytest.mark.parametrize(
    ("url", "types"),
    [
        (f"{GROUPEMENTS}?type=SIVOM&fields=type", {"SIVOM"}),
        (f"{GROUPEMENTS}?type=SIVU,SIVOM&fields=type", {"SIVU", "SIVOM"}),
        (f"{GROUPEMENTS}?type=SIVU&type=SIVOM&fields=type", {"SIVU", "SIVOM"}),
        (f"{GROUPEMENTS}?type=CC,SIVOM,SIVOM&fields=type", {"CC", "SIVOM"}),
    ],
)
def test_groupements_by_type(get_json, all_groupement_types, url, types):
    # Several types used to keep only the last one.
    body = get_json(url)
    found = codes(body)
    assert len(found) == len(set(found)), "duplicate codes"
    assert {g["type"] for g in body} == types
    assert set(found) == {
        code for code, nature in all_groupement_types.items() if nature in types
    }


def test_groupements_unknown_type_is_empty(get_json):
    assert get_json(f"{GROUPEMENTS}?type=foo") == []


def test_groupements_type_with_departement(get_json):
    body = get_json(f"{GROUPEMENTS}?type=CA,METRO&codeDepartement=13&fields=type")
    assert {g["type"] for g in body} == {"CA", "METRO"}
    assert "200054807" in codes(body)  # Métropole d'Aix-Marseille-Provence


@pytest.mark.parametrize(
    "url",
    [
        "/epcis?fields=code,population",
        f"/epcis/{GRAND_PARIS}?fields=population",
        "/groupement_collectivites_territoriales?fields=code,population",
        f"/groupement_collectivites_territoriales/{SMTD}?fields=population",
    ],
)
def test_population_is_integer(get_json, url):
    # As in the legacy API: an integer in JSON and in GeoJSON properties
    # (stored as INTEGER by build_data/7_load_into_spatialite.py).
    for fmt in ("json", "geojson"):
        body = get_json(f"{url}&format={fmt}")
        if fmt == "geojson":
            items = [f["properties"] for f in body.get("features", [body])]
        else:
            items = body if isinstance(body, list) else [body]
        values = [item["population"] for item in items]
        assert values and all(type(v) is int for v in values), (fmt, values[:3])
