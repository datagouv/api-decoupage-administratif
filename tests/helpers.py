"""Assertion helpers shared by the test modules."""

# Bounds for "the whole territory" lists. Exact counts change every year
# (communes merge), so we only check an order of magnitude.
MIN_COMMUNES = 34000
MAX_COMMUNES = 36000


def codes(items) -> list[str]:
    """Codes of a JSON list or of a GeoJSON FeatureCollection."""
    if isinstance(items, dict) and items.get("type") == "FeatureCollection":
        return [f["properties"]["code"] for f in items["features"]]
    return [item["code"] for item in items]


def assert_feature_collection(body, geometry_types):
    assert body["type"] == "FeatureCollection"
    assert body["features"], "FeatureCollection is empty"
    for feature in body["features"]:
        assert_feature(feature, geometry_types)


def assert_feature(body, geometry_types):
    assert body["type"] == "Feature"
    assert isinstance(body["properties"], dict)
    assert body["geometry"]["type"] in geometry_types
    assert body["geometry"]["coordinates"]
