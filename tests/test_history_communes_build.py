"""/historique_communes built alone, without the API (no HTTP).

Builds communes_simple_history and its name index (history_nom_*) with the
step 7 code in an empty SQLite database, from a small CSV in the INSEE
format, then runs the endpoint's SQL on it: the endpoint needs no other table
than its own and char_fold.

Also checks the shared char_fold: created when missing, kept when identical,
and the build stops when it differs from build_data/sql/char_fold.sql.
"""

import importlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.communes_history import list_communes_history

ROOT = Path(__file__).resolve().parents[1]

CSV = """\
"TYPECOM","COM","TNCC","NCC","NCCENR","LIBELLE","DATE_DEBUT","DATE_FIN"
"COM","01003","1","AMAREINS","Amareins","Amareins","1943-01-01","1974-01-01"
"COM","72181","2","MANS","Mans","Le Mans","1943-01-01",""
"COM","16206","0","MANSLE LES FONTAINES","Mansle-les-Fontaines","Mansle-les-Fontaines","2023-01-01",""
"ARM","13201","0","MARSEILLE 1ER ARRONDISSEMENT","Marseille 1er Arrondissement","Marseille 1er Arrondissement","1946-10-18",""
"""


@pytest.fixture(scope="module")
def step7():
    sys.path.insert(0, str(ROOT / "build_data"))
    try:
        return importlib.import_module("7_load_into_spatialite")
    finally:
        sys.path.remove(str(ROOT / "build_data"))


@pytest.fixture
def engine(step7, tmp_path, monkeypatch):
    csv = tmp_path / "v_commune_depuis_1943.csv"
    csv.write_text(CSV, encoding="utf-8")
    monkeypatch.setattr(step7, "COMMUNES_HISTORY_CSV", str(csv))
    engine = create_engine(f"sqlite:///{tmp_path / 'history.db'}")
    step7.load_communes_history(engine)
    yield engine
    engine.dispose()


def tables(engine) -> set[str]:
    con = sqlite3.connect(engine.url.database)
    try:
        return {
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    finally:
        con.close()


def coms(engine, **params) -> list[str]:
    with Session(engine) as db:
        return [row["com"] for row in json.loads(list_communes_history(db, **params))]


def test_only_its_own_tables(engine):
    assert tables(engine) - {"sqlite_stat1"} == {
        "char_fold",
        "communes_simple_history",
        "history_nom_postings",
        "history_nom_idf",
        "history_nom_norm",
    }


def test_endpoint_sql_on_the_history_alone(engine):
    assert coms(engine) == ["01003", "13201", "16206", "72181"]
    assert coms(engine, code_departement="13") == ["13201"]
    assert coms(engine, code="MANS") == []
    assert coms(engine, code="181") == ["72181"]
    assert coms(engine, nom="Le Mans")[0] == "72181"
    assert coms(engine, nom="amareins", date_fin="1960-01-01") == ["01003"]
    assert coms(engine, nom="amareins", date_debut="1974-01-01") == []
    assert coms(engine, date_debut="1974-01-01", date_fin="2022-12-31") == [
        "13201",
        "72181",
    ]


def test_char_fold_kept_when_identical(step7, engine):
    con = sqlite3.connect(engine.url.database)
    try:
        rootpage_before = con.execute(
            "SELECT rootpage FROM sqlite_master WHERE name = 'char_fold'"
        ).fetchone()
        step7.ensure_char_fold(con)
        rootpage_after = con.execute(
            "SELECT rootpage FROM sqlite_master WHERE name = 'char_fold'"
        ).fetchone()
    finally:
        con.close()
    # Same table (not dropped and created again).
    assert rootpage_before == rootpage_after


def test_build_stops_when_char_fold_differs(step7, engine):
    con = sqlite3.connect(engine.url.database)
    try:
        con.execute("UPDATE char_fold SET f = 'x' WHERE c = 'é'")
        con.commit()
        with pytest.raises(SystemExit):
            step7.ensure_char_fold(con)
        # Left unchanged for the indexes built with it.
        assert con.execute("SELECT f FROM char_fold WHERE c = 'é'").fetchone() == ("x",)
    finally:
        con.close()
    with pytest.raises(SystemExit):
        step7.load_communes_history(engine)


def test_build_stops_on_a_duplicate_com_and_date_debut(
    step7, engine, tmp_path, monkeypatch
):
    duplicate = CSV + (
        '"COM","72181","2","MANS","Mans","Le Mans bis","1943-01-01",""\n'
    )
    csv = tmp_path / "duplicate.csv"
    csv.write_text(duplicate, encoding="utf-8")
    monkeypatch.setattr(step7, "COMMUNES_HISTORY_CSV", str(csv))
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        step7.load_communes_history(engine)
    # The table built before is kept.
    assert coms(engine) == ["01003", "13201", "16206", "72181"]
