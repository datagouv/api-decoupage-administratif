"""Tests for GET /epcis, /epcis/{code} and /epcis/{code}/communes."""

import pytest
from helpers import assert_feature_collection, codes

EPCI_DEFAULT_FIELDS = {"nom", "code", "codesDepartements", "codesRegions", "population"}


# --- /epcis -----------------------------------------------------------------------


# EPCIs whose members could not be resolved to INSEE codes when the data
# was built: departements_code / regions_code are NULL in the database and
# the API returns empty lists for them (see commit 3ba77da). Once the data
# is fixed this set should shrink to nothing.
KNOWN_EPCIS_WITHOUT_COMMUNES = {
    "241200658",  # CC du Pays de Salars
    "241200765",  # CC de Lévézou Pareloup
    "245701222",  # CA du Val de Fensch
    "245701362",  # CA Portes de France-Thionville
}


def assert_epci_list(body):
    assert 1200 <= len(body) <= 1300
    found = codes(body)
    assert len(found) == len(set(found)), "duplicate EPCI codes"
    assert {"200054807", "244400404"} <= set(found)
    for epci in body:
        assert set(epci) == EPCI_DEFAULT_FIELDS
        assert isinstance(epci["codesDepartements"], list)
        assert isinstance(epci["codesRegions"], list)
    # Only the known data issues may have empty department / region lists.
    empty = {e["code"] for e in body if not e["codesDepartements"]}
    assert empty <= KNOWN_EPCIS_WITHOUT_COMMUNES
    assert {e["code"] for e in body if not e["codesRegions"]} == empty


def test_list_all(get_json):
    # Used to answer 500: json.loads(None) on EPCIs with NULL
    # departements_code / regions_code.
    assert_epci_list(get_json("/epcis"))


def test_list_with_unknown_parameter(get_json):
    # codesDepartements is not a filter (codeDepartement is): it is ignored
    # and the answer is the same as /epcis.
    body = get_json("/epcis?codesDepartements=21")
    assert_epci_list(body)
    assert body == get_json("/epcis")


def test_list_by_departement(get_json):
    body = get_json("/epcis?codeDepartement=21")
    assert 15 <= len(body) <= 25
    for epci in body:
        assert set(epci) == EPCI_DEFAULT_FIELDS
        assert "21" in epci["codesDepartements"]


def test_list_by_departement_geojson(get_json):
    body = get_json("/epcis?codeDepartement=21&format=geojson&geometry=contour")
    assert_feature_collection(body, {"Polygon", "MultiPolygon"})
    json_codes = codes(get_json("/epcis?codeDepartement=21"))
    assert sorted(codes(body)) == sorted(json_codes)


@pytest.mark.parametrize(
    ("url", "expected_first"),
    [
        ("/epcis?nom=Marseille", "200054807"),
        ("/epcis?nom=M%C3%A9tropole%20Aix-Marseille-Provence", "200054807"),
        ("/epcis?nom=charolais", "200071884"),
        ("/epcis?nom=nantes", "244400404"),
        ("/epcis?nom=d%27Alen%C3%A7on", "246100663"),
        ("/epcis?nom=Alen%C3%A7on", "246100663"),
        ("/epcis?nom=alencon", "246100663"),
    ],
)
def test_search_by_nom(get_json, url, expected_first):
    body = get_json(url)
    assert body, "no result"
    assert body[0]["code"] == expected_first
    scores = [e["_score"] for e in body]
    assert all(0 <= s <= 1 for s in scores)
    assert scores == sorted(scores, reverse=True)


def test_search_by_exact_nom_scores_one(get_json):
    body = get_json("/epcis?nom=M%C3%A9tropole%20Aix-Marseille-Provence")
    assert body[0]["_score"] == 1.0


# --- /epcis/{code} -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected_nom"),
    [
        ("/epcis/200083392", "CA Laval Agglomération"),
        ("/epcis/200039915", "CA Cannes Pays de Lérins"),
        ("/epcis/200054807", "Métropole d'Aix-Marseille-Provence"),
    ],
)
def test_get_epci(get_json, url, expected_nom):
    body = get_json(url)
    assert set(body) == EPCI_DEFAULT_FIELDS
    assert body["code"] == url.rsplit("/", 1)[1]
    assert body["nom"] == expected_nom
    assert body["population"] > 0


# --- /epcis/{code}/communes --------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "epci", "min_count", "max_count", "member"),
    [
        ("/epcis/200071884/communes", "200071884", 40, 50, "71106"),  # Charolles
        ("/epcis/244400404/communes", "244400404", 24, 24, "44109"),  # Nantes
    ],
)
def test_communes_of_epci(get_json, url, epci, min_count, max_count, member):
    body = get_json(url)
    assert min_count <= len(body) <= max_count
    assert {c["codeEpci"] for c in body} == {epci}
    assert member in codes(body)
