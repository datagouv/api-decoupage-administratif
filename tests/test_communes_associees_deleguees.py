"""Tests for GET /communes_associees_deleguees and /communes_associees_deleguees/{code}."""

import pytest
from helpers import codes

TYPES = {"commune-associee", "commune-deleguee"}


def test_list_all(get_json):
    body = get_json("/communes_associees_deleguees")
    assert 2000 <= len(body) <= 3000
    assert {c["type"] for c in body} == TYPES
    for commune in body[:50]:
        assert {"nom", "code", "chefLieu", "type", "codeDepartement"} <= set(commune)


def test_list_by_chef_lieu(get_json):
    body = get_json("/communes_associees_deleguees?chefLieu=50129")
    # Cherbourg-en-Cotentin: 5 communes déléguées.
    assert sorted(codes(body)) == ["50129", "50173", "50203", "50416", "50602"]
    assert {c["chefLieu"] for c in body} == {"50129"}
    assert {c["type"] for c in body} == {"commune-deleguee"}


def test_list_by_departement_without_any(get_json):
    # The Bouches-du-Rhône have no commune associée or déléguée.
    assert get_json("/communes_associees_deleguees?codeDepartement=13") == []


def test_search_by_nom(get_json):
    body = get_json("/communes_associees_deleguees?nom=Maisnil")
    assert body
    assert "maisnil" in body[0]["nom"].lower()
    assert "_score" in body[0]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "/communes_associees_deleguees/49069",
            {"nom": "Champtoceaux", "chefLieu": "49126", "type": "commune-deleguee"},
        ),
        (
            "/communes_associees_deleguees/80581",
            {"nom": "Namps-au-Mont", "chefLieu": "80582", "type": "commune-associee"},
        ),
    ],
)
def test_get_by_code(get_json, url, expected):
    body = get_json(url)
    assert body["code"] == url.rsplit("/", 1)[1]
    for key, value in expected.items():
        assert body[key] == value


def test_get_by_code_not_found_for_chef_lieu(api_get):
    # 80582 (Namps-Maisnil) is the chef-lieu, a commune, not an associée.
    response = api_get("/communes_associees_deleguees/80582")
    assert response.status_code == 404
    assert "80582" in response.json()["detail"]


def test_associee_by_code_contour_only(get_json):
    """fields=contour used to fail with a 500 (missing centre_geojson)."""
    body = get_json("/communes_associees_deleguees/01015?fields=contour")
    assert set(body) == {"nom", "code", "contour"}
    assert body["contour"]["type"] in ("Polygon", "MultiPolygon")


def test_associees_list_pages(get_json):
    """limit/offset used to fail with a 500; a page is a slice of the list."""
    url = "/communes_associees_deleguees?codeDepartement=14&fields=nom,code"
    full = get_json(url)
    assert len(full) > 20
    assert get_json(f"{url}&limit=5&offset=10") == full[10:15]
    assert get_json(f"{url}&offset=3") == full[3:]


def test_associees_default_fields_and_labels(get_json):
    body = get_json("/communes_associees_deleguees?codeDepartement=14")
    assert body
    for item in body:
        assert set(item) == {
            "nom",
            "code",
            "chefLieu",
            "type",
            "codeDepartement",
            "codeEpci",
            "codeRegion",
        }
        assert item["type"] in ("commune-deleguee", "commune-associee")
        assert item["codeDepartement"] == "14"
