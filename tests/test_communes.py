"""Tests for GET /communes (list and search of communes)."""

import re
import unicodedata
from urllib.parse import unquote

import pytest
from helpers import (
    MAX_COMMUNES,
    MIN_COMMUNES,
    assert_feature_collection,
    codes,
)


def letters(nom: str) -> str:
    """Lettres a-z du nom, sans accents (comme nom_recherche)."""
    nfd = unicodedata.normalize("NFD", nom.lower())
    return re.sub(
        r"[^a-z]", "", "".join(c for c in nfd if not unicodedata.combining(c))
    )


DEFAULT_FIELDS = {
    "nom",
    "code",
    "codeDepartement",
    "siren",
    "codeEpci",
    "codeRegion",
    "codesPostaux",
    "population",
}

# The fields list used in many of the URLs. `CodeRegion` (capital C) is
# not a known field, so it is ignored; `region` gives a {code, nom} object.
FIELDS_WITH_REGION = (
    "nom,code,codeDepartement,siren,codeEpci,CodeRegion,codesPostaux,population,region"
)


# --- Whole list --------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "/communes",
        "/communes/",
        "/communes?zone=metro,drom,com",
        # Unknown query parameters are ignored: full list.
        "/communes?evreux",
        "/communes?departement=44",
        "/communes?codeInsee=77001&fields=centre",
    ],
)
def test_list_all_communes(get_json, url):
    body = get_json(url)
    assert isinstance(body, list)
    assert MIN_COMMUNES <= len(body) <= MAX_COMMUNES
    assert "75056" in codes(body)
    # Arrondissements are not listed by default.
    assert "75114" not in codes(body)


def test_list_default_fields(get_json):
    body = get_json("/communes")
    first = body[0]
    assert set(first) <= DEFAULT_FIELDS
    assert {"nom", "code", "codeDepartement", "codeRegion"} <= set(first)


def test_list_fields_json(get_json):
    body = get_json("/communes?format=json&fields=nom,code,codesPostaux")
    assert MIN_COMMUNES <= len(body) <= MAX_COMMUNES
    for commune in body[:50]:
        assert set(commune) == {"nom", "code", "codesPostaux"}


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "/communes?fields=code,nom,surface,departement,zone,population,deleguees",
            {
                "code",
                "nom",
                "surface",
                "departement",
                "zone",
                "population",
                "deleguees",
            },
        ),
        (
            "/communes?fields=code,nom,surface,departement,zone,population,deleguees,associees",
            {
                "code",
                "nom",
                "surface",
                "departement",
                "zone",
                "population",
                "deleguees",
                "associees",
            },
        ),
    ],
)
def test_list_extended_fields(get_json, url, expected):
    body = get_json(url)
    assert MIN_COMMUNES <= len(body) <= MAX_COMMUNES
    first = body[0]
    assert set(first) == expected
    assert set(first["departement"]) == {"code", "nom"}
    assert first["zone"] in {"metro", "drom", "com"}


# --- Zone ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "zones", "min_count", "max_count"),
    [
        ("/communes?zone=drom", {"drom"}, 100, 150),
        ("/communes?zone=com", {"com"}, 50, 150),
        ("/communes?zone=drom,com", {"drom", "com"}, 150, 300),
    ],
)
def test_list_by_zone(get_json, url, zones, min_count, max_count):
    body = get_json(url)
    assert min_count <= len(body) <= max_count
    # Overseas communes only: their codes start with 97 or 98.
    assert all(code[:2] in {"97", "98"} for code in codes(body))
    with_zone = get_json(url + "&fields=code,zone")
    assert {c["zone"] for c in with_zone} == zones


# --- Type: arrondissements -----------------------------------------------------


def test_type_arrondissement_and_commune(get_json):
    body = get_json("/communes?type=arrondissement-municipal,commune-actuelle")
    found = codes(body)
    assert MIN_COMMUNES <= len(body) <= MAX_COMMUNES + 45
    assert "75056" in found  # Paris
    assert "75114" in found  # Paris 14e


