"""Utilitaires géométriques partagés."""

from __future__ import annotations

import json
from typing import Optional

from pyproj import Geod

_GEOD = Geod(ellps="WGS84")


def parse_geometry(geom_str):
    """
    Parse geometry from GeoJSON string.
    Returns a GeoJSON geometry dict or None.
    """
    if not geom_str:
        return None

    try:
        return json.loads(geom_str)
    except (json.JSONDecodeError, ValueError, TypeError):
        return None


def compute_surface_hectares(geom_shape) -> Optional[float]:
    """Surface en hectares (aligné api-geo: aire géodésique / 10000)."""
    if geom_shape is None or geom_shape.is_empty:
        return None
    area_m2, _ = _GEOD.geometry_area_perimeter(geom_shape)
    return round(abs(area_m2) / 10000, 2)


def resolve_lat_lon_point(
    lat: Optional[float],
    lon: Optional[float],
) -> Optional[tuple[float, float]]:
    """
    Retourne (lon, lat) si les deux coordonnées sont valides.
    Si un seul paramètre est renseigné, retourne None (filtre ignoré).
    """
    if lat is None or lon is None:
        return None
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat_f <= 90 and -180 <= lon_f <= 180):
        return None
    return lon_f, lat_f


def centre_geojson_from_shape(geom_shape) -> Optional[dict]:
    if geom_shape is None or geom_shape.is_empty:
        return None
    return {
        "type": "Point",
        "coordinates": [geom_shape.centroid.x, geom_shape.centroid.y],
    }


def bbox_geojson_from_shape(geom_shape) -> Optional[dict]:
    if geom_shape is None or geom_shape.is_empty:
        return None
    minx, miny, maxx, maxy = geom_shape.bounds
    return {
        "type": "Polygon",
        "coordinates": [
            [
                [minx, miny],
                [maxx, miny],
                [maxx, maxy],
                [minx, maxy],
                [minx, miny],
            ],
        ],
    }
