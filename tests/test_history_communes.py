"""/historique_communes: communes history since 1943 (INSEE file).

Period: date_debut / date_fin select the rows that existed at least one day
of [date_debut, date_fin]. A row's date_fin is the day of the change (the row
no longer exists that day); null means the commune still exists.

Checked rows of the INSEE file:
- 01003 Amareins: 1943-01-01 to 1974-01-01 (last day 1973-12-31);
- 16206 Mansle-les-Fontaines: from 2023-01-01, still exists;
- 72181 Le Mans: ncc MANS, libelle "Le Mans".
"""

import pytest

URL = "/historique_communes"
COLUMNS = {
    "typecom",
    "com",
    "code_departement",
    "tncc",
    "ncc",
    "nccenr",
    "libelle",
    "date_debut",
    "date_fin",
}


def coms(rows) -> list[str]:
    return [row["com"] for row in rows]


def test_all_rows_with_every_column(get_json):
    rows = get_json(URL)
    assert len(rows) > 40000
    assert all(set(row) == COLUMNS for row in rows)
    assert {row["typecom"] for row in rows} == {"COM", "ARM"}
    keys = [(row["com"], row["date_debut"]) for row in rows]
    assert keys == sorted(keys)
    current = [row for row in rows if row["date_fin"] is None]
    assert len(current) > 30000


def test_limit_and_offset(get_json):
    first = get_json(f"{URL}?limit=5")
    assert len(first) == 5
    assert get_json(f"{URL}?limit=3&offset=2") == first[2:5]


@pytest.mark.parametrize(
    ("query", "found"),
    [
        # Existed after D: date_fin null or after D.
        ("date_debut=1973-12-31", True),
        ("date_debut=1974-01-01", False),
        # Existed before D: date_debut on or before D.
        ("date_fin=1943-01-01", True),
        ("date_fin=1942-12-31", False),
        # Between: at least one day in common.
        ("date_debut=1960-01-01&date_fin=1960-01-01", True),
        ("date_debut=1973-12-31&date_fin=2000-01-01", True),
        ("date_debut=1974-01-01&date_fin=2000-01-01", False),
        ("date_debut=1900-01-01&date_fin=1942-12-31", False),
    ],
)
def test_period_edges_of_a_merged_commune(get_json, query, found):
    rows = get_json(f"{URL}?nom=Amareins&{query}")
    assert ("01003" in coms(rows)) is found, rows


@pytest.mark.parametrize(
    ("query", "found"),
    [
        ("date_fin=2022-12-31", False),
        ("date_fin=2023-01-01", True),
        ("date_debut=2023-01-01", True),
        ("date_debut=2999-01-01", True),
        ("date_debut=1980-01-01&date_fin=2022-12-31", False),
        ("date_debut=1980-01-01&date_fin=2030-01-01", True),
    ],
)
def test_period_of_a_commune_that_still_exists(get_json, query, found):
    rows = get_json(f"{URL}?nom=Mansle-les-Fontaines&{query}")
    assert ("16206" in coms(rows)) is found, rows


@pytest.mark.parametrize(
    "query",
    [
        "date_debut=1979-06-12&date_fin=1987-01-24",
        "date_fin=2006-08-28",
        "date_debut=1998-01-17",
    ],
)
def test_every_row_existed_during_the_period(get_json, query):
    params = dict(part.split("=") for part in query.split("&"))
    start, end = params.get("date_debut"), params.get("date_fin")
    rows = get_json(f"{URL}?{query}")
    assert rows
    for row in rows:
        if end is not None:
            assert row["date_debut"] <= end
        if start is not None:
            assert row["date_fin"] is None or row["date_fin"] > start
    # The rows left out are exactly the others.
    every = get_json(URL)
    assert len(rows) == sum(
        1
        for row in every
        if (end is None or row["date_debut"] <= end)
        and (start is None or row["date_fin"] is None or row["date_fin"] > start)
    )


