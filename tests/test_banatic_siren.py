"""build_data step 1: COM -> Siren from the BANATIC SIREN-INSEE zip.

A small zip stands for the BANATIC document: no network needed.
"""

import importlib
import io
import sys
import zipfile
from pathlib import Path

import pandas as pd
import pytest

BUILD_DATA = Path(__file__).resolve().parent.parent / "build_data"


@pytest.fixture
def step1(monkeypatch):
    monkeypatch.syspath_prepend(str(BUILD_DATA))
    sys.modules.pop("1_download_decoupage_administratif_data", None)
    return importlib.import_module("1_download_decoupage_administratif_data")


def xlsx(rows, year):
    df = pd.DataFrame(
        rows,
        columns=[
            "Reg_com",
            "dep_com",
            "siren",
            "insee",
            "nom_com",
            f"ptot_{year}",
            f"pmun_{year}",
        ],
    )
    buffer = io.BytesIO()
    df.to_excel(buffer, index=False, sheet_name="insee_siren")
    return buffer.getvalue()


@pytest.fixture
def banatic_zip(tmp_path):
    path = tmp_path / "banatic_siren_insee.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "Banatic_SirenInsee2025.xlsx",
            xlsx(
                [
                    ["84", "01", "210100012", "01001", "A", "1", "1"],
                    ["84", "01", "210100020", "01002", "B", "1", "1"],
                ],
                2025,
            ),
        )
        archive.writestr(
            "Banatic_SirenInsee2026.xlsx",
            xlsx(
                [
                    ["84", "01", "210100012", "01001", "A", "1", "1"],
                    ["84", "01", "210100046", "01004", "C", "1", "1"],
                ],
                2026,
            ),
        )
    return path


@pytest.mark.parametrize(
    ("year", "expected"),
    [
        ("2025", {"01001": "210100012", "01002": "210100020"}),
        ("2026", {"01001": "210100012", "01004": "210100046"}),
    ],
)
def test_reads_the_year_asked(step1, banatic_zip, year, expected):
    df = step1.read_banatic_siren(banatic_zip, year)
    assert list(df.columns) == ["COM", "Siren"]
    assert dict(zip(df["COM"], df["Siren"])) == expected


def test_codes_keep_leading_zeros(step1, banatic_zip):
    df = step1.read_banatic_siren(banatic_zip, "2026")
    assert df["COM"].iloc[0] == "01001"


def test_missing_year_names_the_files(step1, banatic_zip):
    with pytest.raises(RuntimeError, match="Banatic_SirenInsee2027.xlsx.*2025"):
        step1.read_banatic_siren(banatic_zip, "2027")


def test_missing_columns(step1, tmp_path):
    path = tmp_path / "bad.zip"
    buffer = io.BytesIO()
    pd.DataFrame({"code": ["01001"], "siren": ["210100012"]}).to_excel(
        buffer, index=False
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("Banatic_SirenInsee2026.xlsx", buffer.getvalue())
    with pytest.raises(RuntimeError, match="missing columns.*insee"):
        step1.read_banatic_siren(path, "2026")
