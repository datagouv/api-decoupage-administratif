"""
Endpoints et logique métier pour les départements.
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

DEPARTEMENT_DEFAULT_PROPERTIES = ("nom", "code_departement", "code_region")

DEPARTEMENT_API_TO_SQL = {
    "code": "code_departement",
    "nom": "nom",
    "codeRegion": "code_region",
    "codeChefLieu": "code_chef_lieu",
    "nomEnrichi": "nom_enrichi",
    "nomMajuscules": "nom_majuscules",
    "contour": "geometry_geojson",
    "centre": "centre_geojson",
    "bbox": "bbox_geojson",
    "surface": "surface",
}
DEPARTEMENT_SQL_TO_API = {v: k for k, v in DEPARTEMENT_API_TO_SQL.items()}

# Champ API → expression SQLite de sa valeur JSON (colonnes de la sous-requête
# « c »), dans l'ordre de DepartementResponseSchema. centre, bbox et surface
# sont lus tels quels (calculés au chargement).
DEPARTEMENT_FIELD_JSON_SQL: dict[str, str] = {
    "nom": "c.nom",
    "code": "c.code_departement",
    "codeRegion": "c.code_region",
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


def departement_json_fields(fields: Optional[list[str]]) -> set[str]:
    """Champs de la réponse : par défaut nom, code, codeRegion ; sinon nom,
    code et les champs demandés."""
    if not fields:
        return {DEPARTEMENT_SQL_TO_API[col] for col in DEPARTEMENT_DEFAULT_PROPERTIES}
    return {"nom", "code"} | set(fields)


def departement_json_columns(
    api_fields: set[str], geometry: Optional[str] = None
) -> str:
    """Colonnes de la sous-requête « c » pour ces champs (et la géométrie
    GeoJSON : centre, contour ou bbox)."""
    columns = ["code_departement", "nom"]
    wanted = [field for field in DEPARTEMENT_FIELD_JSON_SQL if field in api_fields]
    if geometry is not None:
        wanted.append(geometry)
    for field in wanted:
        column = DEPARTEMENT_API_TO_SQL[field]
        if column not in columns:
            columns.append(column)
    if "contour" in api_fields and "geometry_geojson" not in columns:
        columns.append("geometry_geojson")
    return ", ".join(columns)


def departement_json_select_sql(
    api_fields: set[str],
    *,
    score_sql: Optional[str] = None,
    geometry: Optional[str] = None,
) -> str:
    """
    Objet département en JSON ; si geometry, Feature GeoJSON dont la
    géométrie est cette colonne (centre, contour ou bbox). Aucun champ géométrique dans les
    propriétés d'une Feature (GEOMETRY_FIELDS).
    """
    pairs = [
        (field, sql)
        for field, sql in DEPARTEMENT_FIELD_JSON_SQL.items()
        if field in api_fields and (geometry is None or field not in GEOMETRY_FIELDS)
    ]
    if score_sql is not None:
        # _score après nom, code et codeRegion (ordre du schéma).
        position = sum(1 for key, _ in pairs if key in ("nom", "code", "codeRegion"))
        pairs.insert(position, ("_score", score_sql))
    properties_sql = json_object_sql(pairs, omit_when={"contour": NO_GEOMETRY_SQL})
    if geometry is None:
        return properties_sql
    return (
        f"json_object('type', 'Feature', 'properties', {properties_sql}, "
        f"'geometry', {DEPARTEMENT_FIELD_JSON_SQL[geometry]})"
    )


def departement_exists(db: Session, code: str) -> bool:
    row = db.execute(
        text("SELECT 1 FROM departements WHERE code_departement = :code LIMIT 1"),
        {"code": code},
    ).fetchone()
    return row is not None


def list_departement_entities(
    db: Session,
    *,
    nom: Optional[str] = None,
    zone: Optional[list[str]] = None,
    code: Optional[str] = None,
    region: Optional[str] = None,
    fields: Optional[list[str]] = None,
    format: Optional[str] = None,
    geometry: Optional[str] = None,
    limit: Optional[int] = None,
    offset: int = 0,
) -> str:
    """
    Liste des départements : JSON de la réponse (FeatureCollection si
    geojson, géométrie selon geometry, centre par défaut), construit par
    SQLite. Tri par code ; recherche par nom : par score décroissant puis
    code, avec _score.
    """
    geojson_geometry = (
        (enum_value(geometry) or "centre") if enum_value(format) == "geojson" else None
    )
    # Recherche par nom : 400 sans lettre, limit par défaut NOM_DEFAULT_LIMIT.
    nom_query = normalize_nom_query(nom)
    if nom_query is not None:
        limit = nom_search_limit(limit)
    fields = keep_known_fields(fields, DEPARTEMENT_API_TO_SQL)

    params: dict = {}
    where = " WHERE 1=1"
    if zone and all([z.strip() in ("metro", "drom", "com") for z in zone]):
        where += sql_in("zone", [z.strip() for z in zone], params, "zone")
    if region:
        where += " AND code_region = :region"
        params["region"] = region
    if code is not None:
        where += " AND code_departement = :code_departement"
        params["code_departement"] = code

    api_fields = departement_json_fields(fields)
    columns = departement_json_columns(api_fields, geojson_geometry)
    geojson = geojson_geometry is not None
    if nom_query is None:
        source = f"SELECT {columns} FROM departements{where} ORDER BY code_departement"
        if limit is not None or offset:
            # SQLite : LIMIT avant OFFSET, et OFFSET exige LIMIT (-1 = sans limite).
            source += " LIMIT :limit OFFSET :offset"
            params["limit"] = limit if limit is not None else -1
            params["offset"] = offset
        row_json_sql = departement_json_select_sql(
            api_fields, geometry=geojson_geometry
        )
        rows = db.execute(
            text(
                f"SELECT {row_json_sql} FROM ({source}) AS c ORDER BY c.code_departement"
            ),
            params,
        ).fetchall()
        return json_list_or_features_text(rows, geojson)

    where_nom = where + nom_search_sql_clause(params, nom_query)
    candidates = db.execute(
        text(
            "SELECT code_departement, nom_recherche FROM departements"
            f"{where_nom} LIMIT :candidate_limit"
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
        departement_json_select_sql(
            api_fields,
            score_sql=RANKED_SCORE_SQL,
            geometry=geojson_geometry,
        ),
        f"SELECT {columns} FROM departements{where}",
        "code_departement",
        ranked,
        params,
    )
    return json_list_or_features_text(rows, geojson)


def get_departement_entity_by_code(
    code: str,
    fields: Optional[list[str]],
    format: Literal["json", "geojson"],
    db: Session,
    geometry: Optional[str] = None,
) -> str:
    """Département par code : JSON (objet, ou Feature si geojson, géométrie
    selon geometry, centre par défaut) construit par SQLite."""
    fields = keep_known_fields(fields, DEPARTEMENT_API_TO_SQL)
    api_fields = departement_json_fields(fields)
    geojson_geometry = (
        (enum_value(geometry) or "centre") if enum_value(format) == "geojson" else None
    )
    row_json_sql = departement_json_select_sql(api_fields, geometry=geojson_geometry)
    row = db.execute(
        text(
            f"SELECT {row_json_sql} "
            f"FROM (SELECT {departement_json_columns(api_fields, geojson_geometry)} "
            "FROM departements WHERE code_departement = :code LIMIT 1) AS c"
        ),
        {"code": code},
    ).fetchone()
    if not row:
        raise HTTPException(
            status_code=404,
            detail=f"Département avec le code {code} non trouvé",
        )
    return row[0]


class Format(str, Enum):
    json = "json"
    geojson = "geojson"


class DepartementGeometry(str, Enum):
    centre = "centre"
    contour = "contour"
    bbox = "bbox"


DEPARTEMENT_LIST_PARAMS = {
    "nom": Query(
        None,
        description=(
            "Recherche par nom (partiel, normalisé ; nom exact pour 1 ou 2 lettres)"
        ),
        max_length=NOM_MAX_LENGTH,
    ),
    "zone": Query(
        ["metro", "drom"],
        description="Filtrage par zone (metro, drom, com)",
        max_length=LIST_MAX_VALUES,
    ),
    "code": Query(
        None, description="Recherche par code département", max_length=CODE_MAX_LENGTH
    ),
    "codeRegion": Query(
        None, description="Filtrer par code région", max_length=CODE_MAX_LENGTH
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
        description="Nombre maximum de résultats (sans limite par défaut, 50 avec nom)",
    ),
    "offset": Query(0, ge=0, description="Offset pour la pagination"),
}
