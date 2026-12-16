"""build_data step 1: communes of each groupement from the BANATIC export members.

Small DataFrames stand for the BANATIC export (interco_members.csv) and
intercos.csv: no network and no built data needed.
"""

import importlib
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

BUILD_DATA = Path(__file__).resolve().parent.parent / "build_data"

MEMBER_COLUMNS = [
    "nn_siren",
    "nom_du_groupement",
    "siren_membre",
    "nom_membre",
    "categorie_des_membres_du_groupement",
    "adhesion_siren",
]

# CC A: 2 communes and 2 adhésions (to SM B and SM C): the export repeats the
# adhésions on its member rows and adds a row without member for the third.
# SM B: CC A and a département. SM C: a métropole listed as personne morale and
# a chambre. SMO D: départements only. Métropole M: 1 commune.
MEMBER_ROWS = [
    ["200000001", "CC A", "210000011", "Commune 1", "commune", "200000002"],
    ["200000001", "CC A", "210000012", "Commune 2", "commune", "200000003"],
    ["200000001", "CC A", " ", " ", " ", "200000005"],
    ["200000002", "SM B", "200000001", "CC A", "groupement", " "],
    ["200000002", "SM B", "220000001", "Département X", "personne morale", " "],
    ["200000003", "SM C", "200000006", "Métropole M", "personne morale", " "],
    ["200000003", "SM C", "200000006", "Métropole M", "groupement", " "],
    ["200000003", "SM C", "180000001", "Chambre Y", "personne morale", " "],
    ["200000004", "SMO D", "220000001", "Département X", "personne morale", " "],
    ["200000006", "Métropole M", "210000013", "Commune 3", "commune", " "],
]

INTERCOS = [
    ["200000001", "CC A", "CC"],
    ["200000002", "SM B", "SMF"],
    ["200000003", "SM C", "SMO"],
    ["200000004", "SMO D", "SMO"],
    ["200000006", "Métropole M", "METRO"],
]


@pytest.fixture
def step1(monkeypatch):
    monkeypatch.syspath_prepend(str(BUILD_DATA))
    sys.modules.pop("1_download_decoupage_administratif_data", None)
    return importlib.import_module("1_download_decoupage_administratif_data")


def members_df():
    return pd.DataFrame(MEMBER_ROWS, columns=MEMBER_COLUMNS)


def intercos_df():
    return pd.DataFrame(
        INTERCOS, columns=["nn_siren", "nom_du_groupement", "nature_juridique"]
    )


def test_prepare_members_drops_adhesion_rows_and_duplicates(step1):
    members = step1.prepare_members(members_df())

    assert (members["siren_membre"] != "").all()
    sm_c = members[members["nn_siren"] == "200000003"]
    assert sm_c["siren_membre"].tolist() == ["200000006", "180000001"]
    # The groupement row is kept when a member is listed twice.
    assert sm_c["categorie_des_membres_du_groupement"].tolist() == [
        "groupement",
        "personne morale",
    ]


def test_prepare_members_stops_on_unknown_category(step1):
    df = members_df()
    df.loc[0, "categorie_des_membres_du_groupement"] = "établissement public"

    with pytest.raises(RuntimeError, match="établissement public"):
        step1.prepare_members(df)


def test_personne_morale_is_not_a_commune(step1):
    index = step1.members_by_groupement(step1.prepare_members(members_df()))
    sirens = set(intercos_df()["nn_siren"])

    assert step1.resolve_communes_for_interco("200000002", index, sirens) == {
        "210000011",
        "210000012",
    }
    assert step1.resolve_communes_for_interco("200000004", index, sirens) == set()


def test_personne_morale_in_intercos_is_resolved(step1):
    df = members_df()
    # Only the personne morale row of Métropole M in SM C.
    df = df.drop(index=6)
    index = step1.members_by_groupement(step1.prepare_members(df))
    sirens = set(intercos_df()["nn_siren"])

    assert step1.resolve_communes_for_interco("200000003", index, sirens) == {
        "210000013"
    }


def test_enrich_interco_with_communes(step1, tmp_path, monkeypatch):
    monkeypatch.setattr(step1, "DATA_DIR", str(tmp_path))
    pd.DataFrame(
        {
            "Siren": ["210000011", "210000012", "210000013"],
            "COM": ["01001", "01002", "69123"],
        }
    ).to_csv(tmp_path / "siren_insee_mapping.csv", index=False)
    pd.DataFrame(
        {
            "COM": ["01001", "01002", "69123"],
            "DEP": ["01", "01", "69"],
            "REG": ["84", "84", "84"],
        }
    ).to_csv(tmp_path / "communes.csv", index=False)

    result = step1.enrich_interco_with_communes(intercos_df(), members_df())
    result = result.set_index("nn_siren")

    cc_a = result.loc["200000001"]
    assert json.loads(cc_a["membres_siren"]) == ["210000011", "210000012"]
    assert cc_a["nb_membres"] == 2
    assert json.loads(cc_a["communes_code"]) == ["01001", "01002"]

    sm_b = result.loc["200000002"]
    assert json.loads(sm_b["membres_siren"]) == ["200000001", "220000001"]
    assert json.loads(sm_b["communes_siren"]) == ["210000011", "210000012"]
    assert sm_b["nb_communes"] == 2

    sm_c = result.loc["200000003"]
    assert json.loads(sm_c["membres_siren"]) == ["200000006", "180000001"]
    assert json.loads(sm_c["communes_code"]) == ["69123"]

    smo_d = result.loc["200000004"]
    assert smo_d["nb_communes"] == 0
    assert smo_d["communes_code"] is None

    missing = pd.read_csv(tmp_path / "siren_insee_missing.csv")
    assert missing.empty
