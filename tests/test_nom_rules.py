"""Rules of nom= searches, on every endpoint that accepts nom.

- No letter once normalized (accents, separators and digits removed): 400.
- 1 or 2 letters: exact name only (16 communes have such names: Y, Eu, Oz...).
- 3 letters or more: names with a word starting with each word of the query,
  ranked by _score (legacy scoring, see tests/test_nom_score.py).
- Without limit: at most 50 results.
- With lat and lon: nom is ignored.
- Nested lists (/departements/{code}/communes...) have no nom search: nom
  and boost are ignored, as on the legacy API.
"""

import pytest

NOM_LISTS = [
    "/communes",
    "/communes_associees_deleguees",
    "/departements",
    "/regions",
    "/epcis",
    "/aom",
    "/groupement_collectivites_territoriales",
]

NESTED_LISTS = [
    "/departements/62/communes",
    "/regions/53/departements",
    "/regions/53/communes",
    "/epcis/200046977/communes",
    "/groupement_collectivites_territoriales/200046977/communes",
    "/aom/200041630/communes",
]


@pytest.mark.parametrize("path", NOM_LISTS)
@pytest.mark.parametrize("nom", ["123", "%20", "--", "'"])
def test_nom_without_letter_is_400(api_get, path, nom):
    response = api_get(f"{path}?nom={nom}")
    assert response.status_code == 400
    assert "nom" in response.json()["detail"]


@pytest.mark.parametrize(
    ("url", "expected_codes"),
    [
        ("/communes?nom=eu", ["76255"]),
        ("/communes?nom=Y", ["80829"]),
        ("/communes?nom=O%C3%B4", ["31404"]),  # Oô
        ("/communes?nom=sa", []),
        ("/communes_associees_deleguees?nom=fa", ["11131"]),
        ("/departements?nom=ai", []),
    ],
)
def test_short_nom_is_exact_match(get_json, url, expected_codes):
    assert [item["code"] for item in get_json(url)] == expected_codes


@pytest.mark.parametrize("path", NESTED_LISTS)
@pytest.mark.parametrize("query", ["nom=saint", "nom=123", "nom=saint&boost=surface"])
def test_nested_lists_ignore_nom(get_json, path, query):
    """No nom search on nested lists: the whole list, without _score."""
    body = get_json(f"{path}?{query}&fields=code")
    assert body
    assert body == get_json(f"{path}?fields=code")
    assert all("_score" not in item for item in body)


@pytest.mark.parametrize("nom", ["paris", "eu", "123", "zzzz"])
def test_nom_is_ignored_with_lat_lon(get_json, nom):
    """lat/lon give the commune at the point, whatever nom says (no filter,
    no 400, no _score)."""
    body = get_json(f"/communes?nom={nom}&lat=47.2186&lon=-1.5536")
    assert body == get_json("/communes?lat=47.2186&lon=-1.5536")
    assert [c["code"] for c in body] == ["44109"]


@pytest.mark.parametrize(
    "url",
    [
        "/communes?nom=saint",
        "/communes_associees_deleguees?nom=saint",
        "/epcis?nom=communaute",
        "/groupement_collectivites_territoriales?nom=syndicat",
    ],
)
def test_nom_default_limit(get_json, url):
    assert len(get_json(url)) == 50
    # Each of these searches has more than 50 matches: limit lifts the cap.
    assert len(get_json(f"{url}&limit=1000")) > 50


def test_nom_default_limit_geojson(get_json):
    body = get_json("/communes?nom=saint&format=geojson")
    assert len(body["features"]) == 50


def test_lists_without_nom_are_not_limited(get_json):
    assert len(get_json("/communes?codeDepartement=62&fields=code")) > 50
    assert len(get_json("/regions")) == 18
