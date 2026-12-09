"""Tests for GET /communes?lat=&lon= and /communes_associees_deleguees?lat=&lon=.

The lookup runs in SpatiaLite (locate_commune_row_spatialite), in three steps:
1. ST_Within: the commune whose polygon contains the point;
2. KNN2 (/communes only): otherwise the nearest commune within about
   10-16 km;
3. otherwise (far point, or filters excluding every KNN2 neighbour): the
   nearest bounding boxes, then the exact geodesic distance.

"Nearest" is measured geodesically, in metres. Where the old Shapely
lookup answered differently (it compared planar degrees), the comments say
so: every expected code was checked against a brute-force geodesic search.
"""

import time

import pytest

NANTES = "lat=47.2286807&lon=-1.5536439"


def commune_at(get_json, query: str) -> dict:
    body = get_json(f"/communes?{query}&fields=code,nom")
    assert isinstance(body, list)
    assert len(body) == 1, f"expected one commune, got {len(body)}"
    return body[0]


# --- Step 1: the point is inside a commune ----------------------------------


@pytest.mark.parametrize(
    ("lat", "lon", "expected"),
    [
        (47.2286807, -1.5536439, "44109"),  # Nantes
        (48.8566, 2.3522, "75056"),  # Paris (the commune, not an arrondissement)
        (43.2965, 5.3698, "13055"),  # Marseille
        (45.7640, 4.8357, "69123"),  # Lyon
        (41.92071246372859, 8.738948106765749, "2A004"),  # Ajaccio
    ],
)
def test_point_inside_metropolitan_commune(get_json, lat, lon, expected):
    assert commune_at(get_json, f"lat={lat}&lon={lon}")["code"] == expected


@pytest.mark.parametrize(
    ("lat", "lon", "expected"),
    [
        (16.24, -61.53, "97120"),  # Pointe-à-Pitre, Guadeloupe
        (14.6, -61.07, "97209"),  # Fort-de-France, Martinique
        (4.93, -52.33, "97302"),  # Cayenne, Guyane
        (-21.11, 55.53, "97410"),  # Saint-Benoît, La Réunion
        (-12.78, 45.23, "97611"),  # Mamoudzou, Mayotte
    ],
)
def test_point_inside_overseas_commune(get_json, lat, lon, expected):
    assert commune_at(get_json, f"lat={lat}&lon={lon}")["code"] == expected


def test_point_returns_requested_fields(get_json):
    body = get_json(
        f"/communes?{NANTES}&fields=code,nom,codesPostaux,surface,population,centre"
    )
    assert len(body) == 1
    commune = body[0]
    assert set(commune) == {
        "code",
        "nom",
        "codesPostaux",
        "surface",
        "population",
        "centre",
    }
    assert commune["code"] == "44109"
    assert commune["centre"]["type"] == "Point"


# --- Step 2: the point is near France (KNN2) --------------------------------


def test_point_near_coast_same_with_both_lookups(get_json):
    # Off the Île de Ré, about 300 m from the nearest commune.
    assert commune_at(get_json, "lat=46.231973&lon=-1.408865")["code"] == "17207"


@pytest.mark.parametrize(
    ("lat", "lon", "expected"),
    [
        # Shapely answered a commune farther away (in metres) for each point.
        (42.391452, 9.589652, "2B307"),  # Santa-Lucia-di-Moriani, 4.5 km
        (49.144714, 7.539892, "57741"),  # Walschbronn, 2.6 km
        (48.320862, -4.753381, "29190"),  # Plougonvelin, 0.9 km
        (49.335419, -1.7594, "50412"),  # Port-Bail-sur-Mer, 1.8 km
        (48.176124, 7.703018, "67277"),  # Mackenheim, 5.4 km
    ],
)
def test_point_near_france_returns_geodesic_nearest(get_json, lat, lon, expected):
    assert commune_at(get_json, f"lat={lat}&lon={lon}")["code"] == expected


# --- Step 3: far point, or filters excluding the KNN2 neighbours ------------


def test_point_far_away_returns_nearest(get_json):
    # 0,0 is in the Gulf of Guinea: the nearest commune is Bonifacio.
    assert commune_at(get_json, "lat=0&lon=0")["code"] == "2A041"


def test_point_at_sea_returns_geodesic_nearest(get_json):
    # 88 km off the coast: L'Île-d'Yeu is the nearest in metres
    # (Shapely answered Bangor, 56009, nearest in planar degrees).
    assert commune_at(get_json, "lat=46.5&lon=-3.5")["code"] == "85113"


def test_point_far_away_answers_quickly(api_get):
    # Regression: with KNN2 expand=1 this point took 85 s.
    start = time.perf_counter()
    response = api_get("/communes?lat=0&lon=0&fields=code")
    elapsed = time.perf_counter() - start
    assert response.status_code == 200
    assert elapsed < 10, f"took {elapsed:.1f} s"


