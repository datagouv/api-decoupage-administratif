"""
Endpoints et logique métier pour les AOM (Autorités Organisatrices de Mobilité).
"""

from __future__ import annotations

from enum import Enum
from typing import Literal, Optional

from fastapi import HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.entities.intercommunalites import parse_communes_code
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

AOM_DEFAULT_PROPERTIES = (
    "nom",
    "code",
    "nbCommunes",
    "codesDepartements",
    "codesRegions",
)

AOM_API_TO_SQL = {
    "code": "siren",
    "nom": "nom",
    "nbCommunes": "nb_communes",
    "contour": "geometry_geojson",
    "centre": "geometry_geojson",
    "bbox": "geometry_geojson",
    "surface": "geometry_geojson",
}
AOM_COMPUTED_FIELDS = frozenset({"codesDepartements", "codesRegions"})


def validate_aom_fields(fields: Optional[list[str]]) -> None:
    """400 si un champ demandé n'existe pas pour les AOM."""
    for field in fields or []:
        if field not in AOM_API_TO_SQL and field not in AOM_COMPUTED_FIELDS:
            raise HTTPException(
                status_code=400,
                detail=f"Le champ '{field}' n'est pas reconnu pour les AOM.",
            )


def _admin_codes_sql(column: str) -> str:
    """Codes (départements ou régions) distincts et triés des communes membres
    (type COM) ; aucune → []."""
    return (
        "json((SELECT json_group_array(code) FROM ("
        f"SELECT DISTINCT m.{column} AS code FROM json_each(c.communes_code) AS j "
        "JOIN communes_metadata AS m ON m.com = trim(j.value) AND m.typecom = 'COM' "
        f"WHERE COALESCE(m.{column}, '') <> '' ORDER BY m.{column})))"
    )


# Champ API → expression SQLite de sa valeur JSON (colonnes de la sous-requête
# « c »), dans l'ordre de AomResponseSchema. centre, bbox et surface sont
# stockés (calculés au chargement).
AOM_FIELD_JSON_SQL = {
    "nom": "c.nom",
    "code": "c.siren",
    "nbCommunes": "c.nb_communes",
    "codesDepartements": _admin_codes_sql("dep"),
    "codesRegions": _admin_codes_sql("reg"),
    # Sans géométrie : surface null, contour / centre / bbox absents.
    "surface": "c.surface",
    "contour": geojson_column_sql("geometry_geojson"),
    "centre": geojson_column_sql("centre_geojson"),
    "bbox": geojson_column_sql("bbox_geojson"),
}
AOM_FIELD_COLUMNS = {
    "nbCommunes": ("nb_communes",),
    "codesDepartements": ("communes_code",),
    "codesRegions": ("communes_code",),
    "surface": ("surface",),
    "contour": ("geometry_geojson",),
    "centre": ("geometry_geojson", "centre_geojson"),
    "bbox": ("geometry_geojson", "bbox_geojson"),
}
AOM_NO_GEOMETRY_SQL = "COALESCE(json_valid(c.geometry_geojson), 0) = 0"


def aom_json_fields(fields: Optional[list[str]]) -> set[str]:
    """Champs de la réponse (après validation par resolve_aom_field_lists)."""
    if not fields:
        return set(AOM_DEFAULT_PROPERTIES)
    return {"nom", "code"} | set(fields)


def aom_json_columns(api_fields: set[str], *, geojson: bool = False) -> str:
    columns = ["siren", "nom"]
    wanted = [
        col
        for f in AOM_FIELD_JSON_SQL
        if f in api_fields
        for col in AOM_FIELD_COLUMNS.get(f, ())
    ]
    if geojson:
        wanted.append("geometry_geojson")
    for column in wanted:
        if column not in columns:
            columns.append(column)
    return ", ".join(columns)


def aom_json_select_sql(
    api_fields: set[str],
    *,
    score_sql: Optional[str] = None,
    geojson: bool = False,
) -> str:
    """Objet AOM en JSON ; si geojson, Feature dont la géométrie est le contour."""
    pairs = [(f, sql) for f, sql in AOM_FIELD_JSON_SQL.items() if f in api_fields]
    if score_sql is not None:
        pairs.insert(2, ("_score", score_sql))
    no_geometry = {key: AOM_NO_GEOMETRY_SQL for key in ("contour", "centre", "bbox")}
    properties_sql = json_object_sql(pairs, omit_when=no_geometry)
    if not geojson:
        return properties_sql
    return (
        f"json_object('type', 'Feature', 'properties', {properties_sql}, "
        f"'geometry', {AOM_FIELD_JSON_SQL['contour']})"
    )


