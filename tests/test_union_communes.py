"""build_data step 6: union of commune polygons (coverage_union_all, or
unary_union when the polygons overlap). No data needed."""

import importlib
import sys
from pathlib import Path

import pytest
import shapely
from shapely.geometry import box

BUILD_DATA = Path(__file__).resolve().parent.parent / "build_data"


@pytest.fixture
def step6(monkeypatch):
    monkeypatch.syspath_prepend(str(BUILD_DATA))
    sys.modules.pop("6_assemble_by_admin_units", None)
    return importlib.import_module("6_assemble_by_admin_units")


def test_coverage_union_of_communes_sharing_edges(step6):
    communes = [box(0, 0, 1, 1), box(1, 0, 2, 1), box(0, 1, 1, 2), box(1, 1, 2, 2)]
    merged = step6.union_communes(communes, "dep")
    assert merged.equals(box(0, 0, 2, 2))
    assert step6.union_fallbacks == []


def test_edges_without_the_same_vertices_use_unary_union(step6):
    # The top edge of the lower squares has a vertex at (1, 1), the bottom edge
    # of the upper rectangle doesn't: coverage_union_all gives an invalid result.
    communes = [box(0, 0, 1, 1), box(1, 0, 2, 1), box(0, 1, 2, 2)]
    merged = step6.union_communes(communes, "dep")
    assert merged.equals(box(0, 0, 2, 2))
    assert shapely.is_valid(merged)
    assert step6.union_fallbacks == ["dep"]


def test_overlapping_polygons_use_unary_union(step6):
    overlapping = [box(0, 0, 2, 1), box(1, 0, 3, 1)]
    merged = step6.union_communes(overlapping, "200000001")
    assert merged.equals(box(0, 0, 3, 1))
    assert step6.union_fallbacks == ["200000001"]


def test_same_polygon_twice_counts_once(step6):
    commune = box(0, 0, 1, 1)
    merged = step6.union_communes([commune, commune, box(1, 0, 2, 1)], "cc")
    assert merged.equals(box(0, 0, 2, 1))
    assert shapely.is_valid(merged)
    assert step6.union_fallbacks == []