def test_nom_searches_libelle_with_its_article(get_json):
    rows = get_json(f"{URL}?nom=Le Mans")
    assert rows[0]["com"] == "72181"
    assert rows[0]["libelle"] == "Le Mans"
    assert set(rows[0]) == COLUMNS | {"_score"}
    scores = [row["_score"] for row in rows[1:]]
    assert scores == sorted(scores, reverse=True)


def test_nom_default_limit_and_short_queries(get_json):
    assert len(get_json(f"{URL}?nom=saint")) == 50
    assert len(get_json(f"{URL}?nom=saint&limit=60")) == 60
    # 1 or 2 letters: exact name only.
    assert {row["libelle"] for row in get_json(f"{URL}?nom=y")} == {"Y"}


def test_nom_and_dates_combine(get_json):
    assert "01003" in coms(get_json(f"{URL}?nom=Amareins&date_fin=1960-01-01"))
    later = get_json(f"{URL}?nom=Amareins&date_debut=1980-01-01")
    # Amareins merged in 1974: only the commune it merged into remains.
    assert "01003" not in coms(later)
    assert {row["libelle"] for row in later} == {"Amareins-Francheleins-Cesseins"}


def test_code_departement_column(get_json):
    for row in get_json(URL):
        size = 3 if row["com"][:2] in ("97", "98") else 2
        assert row["code_departement"] == row["com"][:size], row


@pytest.mark.parametrize(
    ("dep", "prefix"), [("01", "01"), ("2A", "2A"), ("971", "971"), ("75", "75")]
)
def test_code_departement_filter_is_exact(get_json, dep, prefix):
    rows = get_json(f"{URL}?codeDepartement={dep}")
    assert rows
    assert all(row["code_departement"] == dep for row in rows)
    assert all(row["com"].startswith(prefix) for row in rows)


def test_code_departement_never_partial(get_json):
    assert get_json(f"{URL}?codeDepartement=9") == []
    assert get_json(f"{URL}?codeDepartement=97") == []
    assert get_json(f"{URL}?codeDepartement=2a") == []


def test_code_contains_ignoring_case(get_json):
    upper = get_json(f"{URL}?code=2A00")
    assert upper
    assert all("2A00" in row["com"] for row in upper)
    assert get_json(f"{URL}?code=2a00") == upper
    # Anywhere in the code, not only at the start.
    assert all("181" in row["com"] for row in get_json(f"{URL}?code=181"))
    assert "72181" in coms(get_json(f"{URL}?code=181"))


@pytest.mark.parametrize("value", ["%", "_", "7%", "72_81"])
def test_code_wildcards_are_literal(get_json, value):
    assert get_json(f"{URL}?code={value.replace('%', '%25')}") == []


def test_code_departement_code_nom_and_dates_combine(get_json):
    rows = get_json(
        f"{URL}?codeDepartement=01&code=003&nom=Amareins&date_fin=1960-01-01"
    )
    assert coms(rows) == ["01003"]
    assert get_json(f"{URL}?codeDepartement=02&code=01003") == []


@pytest.mark.parametrize(
    ("query", "status"),
    [
        ("date_debut=2020-02-30", 422),
        ("date_debut=20200101", 422),
        ("date_fin=2020-1-1", 422),
        ("date_fin=2020-01-01T00:00", 422),
        ("date_debut=2000-01-01&date_fin=1999-12-31", 400),
        ("nom=--", 400),
        ("limit=0", 422),
        ("code=" + "1" * 51, 422),
        ("codeDepartement=" + "1" * 51, 422),
        # Unknown parameter names: 400 instead of being ignored.
        ("codeDebut=1979-06-07&codeFin=1986-01-01", 400),
        ("date_debut=1979-06-07&Date_fin=1986-01-01", 400),
        ("dateDebut=1979-06-07", 400),
    ],
)
def test_invalid_parameters(api_get, query, status):
    response = api_get(f"{URL}?{query}")
    assert response.status_code == status, response.text


def test_unknown_parameter_is_named_in_the_error(api_get):
    response = api_get(f"{URL}?codeDebut=1979-06-07&codeFin=1986-01-01")
    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert "codeDebut" in detail and "codeFin" in detail
    assert "date_debut" in detail
