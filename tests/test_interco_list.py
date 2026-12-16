"""build_data step 1: intercos.csv from the DGCL EPCI list and the BANATIC export.

Small xlsx and DataFrames stand for the DGCL file and the BANATIC export: no
network needed.
"""

import importlib
import sys
from pathlib import Path

import pandas as pd
import pytest

BUILD_DATA = Path(__file__).resolve().parent.parent / "build_data"

DGCL_COLUMNS = [
    "dep_epci",
    "siren_epci",
    "nom_complet",
    "nj_epci2026",
    "fisc_epci2026",
    "nb_com_2026",
    "ptot_epci_2026",
    "pmun_epci_2026",
]
DGCL_ROWS = [
    ["01", "200029999", "CC Rives de l'Ain", "CC", "FPU", "14", "15282", "15017"],
    ["01", "200042935", "CA Haut-Bugey", "CA", "FA", "42", "65736", "63904"],
    ["12", "994579670", "CC du Lévézou", "CC", "FPU", "19", "9000", "8800"],
]


@pytest.fixture
def step1(monkeypatch):
    monkeypatch.syspath_prepend(str(BUILD_DATA))
    sys.modules.pop("1_download_decoupage_administratif_data", None)
    return importlib.import_module("1_download_decoupage_administratif_data")


@pytest.fixture
def epcisanscom(tmp_path):
    path = tmp_path / "epcisanscom.xlsx"
    pd.DataFrame(DGCL_ROWS, columns=DGCL_COLUMNS).to_excel(
        path, index=False, sheet_name="Epcisanscom2026"
    )
    return path


def member_row(step1, **values):
    row = dict.fromkeys(step1.GROUPEMENT_COLUMNS, "")
    row.update(values)
    row["siren_membre"] = "210100012"  # an export column intercos.csv drops
    return row


@pytest.fixture
def members(step1):
    """BANATIC export: groupement columns repeated on each member row."""
    epci = member_row(
        step1,
        departement="01 - Ain",
        arrondissement_siege="012 - Nantua",
        commune_siege="210101994 - Jujurieux",
        nn_siren="200029999",
        nom_du_groupement="Rives de l'Ain (BANATIC name)",
        nature_juridique="CC",
        mode_de_financement="FPU",
        date_de_creation="25/11/2011",
        population_totale="1",
        nom_president="DUPUIS",
        nombre_de_membres="1",
        nombre_de_competences_exercees="21",
    )
    haut_bugey = member_row(
        step1,
        departement="01 - Ain",
        nn_siren="200042935",
        nature_juridique="CA",
        mode_de_financement="FISCADD",
        date_de_creation="01/01/2014",
    )
    sivu = member_row(
        step1,
        departement="01 - Ain",
        arrondissement_siege="011 - Belley",
        commune_siege="210100046 - Ambérieu-en-Bugey",
        nn_siren="200005742",
        nom_du_groupement="SIVOS d'Arbigny ",
        nature_juridique="SIVU",
        mode_de_financement="CBUDG",
    )
    # An EPCI of the export missing from the DGCL list is dropped
    old_epci = member_row(
        step1, departement="12 - Aveyron", nn_siren="241200658", nature_juridique="CC"
    )
    return pd.DataFrame([epci, epci, haut_bugey, sivu, sivu, old_epci])


def test_reads_epci_with_intercos_columns(step1, epcisanscom):
    df = step1.read_epci_list(epcisanscom, "2026")
    assert df.iloc[0].to_dict() == {
        "nn_siren": "200029999",
        "nom_du_groupement": "CC Rives de l'Ain",
        "nature_juridique": "CC",
        "mode_de_financement": "FPU",
        "population_totale": "15017",  # pmun, not ptot (15282)
        "nombre_de_membres": "14",
        "dep_code": "01",
    }


def test_wrong_year_names_the_sheets(step1, epcisanscom):
    with pytest.raises(RuntimeError, match="Epcisanscom2027.*Epcisanscom2026"):
        step1.read_epci_list(epcisanscom, "2027")


def test_builds_dgcl_epci_and_other_groupements(step1, epcisanscom, members):
    epci = step1.read_epci_list(epcisanscom, "2026")
    built = step1.build_interco_list(epci, members, {"12": "Aveyron"})
    assert list(built.columns) == step1.GROUPEMENT_COLUMNS
    df = built.set_index("nn_siren")

    # DGCL EPCI, the export's other groupements once; not the export's old EPCI
    assert sorted(df.index) == ["200005742", "200029999", "200042935", "994579670"]

    rives = df.loc["200029999"]
    assert rives["nom_du_groupement"] == "CC Rives de l'Ain"  # DGCL name
    assert rives["population_totale"] == "15017"  # DGCL pmun
    assert rives["nombre_de_membres"] == "14"  # DGCL
    assert rives["date_de_creation"] == "25/11/2011"  # export
    assert rives["nom_president"] == "DUPUIS"  # export
    assert rives["nombre_de_competences_exercees"] == "21"  # export
    # Names without the export's code prefix, as in liste-des-groupements
    assert rives["departement"] == "Ain"
    assert rives["arrondissement_siege"] == "Nantua"
    assert rives["commune_siege"] == "Jujurieux"

    # DGCL's tax regime as is (FA, like the legacy API), not the export's FISCADD
    assert df.loc["200042935", "mode_de_financement"] == "FA"

    sivu = df.loc["200005742"]
    assert sivu["nom_du_groupement"] == "SIVOS d'Arbigny"
    assert sivu["commune_siege"] == "Ambérieu-en-Bugey"
    assert sivu["mode_de_financement"] == "CBUDG"


def test_epci_missing_from_export_gets_cog_departement(step1, epcisanscom, members):
    epci = step1.read_epci_list(epcisanscom, "2026")
    df = step1.build_interco_list(epci, members, {"12": "Aveyron"}).set_index(
        "nn_siren"
    )
    levezou = df.loc["994579670"]
    assert levezou["departement"] == "Aveyron"
    assert levezou["nom_du_groupement"] == "CC du Lévézou"
    assert pd.isna(levezou["date_de_creation"])
