"""limit/offset on commune lists (built as JSON by SQLite).

Each page must be the matching slice of the full list, sorted by code.
"""

import pytest
from helpers import codes

LISTS = [
    "/communes?codeDepartement=2A",
    "/departements/13/communes",
    "/regions/94/communes",
    "/epcis/200054781/communes",
]


@pytest.mark.parametrize("url", LISTS)
@pytest.mark.parametrize(
    ("limit", "offset"),
    [(5, 3), (None, 7), (1, 0), (3, 100000), (None, 100000)],
)
def test_commune_list_pages(get_json, url, limit, offset):
    full = codes(get_json(url))
    assert full == sorted(full)
    sep = "&" if "?" in url else "?"
    query = (f"limit={limit}&" if limit else "") + f"offset={offset}"
    page = codes(get_json(f"{url}{sep}{query}"))
    end = offset + limit if limit else None
    assert page == full[offset:end]


NOM_LISTS = [
    "/communes?nom=saint",
    "/communes?nom=saint&boost=population",
    "/departements/13/communes?nom=saint",
    "/regions/94/communes?nom=san",
]


@pytest.mark.parametrize("url", NOM_LISTS)
@pytest.mark.parametrize(("limit", "offset"), [(5, 3), (None, 7), (2, 100000)])
def test_nom_search_pages(get_json, url, limit, offset):
    """A page of a nom search is the slice of the full ranked list.
    Without limit, a nom search returns at most 50 results."""
    full = get_json(f"{url}&limit=1000")
    assert full
    scores = [c["_score"] for c in full]
    assert scores == sorted(scores, reverse=True)
    query = (f"limit={limit}&" if limit else "") + f"offset={offset}"
    page = get_json(f"{url}&{query}")
    end = offset + (limit or 50)
    assert page == full[offset:end]


def test_nom_search_geojson_has_score(get_json):
    body = get_json("/communes?nom=paris&format=geojson&limit=3")
    assert body["type"] == "FeatureCollection"
    first = body["features"][0]
    assert first["properties"]["code"] == "75056"
    # Score de l'API historique (nom exact en tête, score non maximal).
    assert first["properties"]["_score"] == pytest.approx(0.43268583708592734)
    assert first["geometry"]["type"] == "Point"


def test_nom_search_arrondissements(get_json):
    """The ranked rows are matched by code and type_commune (here ARM)."""
    body = get_json("/communes?nom=lyon&type=arrondissement-municipal")
    assert len(body) == 9
    assert all(c["code"].startswith("6938") for c in body)
    assert all(0 < c["_score"] <= 1 for c in body)
