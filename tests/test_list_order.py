"""List orders that match the legacy API (geo.api.gouv.fr).

- /regions: metropolitan regions, then DROM, then COM, each sorted by code.
- /communes_associees_deleguees: associées (COMA), then déléguées (COMD),
  each sorted by code.
- /epcis: metropolitan EPCIs, then overseas ones (régions 01 to 06), each
  sorted by code. /groupement_collectivites_territoriales, absent from the
  legacy API, stays sorted by name.

A name search (nom=) is ranked by relevance, not by these orders.
"""

import pytest
from helpers import codes

OVERSEAS_REGIONS = {"01", "02", "03", "04", "06"}
ZONES = ("metro", "drom", "com")


def region_codes(get_json, query):
    return [r["code"] for r in get_json(f"/regions{query}")]


@pytest.mark.parametrize(
    "zones", [("metro", "drom", "com"), ("drom", "com"), ("com", "metro")]
)
def test_regions_order(get_json, zones):
    # The zones come metro, drom, com (whatever the order in zone=), each
    # sorted by code.
    query = "?zone=" + ",".join(zones)
    expected = []
    for zone in ZONES:
        if zone in zones:
            zone_codes = region_codes(get_json, f"?zone={zone}")
            assert zone_codes == sorted(zone_codes)
            expected += zone_codes
    assert region_codes(get_json, query) == expected
    # The GeoJSON list follows the same order.
    assert codes(get_json(f"/regions{query}&format=geojson")) == expected


def test_regions_default_order(get_json):
    assert [r["code"] for r in get_json("/regions")] == [
        "11", "24", "27", "28", "32", "44", "52", "53", "75", "76", "84", "93", "94",
        "01", "02", "03", "04", "06",
    ]  # fmt: skip


def test_regions_order_with_offset(get_json):
    everything = [r["code"] for r in get_json("/regions?zone=metro,drom,com")]
    page = get_json("/regions?zone=metro,drom,com&limit=5&offset=11")
    assert [r["code"] for r in page] == everything[11:16]


@pytest.mark.parametrize("query", ["", "?codeDepartement=01", "?codeDepartement=14"])
def test_communes_associees_deleguees_order(get_json, query):
    sep = "&" if query else "?"
    items = get_json(f"/communes_associees_deleguees{query}{sep}fields=code,type")
    types = [item["type"] for item in items]
    assert {"commune-associee", "commune-deleguee"} <= set(types)
    expected = sorted(items, key=lambda i: (i["type"] != "commune-associee", i["code"]))
    assert items == expected
    assert codes(
        get_json(f"/communes_associees_deleguees{query}{sep}format=geojson")
    ) == [item["code"] for item in items]


@pytest.mark.parametrize(
    "query", ["", "?codeRegion=94", "?codeDepartement=01", "?codeRegion=01"]
)
def test_epcis_order(get_json, query):
    sep = "&" if query else "?"
    epcis = get_json(f"/epcis{query}{sep}fields=code,codesRegions")
    expected = sorted(
        epcis,
        key=lambda e: (bool(OVERSEAS_REGIONS & set(e["codesRegions"])), e["code"]),
    )
    assert epcis == expected
    assert codes(get_json(f"/epcis{query}{sep}format=geojson")) == [
        e["code"] for e in epcis
    ]


def test_epcis_metro_before_overseas(get_json):
    epcis = get_json("/epcis?fields=code,codesRegions")
    overseas = [bool(OVERSEAS_REGIONS & set(e["codesRegions"])) for e in epcis]
    first_overseas = overseas.index(True)
    assert not any(overseas[:first_overseas])
    assert all(overseas[first_overseas:])


def test_groupements_still_by_name(get_json):
    names = [g["nom"] for g in get_json("/groupement_collectivites_territoriales")]
    assert names == sorted(names)
