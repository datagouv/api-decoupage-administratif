"""SQL fragments built with bound parameters (SECURITY.md, point 6).

Unit tests of app/sql_params.py, on an in-memory SQLite database: the values
are never pasted into the SQL text, and %, _ are never wildcards.
"""

import sqlite3

import pytest

from app.sql_params import code_postal_sql, json_code_list_sql, like_contains, sql_in

HOSTILE = ["'", '"', "%", "_", "') OR 1=1 --", "x'; DROP TABLE t; --"]


@pytest.fixture
def db():
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE t (code TEXT, codes_postaux TEXT, deps TEXT)")
    con.executemany(
        "INSERT INTO t VALUES (?, ?, ?)",
        [
            ("75056", "75001,75002", '["75"]'),
            ("13055", "13001,13002", '["13","84"]'),
            ("44109", "44000,44100", '["44"]'),
        ],
    )
    return con


def codes(db, where: str, params: dict) -> list[str]:
    return [r[0] for r in db.execute(f"SELECT code FROM t WHERE 1=1{where}", params)]


def test_sql_in_binds_each_value(db):
    params: dict = {}
    where = sql_in("code", ["75056", "44109"], params, "c")
    assert where == " AND code IN (:c_0, :c_1)"
    assert params == {"c_0": "75056", "c_1": "44109"}
    assert sorted(codes(db, where, params)) == ["44109", "75056"]


def test_sql_in_empty_list_matches_nothing(db):
    params: dict = {}
    assert codes(db, sql_in("code", [], params, "c"), params) == []


@pytest.mark.parametrize("value", HOSTILE)
def test_sql_in_never_pastes_values(db, value):
    params: dict = {}
    where = sql_in("code", [value], params, "c")
    assert where == sql_in("code", ["x"], {}, "c")  # SQL text never varies
    assert codes(db, where, params) == []


@pytest.mark.parametrize(
    ("code_postal", "expected"),
    [("75001", ["75056"]), (" 13002 ", ["13055"]), ("7500", []), ("75001,75002", [])],
)
def test_code_postal_exact_match(db, code_postal, expected):
    params: dict = {}
    assert codes(db, code_postal_sql(params, code_postal), params) == expected


@pytest.mark.parametrize("value", HOSTILE + ["7500_", "%,75001,%"])
def test_code_postal_no_wildcard(db, value):
    params: dict = {}
    where = code_postal_sql(params, value)
    assert where in (code_postal_sql({}, "x"), " AND 0")  # SQL text never varies
    assert codes(db, where, params) == []


@pytest.mark.parametrize(
    ("code", "expected"), [("84", ["13055"]), ("44", ["44109"]), ("4", [])]
)
def test_json_code_list_exact_match(db, code, expected):
    params: dict = {}
    where = json_code_list_sql(params, "deps", "dep", code)
    assert codes(db, where, params) == expected


@pytest.mark.parametrize("value", HOSTILE + ["4_", '13","84'])
def test_json_code_list_no_wildcard(db, value):
    params: dict = {}
    where = json_code_list_sql(params, "deps", "dep", value)
    assert where in (json_code_list_sql({}, "deps", "dep", "x"), " AND 0")
    assert codes(db, where, params) == []


def test_like_contains_pattern():
    assert like_contains("saint") == "%saint%"


@pytest.mark.parametrize("value", ["a%", "a_b", "a\\b"])
def test_like_contains_refuses_wildcards(value):
    with pytest.raises(ValueError):
        like_contains(value)