# --- Filters ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ("codeDepartement=44", "44109"),  # contains the point
        ("codeRegion=52", "44109"),
        ("codePostal=44000", "44109"),
        ("codePostal=44400", "44143"),  # Rezé, next to Nantes
        ("nom=rezé", "44143"),
        ("codeDepartement=85", "85262"),  # nearest in Vendée
    ],
)
def test_point_with_filters(get_json, filters, expected):
    assert commune_at(get_json, f"{NANTES}&{filters}")["code"] == expected


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        # Far from the point: the filters exclude every KNN2 neighbour.
        # Shapely answered 13096 and 35124.
        ("codeDepartement=13", "13061"),
        ("codeRegion=53", "56250"),
    ],
)
def test_point_with_distant_filter_returns_geodesic_nearest(
    get_json, filters, expected
):
    assert commune_at(get_json, f"{NANTES}&{filters}")["code"] == expected


def test_point_with_filter_matching_nothing_is_404(api_get):
    response = api_get(f"/communes?{NANTES}&nom=zzzz")
    assert response.status_code == 404


def test_point_invalid_latitude_is_422(api_get):
    assert api_get("/communes?lat=abc&lon=1").status_code == 422


# --- /communes_associees_deleguees (COMA/COMD) --------------------------------
# No KNN2 step: the COM polygons cover the whole territory, so the nearest
# neighbours are almost always COMs, which the COMA/COMD filter drops.


def associee_at(get_json, query: str) -> dict:
    body = get_json(
        f"/communes_associees_deleguees?{query}&fields=code,nom,type,chefLieu"
    )
    assert isinstance(body, list)
    assert len(body) == 1, f"expected one commune, got {len(body)}"
    return body[0]


@pytest.mark.parametrize(
    ("lat", "lon", "expected", "chef_lieu", "type_"),
    [
        (48.298417, 2.290171, "45190", "45191", "commune-deleguee"),  # Mainvilliers
        (47.169088, -0.413069, "49342", "49373", "commune-deleguee"),  # Tancoigné
        # Same code as its commune nouvelle: the COMD, not the COM, is returned.
        (47.26007, -0.337421, "49003", "49003", "commune-deleguee"),
        (47.711432, 5.044782, "52261", "52094", "commune-associee"),  # Lamargelle
        (46.281351, 4.772771, "71260", "71270", "commune-associee"),  # Loché
    ],
)
def test_associee_point_inside(get_json, lat, lon, expected, chef_lieu, type_):
    commune = associee_at(get_json, f"lat={lat}&lon={lon}")
    assert commune["code"] == expected
    assert commune["chefLieu"] == chef_lieu
    assert commune["type"] == type_


@pytest.mark.parametrize(
    ("lat", "lon", "expected"),
    [
        # Inside a COM without any COMA/COMD: the nearest one.
        # Shapely answered 14148 (1.3 km) and 86245 (21.2 km).
        (49.01556, 0.32563, "14265"),  # Fervaques, 953 m (point in Cernay)
        (47.030056, 0.660812, "37209"),  # Saint-Bauld, 20.1 km
        # At sea or far away (step 3). Shapely answered 29092 and 04010.
        (46.5, -3.5, "44021"),  # Bourgneuf-en-Retz, 130 km
        (41.92, 8.74, "04052"),  # from Ajaccio: no COMA/COMD in Corsica
        (-21.11, 55.53, "04052"),  # from La Réunion: none overseas
        (0, 0, "65188"),  # Gavarnie
    ],
)
def test_associee_point_outside_returns_geodesic_nearest(get_json, lat, lon, expected):
    assert associee_at(get_json, f"lat={lat}&lon={lon}")["code"] == expected


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ("codeDepartement=49", "49360"),
        ("codeRegion=53", "56064"),  # Shapely answered 35168
        ("nom=saint", "49320"),  # Shapely answered 85224 (25.6 km vs 21.8 km)
    ],
)
def test_associee_point_with_filters(get_json, filters, expected):
    assert associee_at(get_json, f"{NANTES}&{filters}")["code"] == expected


def test_associee_point_with_filter_matching_nothing_is_404(api_get):
    response = api_get(f"/communes_associees_deleguees?{NANTES}&codeDepartement=13")
    assert response.status_code == 404


def test_lat_lon_mairie_only(get_json):
    """fields=mairie alone used to fail with a 500."""
    body = get_json("/communes?lat=48.85&lon=2.35&fields=mairie")
    assert body == [
        {
            "nom": "Paris",
            "code": "75056",
            "mairie": {
                "type": "Point",
                # Points arrondis à 4 décimales (POINT_DECIMALS, step 7).
                "coordinates": [2.3525, 48.8564],
            },
        }
    ]


@pytest.mark.parametrize("geometry", ["centre", "contour", "bbox", "mairie"])
def test_lat_lon_geojson(get_json, geometry):
    """format=geojson used to fail with a 500: one Feature in a FeatureCollection."""
    body = get_json(f"/communes?lat=48.85&lon=2.35&format=geojson&geometry={geometry}")
    assert body["type"] == "FeatureCollection"
    assert len(body["features"]) == 1
    feature = body["features"][0]
    assert feature["type"] == "Feature"
    assert feature["properties"]["code"] == "75056"
    assert geometry not in feature["properties"]
    assert feature["geometry"]["type"] in ("Point", "Polygon", "MultiPolygon")