def test_type_arrondissement_only(get_json):
    body = get_json("/communes?type=arrondissement-municipal")
    found = set(codes(body))
    # 20 in Paris, 16 in Marseille, 9 in Lyon.
    assert len(found) == 45
    assert {"75101", "13201", "69381"} <= found
    assert "75056" not in found


def test_type_invalid_value(api_get):
    response = api_get("/communes?type=arrondissement-municipa")
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail[0]["loc"] == ["query", "type", 0]


def test_arrondissements_of_parent(get_json):
    body = get_json("/communes?codeParent=69123&type=arrondissement-municipal")
    assert sorted(codes(body)) == [f"6938{i}" for i in range(1, 10)]


def test_arrondissements_of_parent_geojson(get_json):
    body = get_json(
        "/communes?codeParent=69123&type=arrondissement-municipal"
        "&format=geojson&geometry=contour"
    )
    assert_feature_collection(body, {"Polygon", "MultiPolygon"})
    assert sorted(codes(body)) == [f"6938{i}" for i in range(1, 10)]


def test_arrondissements_geojson_all(get_json):
    body = get_json(
        f"/communes?fields={FIELDS_WITH_REGION}"
        "&format=geojson&geometry=contour&type=arrondissement-municipal"
    )
    assert_feature_collection(body, {"Polygon", "MultiPolygon"})
    assert len(body["features"]) == 45
    properties = body["features"][0]["properties"]
    assert set(properties["region"]) == {"code", "nom"}


# --- Code postal ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("/communes?codePostal=69310", ["69149"]),  # Oullins-Pierre-Bénite
        ("/communes?codePostal=93380", ["93066"]),  # Saint-Denis
        ("/communes?codePostal=63100", ["63113"]),  # Clermont-Ferrand
        ("/communes?codePostal=75014", ["75056"]),  # Paris
        ("/communes?codePostal=75014&type=arrondissement-municipal", ["75114"]),
        (
            "/communes?codePostal=75014&type=arrondissement-municipal,commune-actuelle",
            ["75056", "75114"],
        ),
    ],
)
def test_by_code_postal(get_json, url, expected):
    body = get_json(url)
    assert sorted(codes(body)) == expected
    postal_code = url.split("codePostal=")[1][:5]
    for commune in body:
        assert postal_code in commune["codesPostaux"]


def test_by_code_postal_with_fields(get_json):
    body = get_json("/communes?codePostal=44100&fields=centre")
    assert codes(body) == ["44109"]
    assert body[0]["centre"]["type"] == "Point"


@pytest.mark.parametrize(
    "url",
    [
        # These are INSEE codes, not postal codes: nothing matches.
        "/communes?codePostal=93001&fields=centre",
        "/communes?codePostal=77001&fields=centre",
    ],
)
def test_by_code_postal_no_match(get_json, url):
    assert get_json(url) == []


# --- Code INSEE / ancien code ---------------------------------------------------


def test_by_code(get_json):
    body = get_json("/communes?code=01004")
    assert codes(body) == ["01004"]
    assert body[0]["nom"] == "Ambérieu-en-Bugey"


def test_by_code_with_fields(get_json):
    body = get_json("/communes?code=77001&fields=centre")
    assert codes(body) == ["77001"]
    assert body[0]["centre"]["type"] == "Point"


def test_by_code_fields_nom_code_siren(get_json):
    body = get_json("/communes?code=44109&fields=nom,code,siren")
    assert body == [{"nom": "Nantes", "code": "44109", "siren": "214401093"}]


def test_by_code_malformed_query(get_json):
    # "?" instead of "&": the code is "44109?fields=nom,code,siren".
    assert get_json("/communes?code=44109?fields=nom,code,siren") == []


def test_by_ancien_code(get_json):
    body = get_json("/communes?ancienCode=14028&fields=nom,code")
    assert body == [{"nom": "Livarot-Pays-d'Auge", "code": "14371"}]


# --- Département / EPCI ----------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "departement", "min_count", "max_count"),
    [
        ("/communes?codeDepartement=13", "13", 110, 130),
        ("/communes?codeDepartement=06", "06", 150, 170),
        ("/communes?codeDepartement=978", "978", 1, 1),
    ],
)
def test_by_departement(get_json, url, departement, min_count, max_count):
    body = get_json(url)
    assert min_count <= len(body) <= max_count
    assert {c["codeDepartement"] for c in body} == {departement}


