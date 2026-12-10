"""format=geojson and geometry= on every data endpoint.

Lists answer a FeatureCollection with the same items, in the same order, as
their JSON output; the geometry of each Feature is chosen with geometry
(centre by default) and is not repeated in the properties. Single entities
answer a Feature, also with the centre by default. As in the legacy API, an
unknown geometry falls back to the centre and an unknown format to json
(no 422).
"""

import pytest
from helpers import codes

GRAND_PARIS = "200054781"  # Métropole du Grand Paris (EPCI)
AIX_MARSEILLE = "200054807"  # Métropole d'Aix-Marseille-Provence (EPCI)
ARBIGNIEU = "01015"  # A commune déléguée

GEOMETRY_TYPES = {
    "centre": {"Point"},
    "mairie": {"Point"},
    "bbox": {"Polygon"},
    "contour": {"Polygon", "MultiPolygon"},
}
COMMUNE_GEOMETRIES = ["centre", "contour", "bbox", "mairie"]
OTHER_GEOMETRIES = ["centre", "contour", "bbox"]


@pytest.fixture(scope="module")
def aom_code(get_json):
    return get_json("/aom?limit=1")[0]["code"]


# List endpoints: (path and query without format/geometry, allowed geometries).
# Filters keep the answers small; {aom} is replaced with an AOM code.
LISTS = [
    ("/communes?codeDepartement=2A", COMMUNE_GEOMETRIES),
    ("/communes_associees_deleguees?codeDepartement=01", OTHER_GEOMETRIES),
    ("/departements", OTHER_GEOMETRIES),
    ("/departements/2A/communes", COMMUNE_GEOMETRIES),
    ("/regions", OTHER_GEOMETRIES),
    ("/regions/94/departements", OTHER_GEOMETRIES),
    ("/regions/94/communes", COMMUNE_GEOMETRIES),
    ("/epcis?type=METRO", OTHER_GEOMETRIES),
    (f"/epcis/{AIX_MARSEILLE}/communes", COMMUNE_GEOMETRIES),
    ("/groupement_collectivites_territoriales?type=METRO", OTHER_GEOMETRIES),
    (
        f"/groupement_collectivites_territoriales/{AIX_MARSEILLE}/communes",
        COMMUNE_GEOMETRIES,
    ),
    ("/aom?limit=20", OTHER_GEOMETRIES),
    ("/aom/{aom}/communes", COMMUNE_GEOMETRIES),
]
LIST_CASES = [
    pytest.param(path, geometry, id=f"{path}-{geometry}")
    for path, geometries in LISTS
    for geometry in geometries
]

# Single-entity endpoints: (path, allowed geometries, default geometry).
BY_CODE = [
    ("/communes/2A004", COMMUNE_GEOMETRIES, "centre"),
    (f"/communes_associees_deleguees/{ARBIGNIEU}", OTHER_GEOMETRIES, "centre"),
    ("/departements/2A", OTHER_GEOMETRIES, "centre"),
    ("/regions/94", OTHER_GEOMETRIES, "centre"),
    (f"/epcis/{GRAND_PARIS}", OTHER_GEOMETRIES, "centre"),
    (
        f"/groupement_collectivites_territoriales/{AIX_MARSEILLE}",
        OTHER_GEOMETRIES,
        "centre",
    ),
    ("/aom/{aom}", OTHER_GEOMETRIES, "centre"),
]
BY_CODE_CASES = [
    pytest.param(path, geometry, id=f"{path}-{geometry}")
    for path, geometries, _ in BY_CODE
    for geometry in geometries
]


def with_params(path: str, aom: str, **params: str) -> str:
    """path (with {aom} filled in) plus these query parameters."""
    path = path.replace("{aom}", aom)
    query = "&".join(f"{key}={value}" for key, value in params.items())
    return f"{path}{'&' if '?' in path else '?'}{query}" if query else path


def assert_geometries(features, geometry):
    """Each geometry has the expected type; a few entities have no geometry
    in the database (null), but not most of them."""
    geometries = [f["geometry"] for f in features]
    present = [g for g in geometries if g is not None]
    assert len(present) >= len(geometries) / 2, "most geometries are null"
    for g in present:
        assert g["type"] in GEOMETRY_TYPES[geometry]
        assert g["coordinates"]


# --- lists --------------------------------------------------------------------------


@pytest.mark.parametrize(("path", "geometry"), LIST_CASES)
def test_list_geojson(get_json, aom_code, path, geometry):
    json_body = get_json(with_params(path, aom_code))
    body = get_json(with_params(path, aom_code, format="geojson", geometry=geometry))
    assert body["type"] == "FeatureCollection"
    assert body["features"], "no feature"
    # Same items, same order, same properties as the JSON output.
    assert codes(body) == codes(json_body)
    for feature, item in zip(body["features"], json_body):
        assert feature["type"] == "Feature"
        assert set(feature["properties"]) == set(item)
    assert_geometries(body["features"], geometry)


@pytest.mark.parametrize(("path", "geometries"), LISTS)
def test_list_geojson_default_is_centre(get_json, aom_code, path, geometries):
    body = get_json(with_params(path, aom_code, format="geojson"))
    centre = get_json(with_params(path, aom_code, format="geojson", geometry="centre"))
    assert body == centre


