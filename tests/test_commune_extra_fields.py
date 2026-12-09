"""Tests for the commune fields aom, intercommunalites and competences
(same rules as before commit b8a9e88, where they were last available)."""

import pytest

PARIS = "75056"
GRAND_PARIS = "200054781"  # Métropole du Grand Paris (EPCI)


def test_aom_by_code(get_json):
    body = get_json(f"/communes/{PARIS}?fields=aom")
    assert set(body) == {"nom", "code", "aom"}
    assert set(body["aom"]) == {"code", "nom"}
    assert body["aom"]["code"]
    feature = get_json(f"/communes/{PARIS}?fields=aom&format=geojson")
    assert feature["properties"]["aom"] == body["aom"]


@pytest.mark.parametrize(
    "url",
    [
        "/communes?codeDepartement=2A&fields=aom",
        "/communes?lat=48.85&lon=2.35&fields=aom",
        f"/epcis/{GRAND_PARIS}/communes?fields=aom",
        "/departements/75/communes?fields=aom",
    ],
)
def test_aom_only_by_code(get_json, url):
    # Ignored outside /communes/{code}, like any field an endpoint doesn't offer.
    items = get_json(url)
    assert items
    assert all(set(item) == {"nom", "code"} for item in items)


def test_intercommunalites(get_json):
    body = get_json(f"/communes/{PARIS}?fields=intercommunalites")
    intercos = body["intercommunalites"]
    assert intercos
    assert GRAND_PARIS in {i["siren"] for i in intercos}
    for interco in intercos:
        assert set(interco) == {"siren", "nom", "nature", "categorie", "competences"}
        assert interco["competences"] == sorted(interco["competences"])
    keys = [(i["nature"], i["nom"]) for i in intercos]
    assert keys == sorted(keys)


@pytest.mark.parametrize(
    "url",
    [
        "/communes?codeDepartement=2A&fields=intercommunalites",
        "/communes?lat=48.85&lon=2.35&fields=intercommunalites",
        "/communes?nom=ajaccio&fields=intercommunalites",
        f"/epcis/{GRAND_PARIS}/communes?fields=intercommunalites&limit=2",
    ],
)
def test_intercommunalites_on_commune_lists(get_json, url):
    body = get_json(url)
    assert body
    for commune in body:
        assert isinstance(commune["intercommunalites"], list)


def test_intercommunalites_not_on_communes_associees(get_json):
    # Field not offered on /communes_associees_deleguees: ignored, as in the
    # legacy API.
    body = get_json("/communes_associees_deleguees/01015?fields=intercommunalites")
    assert set(body) == {"nom", "code"}


@pytest.mark.parametrize(
    "base",
    [f"/epcis/{GRAND_PARIS}", "/groupement_collectivites_territoriales/200054781"],
)
def test_competences_on_group_communes(get_json, base):
    body = get_json(f"{base}/communes?fields=competences&limit=5")
    assert len(body) == 5
    for commune in body:
        assert set(commune) == {"nom", "code", "competences"}
        assert commune["competences"] == sorted(commune["competences"])
    assert any(commune["competences"] for commune in body)
    assert get_json(f"{base}/communes?fields=competences&limit=3&offset=2") == body[2:5]


@pytest.mark.parametrize(
    "url",
    [
        f"/communes/{PARIS}?fields=competences",
        "/communes?codeDepartement=2A&fields=competences",
        "/departements/75/communes?fields=competences",
    ],
)
def test_competences_only_on_group_communes(get_json, url):
    # Ignored outside the communes of a group, like any field an endpoint
    # doesn't offer.
    body = get_json(url)
    items = body if isinstance(body, list) else [body]
    assert items
    assert all(set(item) == {"nom", "code"} for item in items)