def test_by_code_epci(get_json):
    # Used to ignore codeEpci and return every commune (fixed in 0f4d923).
    body = get_json(f"/communes?codeEpci=200054807&fields={FIELDS_WITH_REGION}")
    # Métropole d'Aix-Marseille-Provence: 92 communes.
    assert 80 <= len(body) <= 100
    assert {c["codeEpci"] for c in body} == {"200054807"}
    assert {c["codeDepartement"] for c in body} == {"13", "83", "84"}
    assert {"13055", "13001"} <= set(codes(body))  # Marseille, Aix
    for commune in body:
        assert set(commune) == {
            "nom",
            "code",
            "codeDepartement",
            "siren",
            "codeEpci",
            "codesPostaux",
            "population",
            "region",
        }
        assert commune["region"] == {
            "code": "93",
            "nom": "Provence-Alpes-Côte d'Azur",
        }
    # Same communes as the EPCI's own endpoint.
    members = get_json("/epcis/200054807/communes")
    assert sorted(codes(body)) == sorted(codes(members))


# --- Search by name ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected_first"),
    [
        ("/communes?nom=Sainte-Anastasie", "Sainte-Anastasie"),
        ("/communes?nom=chalinargues", "Chalinargues"),
        ("/communes?nom=Peyrolles", "Peyrolles"),
        ("/communes?nom=Rougemontier", "Rougemontier"),
        ("/communes?nom=Saint-Agnan", "Saint-Agnan"),
        ("/communes?nom=Barraux", "Barraux"),
        ("/communes?nom=Sainte-marie-du-mont", "Sainte-Marie-du-Mont"),
        ("/communes?nom=evreux", "Évreux"),
        ("/communes?nom=bessey", "Bessey"),
        ("/communes?nom=ricamarie", "La Ricamarie"),
        ("/communes?nom=Lifou", "Lifou"),
        ("/communes?nom=grand", "Grand"),
        # Score de l'API historique : les noms courts commençant par « gran »
        # passent devant Grand (pas de nom exact en tête : gran ≠ grand).
        ("/communes?nom=gran", "Granès"),
        ("/communes?nom=HIERE%20SUR%20AMBY", "Hières-sur-Amby"),
        ("/communes?nom=offendorf", "Offendorf"),
        ("/communes?nom=Machecoul-Saint-M%C3%AAme", "Machecoul-Saint-Même"),
        ("/communes?nom=SAINT-VINCENT-SUR-JARD", "Saint-Vincent-sur-Jard"),
        ("/communes?nom=blain", "Blain"),
        ("/communes?nom=nort%20sur%20erdre", "Nort-sur-Erdre"),
        ("/communes?nom=Saint-Barth%C3%A9lemy", "Saint-Barthélemy"),
    ],
)
def test_search_by_nom(get_json, url, expected_first):
    body = get_json(url)
    assert body, "no result"
    assert body[0]["nom"] == expected_first
    scores = [c["_score"] for c in body]
    assert all(0 <= s <= 1 for s in scores)
    # Nom exact en tête (Grand pour « grand », score 0,14), puis score
    # décroissant, comme l'API historique.
    query = letters(unquote(url.split("nom=")[1]))
    rest = [c["_score"] for c in body if letters(c["nom"]) != query]
    assert rest == sorted(rest, reverse=True)


def test_search_by_nom_partial(get_json):
    body = get_json("/communes?nom=Oissel")
    assert body
    assert "Oissel" in body[0]["nom"]


def test_search_by_nom_with_spaces_and_article(get_json):
    body = get_json("/communes?nom=La%20Ville-aux-Bois")
    assert body
    noms = [c["nom"] for c in body]
    assert any(nom.startswith("La Ville-aux-Bois") for nom in noms)


@pytest.mark.parametrize("url", ["/communes?nom=saint"])
def test_search_by_nom_many_results(get_json, url):
    # Sans limit, une recherche par nom renvoie au plus 50 résultats.
    body = get_json(url)
    assert len(body) == 50
    assert len(get_json(f"{url}&limit=200")) >= 100
    # Mots commençant par « saint » (Saintes, Fraisnes-en-Saintois...).
    assert all(
        any(word.startswith("saint") for word in c["nom"].lower().split("-"))
        or " saint" in c["nom"].lower()
        for c in body
    )


