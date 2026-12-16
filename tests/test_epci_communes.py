"""build_data step 1: communes of each EPCI from the DGCL epcicom<year>.xlsx.

A small xlsx stands for the DGCL file: no network needed.
"""

import importlib
import sys
from pathlib import Path

import pandas as pd
import pytest

BUILD_DATA = Path(__file__).resolve().parent.parent / "build_data"

COLUMNS = [
    "dept",
    "siren",
    "raison_sociale",
    "nature_juridique",
    "mode_financ",
    "nb_membres",
    "total_pop_tot",
    "total_pop_mun",
    "dep_com",
    "insee",
    "siren_membre",
    "nom_membre",
    "ptot_2026",
    "pmun_2026",
]


@pytest.fixture
def step1(monkeypatch):
    monkeypatch.syspath_prepend(str(BUILD_DATA))
    sys.modules.pop("1_download_decoupage_administratif_data", None)
    return importlib.import_module("1_download_decoupage_administratif_data")


def epcicom(path, rows, sheet="Epcicom2026", columns=COLUMNS):
    pd.DataFrame(rows, columns=columns).to_excel(path, index=False, sheet_name=sheet)
    return path


ROWS = [
    ["01", "200029999", "CC Rives de l'Ain", "CC", "FPU", "2", "1", "1",
     "01", "01056", "210100566", "Boyeux-Saint-Jérôme", "375", "367"],
    ["01", "200029999", "CC Rives de l'Ain", "CC", "FPU", "2", "1", "1",
     "01", "01068", "210100681", "Cerdon", "762", "747"],
    ["01", "200040350", "CC Bugey Sud", "CC", "FPU", "1", "1", "1",
     "01", "01004", "210100046", "Ambérieu-en-Bugey", "1", "1"],
]  # fmt: skip


def test_maps_commune_siren_to_epci(step1, tmp_path):
    df = step1.read_epci_communes(epcicom(tmp_path / "e.xlsx", ROWS), "2026")
    assert list(df.columns) == ["Siren", "siren_interco", "nom_interco"]
    assert df.set_index("Siren").to_dict("index") == {
        "210100566": {"siren_interco": "200029999", "nom_interco": "CC Rives de l'Ain"},
        "210100681": {"siren_interco": "200029999", "nom_interco": "CC Rives de l'Ain"},
        "210100046": {"siren_interco": "200040350", "nom_interco": "CC Bugey Sud"},
    }


def test_wrong_year_names_the_sheets(step1, tmp_path):
    path = epcicom(tmp_path / "e.xlsx", ROWS)
    with pytest.raises(RuntimeError, match="Epcicom2027.*Epcicom2026"):
        step1.read_epci_communes(path, "2027")


def test_missing_columns(step1, tmp_path):
    path = epcicom(
        tmp_path / "e.xlsx",
        [["200029999", "210100566"]],
        columns=["siren", "siren_membre"],
    )
    with pytest.raises(RuntimeError, match="missing columns.*raison_sociale"):
        step1.read_epci_communes(path, "2026")
