"""
Endpoints et logique métier pour les régions.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal, Optional

from fastapi import HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.input_limits import CODE_MAX_LENGTH, LIST_MAX_VALUES, NOM_MAX_LENGTH
from app.nom_search import (
    NOM_SEARCH_CANDIDATE_LIMIT,
    nom_search_limit,
    nom_search_sql_clause,
    normalize_nom_query,
)
from app.sql_json import (
    GEOMETRY_FIELDS,
    RANKED_SCORE_SQL,
    enum_value,
    geojson_column_sql,
    json_list_or_features_text,
    json_object_sql,
    keep_known_fields,
    rank_by_nom,
    ranked_json_rows,
)
from app.sql_params import sql_in

REGION_DEFAULT_PROPERTIES = ("nom", "code_region")

REGION_API_TO_SQL = {
    "code": "code_region",
    "nom": "nom",
    "codeChefLieu": "code_chef_lieu",
    "nomEnrichi": "nom_enrichi",
    "nomMajuscules": "nom_majuscules",
    "contour": "geometry_geojson",
    "centre": "centre_geojson",
    "bbox": "bbox_geojson",
    "surface": "surface",
}
REGION_SQL_TO_API = {v: k for k, v in REGION_API_TO_SQL.items()}

# Champ API → expression SQLite de sa valeur JSON (colonnes de la sous-requête
# « c »), dans l'ordre de RegionResponseSchema. centre, bbox et surface sont
# lus tels quels (calculés au chargement).
REGION_FIELD_JSON_SQL: dict[str, str] = {
    "nom": "c.nom",
    "code": "c.code_region",
    "codeChefLieu": "c.code_chef_lieu",
    "nomEnrichi": "c.nom_enrichi",
    "nomMajuscules": "c.nom_majuscules",
    "surface": "c.surface",
    "contour": geojson_column_sql("geometry_geojson"),
    "centre": geojson_column_sql("centre_geojson"),
    "bbox": geojson_column_sql("bbox_geojson"),
}
# Sans géométrie, contour est absent de la réponse.
NO_GEOMETRY_SQL = "COALESCE(json_valid(c.geometry_geojson), 0) = 0"


def region_json_fields(fields: Optional[list[str]]) -> set[str]:
    """Champs de la réponse : par défaut nom, code ; sinon nom, code et les
    champs demandés."""
    if not fields:
        return {REGION_SQL_TO_API[col] for col in REGION_DEFAULT_PROPERTIES}
    return {"nom", "code"} | set(fields)


def region_json_columns(api_fields: set[str], geometry: Optional[str] = None) -> str:
    """Colonnes de la sous-requête « c » pour ces champs (et la géométrie
    GeoJSON : centre, contour ou bbox)."""
    columns = ["code_region", "nom"]
    wanted = [field for field in REGION_FIELD_JSON_SQL if field in api_fields]
    if geometry is not None:
        wanted.append(geometry)
    for field in wanted:
        column = REGION_API_TO_SQL[field]
        if column not in columns:
            columns.append(column)
    if "contour" in api_fields and "geometry_geojson" not in columns:
        columns.append("geometry_geojson")
    return ", ".join(columns)


def region_json_select_sql(
    api_fields: set[str],
    *,
    score_sql: Optional[str] = None,
    geometry: Optional[str] = None,
) -> str:
    """
    Objet région en JSON ; si geometry, Feature GeoJSON dont la géométrie
    est cette colonne (centre, contour ou bbox). Aucun champ géométrique dans les
    propriétés d'une Feature (GEOMETRY_FIELDS).
    """
    pairs = [
        (field, sql)
        for field, sql in REGION_FIELD_JSON_SQL.items()
        if field in api_fields and (geometry is None or field not in GEOMETRY_FIELDS)
    ]
    if score_sql is not None:
        # _score après nom et code (ordre du schéma).
        pairs.insert(2, ("_score", score_sql))
    properties_sql = json_object_sql(pairs, omit_when={"contour": NO_GEOMETRY_SQL})
    if geometry is None:
        return properties_sql
    return (
        f"json_object('type', 'Feature', 'properties', {properties_sql}, "
        f"'geometry', {REGION_FIELD_JSON_SQL[geometry]})"
    )


def region_exists(db: Session, code: str) -> bool:
    row = db.execute(
        text("SELECT 1 FROM regions WHERE code_region = :code LIMIT 1"),
        {"code": code},
    ).fetchone()
    return row is not None


# limit par défaut de la liste des régions sans nom= (avec nom= :
# NOM_DEFAULT_LIMIT). Le défaut du paramètre est None pour distinguer les deux.
REGION_LIST_DEFAULT_LIMIT = 100

# Ordre de l'API historique : métropole, puis DROM, puis COM, chacun par code.
REGION_ZONE_ORDER_SQL = "CASE zone WHEN 'metro' THEN 0 WHEN 'drom' THEN 1 ELSE 2 END"


def list_region_entities(
    db: Session,
    *,
    nom: Optional[str] = None,
    zone: Optional[list[str]] = None,
    code: Optional[str] = None,
    fields: Optional[list[str]] = None,
    format: Optional[str] = None,
    geometry: Optional[str] = None,
    limit: Optional[int] = None,
    offset: int = 0,
) -> str:
    """
    Liste des régions : JSON de la réponse (FeatureCollection si geojson,
    géométrie selon geometry, centre par défaut), construit par SQLite. Tri
    par code ; recherche par nom : par score décroissant puis code, avec
    _score.
    """
    geojson_geometry = (
        (enum_value(geometry) or "centre") if enum_value(format) == "geojson" else None
    )
    # Recherche par nom : 400 sans lettre, limit par défaut NOM_DEFAULT_LIMIT.
    nom_query = normalize_nom_query(nom)
    if nom_query is not None:
        limit = nom_search_limit(limit)
    elif limit is None:
        limit = REGION_LIST_DEFAULT_LIMIT
    fields = keep_known_fields(fields, REGION_API_TO_SQL)

    params: dict = {}
    where = " WHERE 1=1"
    if zone and all([z.strip() in ("metro", "drom", "com") for z in zone]):
        where += sql_in("zone", [z.strip() for z in zone], params, "zone")
    if code is not None:
        where += " AND code_region = :code_region"
        params["code_region"] = code

    api_fields = region_json_fields(fields)
    columns = region_json_columns(api_fields, geojson_geometry)
    geojson = geojson_geometry is not None
    if nom_query is None:
        params["limit"] = limit
        params["offset"] = offset
        row_json_sql = region_json_select_sql(api_fields, geometry=geojson_geometry)
        rows = db.execute(
            text(
                f"SELECT {row_json_sql} FROM "
                f"(SELECT {columns}, {REGION_ZONE_ORDER_SQL} AS zone_ordre "
                f"FROM regions{where} ORDER BY zone_ordre, code_region "
                "LIMIT :limit OFFSET :offset) AS c "
                "ORDER BY c.zone_ordre, c.code_region"
            ),
            params,
        ).fetchall()
        return json_list_or_features_text(rows, geojson)

    where_nom = where + nom_search_sql_clause(params, nom_query)
    candidates = db.execute(
        text(
            f"SELECT code_region, nom_recherche FROM regions{where_nom} "
            "LIMIT :candidate_limit"
        ),
        {**params, "candidate_limit": NOM_SEARCH_CANDIDATE_LIMIT},
    ).fetchall()
    ranked = rank_by_nom(
        ((code, nom_recherche, None, code) for code, nom_recherche in candidates),
        nom_query,
        limit=limit,
        offset=offset,
    )
    rows = ranked_json_rows(
        db,
        region_json_select_sql(
            api_fields,
            score_sql=RANKED_SCORE_SQL,
            geometry=geojson_geometry,
        ),
        f"SELECT {columns} FROM regions{where}",
        "code_region",
        ranked,
        params,
    )
    return json_list_or_features_text(rows, geojson)


def get_region_entity_by_code(
    code: str,
    fields: Optional[list[str]],
    format: Literal["json", "geojson"],
    db: Session,
    geometry: Optional[str] = None,
) -> str:
    """Région par code : JSON (objet, ou Feature si geojson, géométrie selon
    geometry, centre par défaut) construit par SQLite."""
    fields = keep_known_fields(fields, REGION_API_TO_SQL)
    api_fields = region_json_fields(fields)
    geojson_geometry = (
        (enum_value(geometry) or "centre") if enum_value(format) == "geojson" else None
    )
    row_json_sql = region_json_select_sql(api_fields, geometry=geojson_geometry)
    row = db.execute(
        text(
            f"SELECT {row_json_sql} "
            f"FROM (SELECT {region_json_columns(api_fields, geojson_geometry)} "
            "FROM regions WHERE code_region = :code LIMIT 1) AS c"
        ),
        {"code": code},
    ).fetchone()
    if not row:
        raise HTTPException(
            status_code=404,
            detail=f"Région avec le code {code} non trouvée",
        )
    return row[0]


class Format(str, Enum):
    json = "json"
    geojson = "geojson"


class RegionGeometry(str, Enum):
    centre = "centre"
    contour = "contour"
    bbox = "bbox"


REGION_LIST_PARAMS = {
    "nom": Query(
        None,
        description=(
            "Recherche par nom (partiel, normalisé ; nom exact pour 1 ou 2 lettres)"
        ),
        max_length=NOM_MAX_LENGTH,
    ),
    "zone": Query(
        ["metro", "drom"],
        description="Filtrer par zone e.g metro, drom, com",
        max_length=LIST_MAX_VALUES,
    ),
    "code": Query(
        None, description="Recherche par code région", max_length=CODE_MAX_LENGTH
    ),
    "fields": Query(
        None,
        description="Liste des champs à inclure, séparés par des virgules",
        max_length=LIST_MAX_VALUES,
    ),
    "limit": Query(
        None,
        ge=1,
        le=1000,
        description="Nombre maximum de résultats (100 par défaut, 50 avec nom)",
    ),
    "offset": Query(0, ge=0, description="Offset pour la pagination"),
}