def test_search_by_nom_whole_words(get_json):
    """Comme l'API historique : les mots du nom commencent par la requête
    (« saints » ne trouve plus Saint-Sauveur, qui contient « saints »)."""
    body = get_json("/communes?nom=saints&fields=nom")
    assert [c["nom"] for c in body] == [
        "Les Trois-Saints",
        "La Chapelle-aux-Saints",
        "Saints-en-Puisaye",
        "Saints-Geosmes",
        "Beautheil-Saints",
        "Longpré-les-Corps-Saints",
    ]


@pytest.mark.parametrize(
    "url",
    [
        "/communes?nom=communes?nom=Sainte-Anastasie",
        "/communes?nom=communes?nom=nantes",
        "/communes?nom=Sinate-marie-du-mont",
        "/communes?nom=offendorf.fr",
        "/communes?nom=Futuna",
    ],
)
def test_search_by_nom_no_result(get_json, url):
    assert get_json(url) == []


def test_search_by_nom_and_departement(get_json):
    body = get_json("/communes?nom=gran&codeDepartement=88")
    assert body
    assert codes(body)[:2] == ["88215", "88212"]  # Grandrupt, Grand
    assert {c["codeDepartement"] for c in body} == {"88"}


def test_search_by_nom_departement_and_fields(get_json):
    body = get_json("/communes?nom=nant&codeDepartement=44&fields=nom,code,siren")
    assert body[0]["code"] == "44109"
    assert set(body[0]) == {"nom", "code", "siren", "_score"}


def test_search_by_nom_and_zone(get_json):
    body = get_json("/communes?nom=Saint-Barth%C3%A9lemy&zone=drom,com")
    assert codes(body) == ["97701"]


def test_search_with_boost_population_and_type(get_json):
    body = get_json(
        "/communes?nom=marseille&boost=population&type=arrondissement-municipal"
    )
    assert len(body) == 16
    assert all(c["code"].startswith("132") for c in body)


def test_search_ignores_misspelled_fields_param(get_json):
    # "ields" is not "fields": default fields are returned.
    body = get_json(f"/communes?nom=mandelieu&ields={FIELDS_WITH_REGION}")
    assert body[0]["code"] == "06079"
    assert "region" not in body[0]
    assert "codesPostaux" in body[0]


@pytest.mark.parametrize(
    ("url", "expected_first"),
    [
        (f"/communes?nom=marseille&fields={FIELDS_WITH_REGION}", "13055"),
        (f"/communes?nom=pau&fields={FIELDS_WITH_REGION}", "64445"),
        (f"/communes?nom=Bourg-en-Bresse&fields={FIELDS_WITH_REGION}", "01053"),
    ],
)
def test_search_with_region_field(get_json, url, expected_first):
    body = get_json(url)
    first = body[0]
    assert first["code"] == expected_first
    assert set(first["region"]) == {"code", "nom"}
    assert "CodeRegion" not in first