@pytest.mark.parametrize(("path", "geometries"), LISTS)
def test_list_no_geometry_field_in_properties(get_json, aom_code, path, geometries):
    # As in the legacy API: in GeoJSON no geometry field is a property, even
    # when fields asks for it (the Feature's own geometry or another one).
    body = get_json(
        with_params(
            path,
            aom_code,
            format="geojson",
            geometry="contour",
            fields="nom,code,contour,centre,bbox",
        )
    )
    for feature in body["features"]:
        assert set(feature["properties"]) <= {"nom", "code", "_score"}


@pytest.mark.parametrize(("path", "geometries"), LISTS)
def test_list_json_ignores_geometry(get_json, aom_code, path, geometries):
    # geometry only applies to format=geojson.
    assert get_json(with_params(path, aom_code, geometry="bbox")) == get_json(
        with_params(path, aom_code)
    )


@pytest.mark.parametrize(
    "path",
    [
        "/communes_associees_deleguees?nom=arbignieu",
        "/departements?nom=corse",
        "/regions?nom=corse",
        "/departements?nom=corse&codeRegion=94",
        "/groupement_collectivites_territoriales?nom=marseille",
        "/aom?nom=lyon",
    ],
)
def test_list_nom_search_geojson(get_json, path):
    json_body = get_json(path)
    body = get_json(f"{path}&format=geojson&geometry=bbox")
    assert codes(body) == codes(json_body)
    scores = [f["properties"]["_score"] for f in body["features"]]
    assert scores == [item["_score"] for item in json_body]
    assert_geometries(body["features"], "bbox")


@pytest.mark.parametrize(
    "path",
    [
        "/communes_associees_deleguees",
        "/departements",
        "/regions",
        "/groupement_collectivites_territoriales",
        "/aom",
    ],
)
def test_list_nom_without_letter_geojson(api_get, path):
    # A name made only of separators has no letter: 400 (see test_nom_rules.py).
    response = api_get(f"{path}?nom=%20&format=geojson")
    assert response.status_code == 400


# --- single entities ----------------------------------------------------------------


@pytest.mark.parametrize(("path", "geometry"), BY_CODE_CASES)
def test_by_code_geojson(get_json, aom_code, path, geometry):
    json_body = get_json(with_params(path, aom_code))
    feature = get_json(with_params(path, aom_code, format="geojson", geometry=geometry))
    assert feature["type"] == "Feature"
    assert feature["properties"]["code"] == json_body["code"]
    assert feature["geometry"]["type"] in GEOMETRY_TYPES[geometry]
    if geometry != "mairie":
        # Same geometry as the field of the JSON output.
        field = get_json(with_params(path, aom_code, fields=geometry))[geometry]
        assert feature["geometry"] == field


@pytest.mark.parametrize(("path", "geometry"), BY_CODE_CASES)
def test_by_code_no_geometry_field_in_properties(get_json, aom_code, path, geometry):
    # As in the legacy API: in GeoJSON no geometry field is a property, even
    # when fields asks for it (the Feature's own geometry or another one).
    other = "bbox" if geometry != "bbox" else "centre"
    feature = get_json(
        with_params(
            path,
            aom_code,
            format="geojson",
            geometry=geometry,
            fields=f"nom,code,{geometry},{other}",
        )
    )
    assert set(feature["properties"]) == {"nom", "code"}


@pytest.mark.parametrize(("path", "geometries", "default"), BY_CODE)
def test_by_code_geojson_default(get_json, aom_code, path, geometries, default):
    feature = get_json(with_params(path, aom_code, format="geojson"))
    expected = get_json(with_params(path, aom_code, format="geojson", geometry=default))
    assert feature == expected


# --- unknown values: legacy fallback -----------------------------------------------

ALL_PATHS = [path for path, _ in LISTS] + [path for path, _, _ in BY_CODE]


@pytest.mark.parametrize("path", ALL_PATHS)
@pytest.mark.parametrize("geometry", ["foo", ""])
def test_unknown_geometry_falls_back_to_default(get_json, aom_code, path, geometry):
    body = get_json(with_params(path, aom_code, format="geojson", geometry=geometry))
    assert body == get_json(with_params(path, aom_code, format="geojson"))


@pytest.mark.parametrize("path", ALL_PATHS)
def test_unknown_format_falls_back_to_json(get_json, aom_code, path):
    body = get_json(with_params(path, aom_code, format="foo"))
    assert body == get_json(with_params(path, aom_code))


@pytest.mark.parametrize(
    ("path", "geometry"),
    [(path, "mairie") for path, geometries, _ in BY_CODE if "mairie" not in geometries]
    + [(path, "mairie") for path, geometries in LISTS if "mairie" not in geometries],
)
def test_mairie_falls_back_where_unavailable(get_json, aom_code, path, geometry):
    # No mairie outside communes (none for COMA / COMD either): the default
    # geometry, like the legacy API.
    body = get_json(with_params(path, aom_code, format="geojson", geometry=geometry))
    assert body == get_json(with_params(path, aom_code, format="geojson"))


def test_communes_associees_deleguees_contour_field(get_json):
    # contour turns on the mairie -> centre fallback, which only exists for COM.
    body = get_json(
        f"/communes_associees_deleguees?chefLieu={ARBIGNIEU}&fields=contour"
    )
    assert body
    assert all(item["contour"]["type"] in GEOMETRY_TYPES["contour"] for item in body)


def test_unfiltered_epcis_geojson(get_json):
    # The legacy API refuses this call (400); here: every EPCI, with the
    # centre as geometry by default (null for the EPCIs without geometry).
    body = get_json("/epcis?format=geojson")
    assert body["type"] == "FeatureCollection"
    assert codes(body) == codes(get_json("/epcis"))
    assert_geometries(body["features"], "centre")
