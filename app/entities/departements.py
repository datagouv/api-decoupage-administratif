"""
Endpoints et logique métier pour les départements.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal, Optional

from fastapi import HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.nom_search import NOM_SEARCH_CANDIDATE_LIMIT, nom_search_sql_clause
from app.normalize_string import normalize_string
from app.sql_json import (
    RANKED_SCORE_SQL,
    geojson_column_sql,
    json_array_text,
    json_object_sql,
    rank_by_nom,
    ranked_json_rows,
)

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


def departement_json_columns(api_fields: set[str], geojson: bool = False) -> str:
    """Colonnes de la sous-requête « c » pour ces champs."""
    columns = ["code_departement", "nom"]
    for field in DEPARTEMENT_FIELD_JSON_SQL:
        column = DEPARTEMENT_API_TO_SQL[field]
        if field in api_fields and column not in columns:
            columns.append(column)
    if (geojson or "contour" in api_fields) and "geometry_geojson" not in columns:
        columns.append("geometry_geojson")
    return ", ".join(columns)


def departement_json_select_sql(
    api_fields: set[str],
    *,
    score_sql: Optional[str] = None,
    geojson: bool = False,
) -> str:
    """Objet département en JSON (Feature avec le contour si geojson)."""
    pairs = [
        (field, sql)
        for field, sql in DEPARTEMENT_FIELD_JSON_SQL.items()
        if field in api_fields
    ]
    if score_sql is not None:
        # _score après nom, code et codeRegion (ordre du schéma).
        position = sum(1 for key, _ in pairs if key in ("nom", "code", "codeRegion"))
        pairs.insert(position, ("_score", score_sql))
    properties_sql = json_object_sql(pairs, omit_when={"contour": NO_GEOMETRY_SQL})
    if not geojson:
        return properties_sql
    return (
        f"json_object('type', 'Feature', 'properties', {properties_sql}, "
        f"'geometry', {geojson_column_sql('geometry_geojson')})"
    )


def validate_departement_fields(fields: Optional[list[str]]) -> None:
    """400 si un champ demandé n'existe pas pour les départements."""
    for field in fields or []:
        if field not in DEPARTEMENT_API_TO_SQL:
            raise HTTPException(
                status_code=400,
                detail=f"Le champ '{field}' n'est pas reconnu pour les départements.",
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
    Liste des départements : JSON de la réponse, construit par SQLite. Tri
    par code ; recherche par nom : par score décroissant puis code, avec
    _score.
    """
    nom_query = None
    if nom is not None:
        nom_query = normalize_string(nom)
        if not nom_query:
            return "[]"
    validate_departement_fields(fields)

    params: dict = {}
    where = " WHERE 1=1"
    if zone and all([z.strip() in ("metro", "drom", "com") for z in zone]):
        zones = [f"'{z.strip()}'" for z in zone]
        where += f" AND zone IN ({','.join(zones)})"
    if region:
        where += " AND code_region = :region"
        params["region"] = region
    if code is not None:
        where += " AND code_departement = :code_departement"
        params["code_departement"] = code

    api_fields = departement_json_fields(fields)
    columns = departement_json_columns(api_fields)
    if nom_query is None:
        source = f"SELECT {columns} FROM departements{where} ORDER BY code_departement"
        if limit is not None or offset:
            # SQLite : LIMIT avant OFFSET, et OFFSET exige LIMIT (-1 = sans limite).
            source += " LIMIT :limit OFFSET :offset"
            params["limit"] = limit if limit is not None else -1
            params["offset"] = offset
        row_json_sql = departement_json_select_sql(api_fields)
        rows = db.execute(
            text(
                f"SELECT {row_json_sql} FROM ({source}) AS c ORDER BY c.code_departement"
            ),
            params,
        ).fetchall()
        return json_array_text(rows)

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
        departement_json_select_sql(api_fields, score_sql=RANKED_SCORE_SQL),
        f"SELECT {columns} FROM departements{where}",
        "code_departement",
        ranked,
        params,
    )
    return json_array_text(rows)


def get_departement_entity_by_code(
    code: str,
    fields: Optional[list[str]],
    format: Literal["json", "geojson"],
    db: Session,
) -> str:
    """Département par code : JSON (objet, ou Feature avec le contour si
    geojson) construit par SQLite."""
    validate_departement_fields(fields)
    api_fields = departement_json_fields(fields)
    geojson = format == "geojson"
    row = db.execute(
        text(
            f"SELECT {departement_json_select_sql(api_fields, geojson=geojson)} "
            f"FROM (SELECT {departement_json_columns(api_fields, geojson)} "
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
    "nom": Query(None, description="Recherche par nom (partiel, normalisé)"),
    "zone": Query(
        ["metro", "drom"], description="Filtrage par zone (metro, drom, com)"
    ),
    "code": Query(None, description="Recherche par code département"),
    "codeRegion": Query(None, description="Filtrer par code région"),
    "fields": Query(
        None,
        description="Liste des champs à inclure, séparés par des virgules",
    ),
    "format": Query(
        Format.json,
        description="Format de réponse attendu",
    ),
    "geometry": Query(
        DepartementGeometry.centre,
        description="Géométrie à utiliser pour la sortie géographique",
    ),
    "limit": Query(
        None,
        ge=1,
        le=1000,
        description="Nombre maximum de résultats (optionnel)",
    ),
    "offset": Query(0, ge=0, description="Offset pour la pagination"),
}
