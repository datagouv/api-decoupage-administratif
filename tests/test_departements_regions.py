"""Tests for GET /departements and GET /regions."""

import pytest
from helpers import codes

# --- /departements --------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected_count"),
    [
        # Default zones are metro + drom: 96 + 5.
        ("/departements", 101),
        ("/departements?zone=metro,drom,com", 109),
        ("/departements?zone=drom,com", 13),
        ("/departements?zone=drom", 5),
    ],
)
def test_list_departements(get_json, url, expected_count):
    body = get_json(url)
    assert len(body) == expected_count
    for departement in body:
        assert set(departement) == {"nom", "code", "codeRegion"}


def test_departements_by_zone_content(get_json):
    drom = set(codes(get_json("/departements?zone=drom")))
    assert drom == {"971", "972", "973", "974", "976"}
    drom_com = set(codes(get_json("/departements?zone=drom,com")))
    assert drom < drom_com
    assert all(code.startswith(("97", "98")) for code in drom_com)
    default = set(codes(get_json("/departements")))
    assert {"2A", "2B", "75"} <= default
    assert drom <= default
    assert not (drom_com - drom) & default


def test_departement_by_code_filter(get_json):
    body = get_json("/departements?zone=metro,drom,com&code=44")
    assert body == [{"nom": "Loire-Atlantique", "code": "44", "codeRegion": "52"}]


# --- /regions ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected_count"),
    [
        ("/regions", 18),
        ("/regions?zone=metro,drom,com", 26),
    ],
)
def test_list_regions(get_json, url, expected_count):
    body = get_json(url)
    assert len(body) == expected_count
    for region in body:
        assert set(region) == {"nom", "code"}
    assert {"11", "52", "94", "01"} <= set(codes(body))


def test_region_by_code_filter(get_json):
    body = get_json("/regions?zone=metro,drom,com&code=52")
    assert body == [{"nom": "Pays de la Loire", "code": "52"}]
