"""_score and order of nom= searches: the legacy API's scoring (lunr 1.0).

Reference values come from the legacy API (api-geo) on the same names. The
current API differs on purpose in one point: the exact name comes first
whatever the case or accents of the query (the legacy API only puts it first
for a lowercase query without accents: « paris », not « Paris »).
See SCORING_LEGACY.md.
"""

import pytest
from helpers import codes

PARIS = [
    ("75056", 0.43268583708592734),  # Paris : nom exact en tête
    ("81202", 0.5093509270314782),  # Parisot
    ("82137", 0.5093509270314782),  # Parisot
    ("95241", 0.3852058622029353),  # Fontenay-en-Parisis
    ("38485", 0.3833446443147456),  # Seyssinet-Pariset
    ("95176", 0.36388259224315855),  # Cormeilles-en-Parisis
    ("71343", 0.296975590955391),  # Paris-l'Hôpital
    ("62826", 0.20868095939600015),  # Le Touquet-Paris-Plage
]


def scored(body):
    return [(item["code"], item["_score"]) for item in body]


def assert_scores(body, expected):
    assert codes(body) == [code for code, _ in expected]
    for (_, score), (_, reference) in zip(scored(body), expected):
        assert score == pytest.approx(reference, rel=1e-12)


@pytest.mark.parametrize("nom", ["paris", "Paris", "PARIS", "pàris"])
def test_exact_name_first_whatever_the_case(get_json, nom):
    assert_scores(get_json(f"/communes?nom={nom}&fields=nom"), PARIS)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "/communes?nom=nantes",
            [("44109", 1.0), ("38273", 0.6577657405630872)],
        ),
        (
            "/communes?nom=le%20mans",
            [
                ("72181", 0.07748170548908209),
                ("16206", 0.06700314052966715),
                ("72127", 0.06117288036070558),
                ("72328", 0.06010667671325192),
                ("72381", 0.06010667671325192),
            ],
        ),
        (
            "/communes?nom=L'Isle&limit=3",
            [
                ("87075", 0.4646978993114964),
                ("55253", 0.4618548170359744),
                ("51299", 0.38002907457951995),
            ],
        ),
        (
            "/communes?nom=%C5%92uilly",  # Œuilly : œ → oe
            [("02565", 1.0), ("51410", 1.0)],
        ),
        (
            "/communes?nom=saint&boost=population&limit=3",
            [
                ("17415", 0.46471896578689903),
                ("91577", 0.3655034162225496),
                ("60578", 0.3377274862869659),
            ],
        ),
        (
            "/departements?nom=loire&limit=3",
            [
                ("42", 0.6014028522483931),
                ("45", 0.7989459364109048),
                ("43", 0.4412194050842151),
            ],
        ),
        (
            "/regions?nom=france",
            [("11", 0.625977895831299), ("32", 0.5794127579843137)],
        ),
    ],
)
def test_legacy_scores(get_json, url, expected):
    assert_scores(get_json(url), expected)


def test_frequent_word_is_ranked_over_every_match(get_json):
    """Every name with a word starting with « saint » is scored (4,437):
    Saintes, the best one, comes first (formerly only 500 names were
    scored, in table order)."""
    body = get_json("/communes?nom=saint&limit=3")
    assert codes(body) == ["17415", "91577", "28331"]


def test_boost_is_not_capped(get_json):
    body = get_json("/communes?nom=marseille&boost=population&limit=2")
    assert body[0]["code"] == "13055"
    assert body[0]["_score"] > 1


def test_epcis_boost_population(get_json):
    body = get_json("/epcis?nom=metropole&boost=population&limit=3")
    assert codes(body) == ["200054781", "200046977", "200054807"]
    assert body[0]["_score"] > body[1]["_score"] > body[2]["_score"] > 1


@pytest.mark.parametrize("path", ["/communes", "/epcis"])
def test_unknown_boost_is_400(api_get, path):
    assert api_get(f"{path}?nom=saint&boost=surface").status_code == 400
