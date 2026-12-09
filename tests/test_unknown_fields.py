"""fields= with a field the endpoint doesn't offer, as in the legacy API.

The field is ignored (no 400 / 422); the known fields are still returned. If
no requested field is known, only nom and code are returned. An empty
fields= gives the default fields, like no fields at all.
"""

import pytest

# (path with filters, a known non-default field of that endpoint, a field
# that exists on other endpoints but not on this one). {aom} is replaced
# with an AOM code.
ENDPOINTS = [
    ("/communes?codeDepartement=2A", "population", "aom"),
    ("/communes/2A004", "population", "competences"),
    ("/communes_associees_deleguees?codeDepartement=01", "surface", "population"),
    ("/communes_associees_deleguees/01015", "surface", "codesPostaux"),
    ("/departements", "codeChefLieu", "population"),
    ("/departements/2A", "codeChefLieu", "mairie"),
    ("/departements/2A/communes", "population", "aom"),
    ("/regions", "codeChefLieu", "population"),
    ("/regions/94", "codeChefLieu", "codeRegion"),
    ("/regions/94/departements", "codeChefLieu", "population"),
    ("/epcis?codeDepartement=2A", "type", "mairie"),
    ("/epcis/200054807", "type", "codesPostaux"),
    ("/epcis/200054807/communes", "population", "aom"),
    ("/groupement_collectivites_territoriales?codeDepartement=2A", "type", "mairie"),
    ("/groupement_collectivites_territoriales/255900441", "type", "zone"),
    ("/aom?limit=3", "nbCommunes", "population"),
    ("/aom/{aom}", "nbCommunes", "population"),
]


@pytest.fixture(scope="module")
def aom_code(get_json):
    return get_json("/aom?limit=1")[0]["code"]


def url_for(path, aom, query):
    path = path.replace("{aom}", aom)
    return f"{path}{'&' if '?' in path else '?'}{query}"


def items_of(body):
    """Property dicts of a list, an object, a Feature or a FeatureCollection."""
    if isinstance(body, list):
        return body
    if body.get("type") == "FeatureCollection":
        return [feature["properties"] for feature in body["features"]]
    if body.get("type") == "Feature":
        return [body["properties"]]
    return [body]


@pytest.mark.parametrize(("path", "known", "other"), ENDPOINTS)
@pytest.mark.parametrize("fmt", ["json", "geojson"])
def test_only_unknown_fields_give_nom_and_code(
    get_json, aom_code, path, known, other, fmt
):
    for fields in ("inconnu", other, f"inconnu,{other}"):
        items = items_of(
            get_json(url_for(path, aom_code, f"fields={fields}&format={fmt}"))
        )
        assert items, fields
        assert all(set(item) == {"nom", "code"} for item in items), fields


@pytest.mark.parametrize(("path", "known", "other"), ENDPOINTS)
def test_unknown_fields_are_dropped(get_json, aom_code, path, known, other):
    items = get_json(url_for(path, aom_code, f"fields=inconnu,{known},{other}"))
    items = items if isinstance(items, list) else [items]
    assert items
    assert all(set(item) == {"nom", "code", known} for item in items)


@pytest.mark.parametrize(("path", "known", "other"), ENDPOINTS)
def test_empty_fields_give_defaults(get_json, aom_code, path, known, other):
    plain = path.replace("{aom}", aom_code)
    assert get_json(url_for(path, aom_code, "fields=")) == get_json(plain)