def list_aom_entities(
    db: Session,
    *,
    nom: Optional[str] = None,
    fields: Optional[list[str]] = None,
    format: Optional[str] = None,
    geometry: Optional[str] = None,
    limit: Optional[int] = None,
    offset: int = 0,
) -> str:
    """
    Liste des AOM : JSON de la réponse (liste, même si format=geojson),
    construit par SQLite. Tri par nom ; recherche par nom : par score
    décroissant puis SIREN, avec _score.
    """
    nom_query = None
    if nom is not None:
        nom_query = normalize_string(nom)
        if not nom_query:
            return "[]"
    validate_aom_fields(fields)
    api_fields = aom_json_fields(fields)
    columns = aom_json_columns(api_fields)
    params: dict = {}
    if nom_query is None:
        query = (
            f"SELECT {aom_json_select_sql(api_fields)} "
            f"FROM (SELECT {columns} FROM aom) AS c ORDER BY c.nom"
        )
        if limit is not None or offset:
            # SQLite : LIMIT avant OFFSET, et OFFSET exige LIMIT (-1 = sans limite).
            query += " LIMIT :limit OFFSET :offset"
            params["limit"] = limit if limit is not None else -1
            params["offset"] = offset
        return json_array_text(db.execute(text(query), params).fetchall())
    where = " WHERE 1=1"
    candidates = db.execute(
        text(
            f"SELECT siren, nom_recherche FROM aom{where}"
            f"{nom_search_sql_clause(params, nom_query)} LIMIT :candidate_limit"
        ),
        {**params, "candidate_limit": NOM_SEARCH_CANDIDATE_LIMIT},
    ).fetchall()
    ranked = rank_by_nom(
        ((siren, nom_recherche, None, siren) for siren, nom_recherche in candidates),
        nom_query,
        limit=limit,
        offset=offset,
    )
    rows = ranked_json_rows(
        db,
        aom_json_select_sql(api_fields, score_sql=RANKED_SCORE_SQL),
        f"SELECT {columns} FROM aom{where}",
        "siren",
        ranked,
        {},
    )
    return json_array_text(rows)


def get_aom_entity_by_code(
    code: str,
    fields: Optional[list[str]],
    format: Literal["json", "geojson"],
    db: Session,
) -> str:
    """AOM par code : JSON (objet, ou Feature avec le contour si geojson)
    construit par SQLite."""
    validate_aom_fields(fields)
    api_fields = aom_json_fields(fields)
    geojson = format == "geojson"
    row = db.execute(
        text(
            f"SELECT {aom_json_select_sql(api_fields, geojson=geojson)} "
            f"FROM (SELECT {aom_json_columns(api_fields, geojson=geojson)} "
            "FROM aom WHERE siren = :code LIMIT 1) AS c"
        ),
        {"code": code},
    ).fetchone()
    if not row:
        raise HTTPException(
            status_code=404,
            detail=f"AOM avec le code {code} non trouvée",
        )
    return row[0]


def aom_exists(db: Session, code: str) -> bool:
    row = db.execute(
        text("SELECT 1 FROM aom WHERE siren = :code LIMIT 1"),
        {"code": code},
    ).fetchone()
    return row is not None


def get_aom_commune_codes(db: Session, code: str) -> list[str]:
    if not aom_exists(db, code):
        raise HTTPException(
            status_code=404,
            detail=f"AOM avec le code {code} non trouvée",
        )

    try:
        rows = db.execute(
            text("""
                SELECT DISTINCT commune_code
                FROM aom_commune
                WHERE siren_aom = :code
                  AND commune_code IS NOT NULL
                  AND TRIM(commune_code) != ''
                ORDER BY commune_code
            """),
            {"code": code},
        ).fetchall()
    except Exception:
        rows = []

    if rows:
        return [row[0] for row in rows]

    row = db.execute(
        text("SELECT communes_code FROM aom WHERE siren = :code LIMIT 1"),
        {"code": code},
    ).fetchone()
    return parse_communes_code(row[0] if row else None)


class Format(str, Enum):
    json = "json"
    geojson = "geojson"


class AomGeometry(str, Enum):
    centre = "centre"
    contour = "contour"
    bbox = "bbox"


AOM_LIST_PARAMS = {
    "nom": Query(None, description="Recherche par nom (partiel, normalisé)"),
    "fields": Query(
        None,
        description="Champs à inclure (centre, contour, bbox, surface, nbCommunes, codesDepartements, codesRegions)",
    ),
    "limit": Query(
        None,
        ge=1,
        le=1000,
        description="Nombre maximum de résultats (optionnel)",
    ),
    "format": Query(
        Format.json,
        description="Format de réponse attendu",
    ),
    "geometry": Query(
        AomGeometry.centre,
        description="Géométrie à utiliser pour la sortie géographique",
    ),
    "offset": Query(0, ge=0, description="Offset pour la pagination"),
}