# --- GeoJSON output ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected_first", "geometry_types"),
    [
        (
            "/communes?nom=paris&fields=code,nom&geometry=bbox&format=geojson",
            "75056",
            {"Polygon"},
        ),
        (
            "/communes?nom=paris&fields=code,nom&geometry=contour&format=geojson",
            "75056",
            {"Polygon", "MultiPolygon"},
        ),
        (
            "/communes?nom=Paris&format=geojson&geometry=mairie&boost=population",
            "75056",
            {"Point"},
        ),
        (
            f"/communes?nom=marseille&fields={FIELDS_WITH_REGION}&format=geojson&geometry=contour",
            "13055",
            {"Polygon", "MultiPolygon"},
        ),
        (
            f"/communes?nom=barraux&fields={FIELDS_WITH_REGION}&format=geojson&geometry=contour",
            "38027",
            {"Polygon", "MultiPolygon"},
        ),
        (
            f"/communes?nom=barraux&fields={FIELDS_WITH_REGION}&format=geojson&geometry=bbox",
            "38027",
            {"Polygon"},
        ),
        (
            f"/communes?nom=sainte%20marie%20du%20mont&fields={FIELDS_WITH_REGION}"
            "&format=geojson&geometry=contour",
            None,
            {"Polygon", "MultiPolygon"},
        ),
        (
            f"/communes?nom=SAVINES-LE-LAC&codeDepartement=05&fields={FIELDS_WITH_REGION}"
            "&format=geojson&geometry=contour",
            "05164",
            {"Polygon", "MultiPolygon"},
        ),
        (
            f"/communes?nom=herbignac&fields={FIELDS_WITH_REGION}&format=geojson&geometry=bbox",
            "44072",
            {"Polygon"},
        ),
        (
            "/communes?nom=herbignac&fields=nom,code,codeDepartement,siren,codeEpci,"
            "CodeRegion,population&format=geojson&geometry=bbox",
            "44072",
            {"Polygon"},
        ),
    ],
)
def test_search_geojson(get_json, url, expected_first, geometry_types):
    body = get_json(url)
    assert_feature_collection(body, geometry_types)
    if expected_first is not None:
        assert codes(body)[0] == expected_first


def test_search_geojson_bbox_is_rectangle(get_json):
    body = get_json("/communes?nom=paris&fields=code,nom&geometry=bbox&format=geojson")
    ring = body["features"][0]["geometry"]["coordinates"][0]
    assert ring[0] == ring[-1]
    assert len({tuple(point) for point in ring}) == 4


# --- Reverse geocoding (lat / lon) ----------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected_code", "expected_fields"),
    [
        (
            "/communes?lat=41.92071246372859&lon=8.738948106765749"
            "&fields=code,nom,codesPostaux,surface,population,centre",
            "2A004",
            {"code", "nom", "codesPostaux", "surface", "population", "centre"},
        ),
        (
            "/communes?lat=47.2286755&lon=-1.5536267"
            "&fields=code,nom,codesPostaux,surface,population,centre,contour",
            "44109",
            {
                "code",
                "nom",
                "codesPostaux",
                "surface",
                "population",
                "centre",
                "contour",
            },
        ),
        (
            "/communes?lat=47.2286807&lon=-1.5536439"
            "&fields=code,nom,codesPostaux,surface,population,centre,contour",
            "44109",
            {
                "code",
                "nom",
                "codesPostaux",
                "surface",
                "population",
                "centre",
                "contour",
            },
        ),
        (
            "/communes?lat=47.2286807&lon=-1.5536439"
            "&fields=code,nom,codesPostaux,surface,population,centre,contour&geometry=mairie",
            "44109",
            {
                "code",
                "nom",
                "codesPostaux",
                "surface",
                "population",
                "centre",
                "contour",
            },
        ),
        (
            "/communes?lat=47.2286807&lon=-1.5536439"
            "&fields=code,nom,codesPostaux,surface,population,centre&geometry=mairie",
            "44109",
            {"code", "nom", "codesPostaux", "surface", "population", "centre"},
        ),
        (
            "/communes?lat=47.2286807&lon=-1.5536439"
            "&fields=code,nom,codesPostaux,surface,population,centre,codeDepartement"
            "&geometry=mairie",
            "44109",
            {
                "code",
                "nom",
                "codesPostaux",
                "surface",
                "population",
                "centre",
                "codeDepartement",
            },
        ),
        (
            "/communes?lat=47.2286807&lon=-1.5536439&fields=code,nom,codeDepartement",
            "44109",
            {"code", "nom", "codeDepartement"},
        ),
        (
            "/communes?lat=47.3847895&lon=-1.0299396&fields=code,nom",
            "44213",
            {"code", "nom"},
        ),
    ],
)
def test_reverse_geocoding(get_json, url, expected_code, expected_fields):
    body = get_json(url)
    assert isinstance(body, list)
    assert len(body) == 1
    commune = body[0]
    assert commune["code"] == expected_code
    assert set(commune) == expected_fields
    if "centre" in commune:
        assert commune["centre"]["type"] == "Point"
    if "contour" in commune:
        assert commune["contour"]["type"] in {"Polygon", "MultiPolygon"}
