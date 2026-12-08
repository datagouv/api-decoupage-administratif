"""
Endpoints et logique métier pour les intercommunalités (table interco).
"""

from __future__ import annotations

import json
from enum import Enum
from typing import Literal, Optional, Sequence

from fastapi import HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.nom_search import NOM_SEARCH_CANDIDATE_LIMIT, nom_search_sql_clause
from app.normalize_string import normalize_string
from app.sql_json import (
    EMPTY_FEATURE_COLLECTION,
    RANKED_SCORE_SQL,
    geojson_column_sql,
    json_array_text,
    json_object_sql,
    rank_by_nom,
    ranked_json_rows,
)

INTERCO_DEFAULT_PROPERTIES = ("nom", "siren")
EPCI_DEFAULT_PROPERTIES = (
    "nom",
    "siren",
    "departements_code",
    "regions_code",
    "population",
)

INTERCO_API_TO_SQL = {
    "code": "siren",
    "nom": "nom",
    "type": "nature",
    "financement": "financement",
    "population": "population",
    "membres_siren": "membres_siren",
    "codesDepartements": "departements_code",
    "codesRegions": "regions_code",
    "contour": "geometry_geojson",
    "centre": "centre_geojson",
    "bbox": "bbox_geojson",
    "surface": "surface",
}
INTERCO_SQL_TO_API = {v: k for k, v in INTERCO_API_TO_SQL.items()}

# Géométries possibles en GeoJSON (paramètre geometry) → colonne.
INTERCO_GEOMETRY_COLUMNS = {
    "centre": "centre_geojson",
    "bbox": "bbox_geojson",
    "contour": "geometry_geojson",
}


def _json_list_sql(column: str) -> str:
    # Liste JSON stockée ; absente → [].
    return f"CASE WHEN c.{column} IS NULL THEN json('[]') ELSE json(c.{column}) END"


def interco_field_json_sql(geojson: bool = False) -> dict[str, str]:
    """
    Champ API → expression SQLite de sa valeur JSON (colonnes de la
    sous-requête « c »), dans l'ordre de EpciResponseSchema.
    population est stockée en texte : nombre réel en JSON (comme la
    validation Pydantic, champ float), texte tel quel dans les propriétés
    GeoJSON (dict non validé).
    """
    return {
        "nom": "c.nom",
        "code": "c.siren",
        "codesDepartements": _json_list_sql("departements_code"),
        "codesRegions": _json_list_sql("regions_code"),
        "population": "c.population" if geojson else "CAST(c.population AS REAL)",
        "type": "c.nature",
        "financement": "c.financement",
        # Valeurs nettoyées (trim), vides retirées.
        "membres_siren": (
            "CASE WHEN json_type(c.membres_siren) = 'array' THEN json(("
            "SELECT json_group_array(trim(j.value)) FROM json_each(c.membres_siren) AS j"
            " WHERE trim(COALESCE(j.value, '')) <> '')) ELSE json('[]') END"
        ),
        # Surface stockée (calculée au chargement, voir
        # build_data/7_load_into_spatialite.py --migrate-surface).
        "surface": "c.surface",
        "contour": geojson_column_sql("geometry_geojson"),
        "centre": geojson_column_sql("centre_geojson"),
        "bbox": geojson_column_sql("bbox_geojson"),
    }


def interco_json_fields(
    fields: Optional[list[str]],
    default_properties: Sequence[str],
) -> set[str]:
    """Champs de la réponse : par défaut default_properties ; sinon nom, code
    et les champs demandés."""
    if not fields:
        return {INTERCO_SQL_TO_API[column] for column in default_properties}
    return {"nom", "code"} | set(fields)


def interco_json_columns(api_fields: set[str], geometry: Optional[str] = None) -> str:
    """Colonnes de la sous-requête « c » pour ces champs (et la géométrie
    GeoJSON)."""
    columns = ["siren", "nom"]
    for field in interco_field_json_sql():
        column = INTERCO_API_TO_SQL[field]
        if field in api_fields and column not in columns:
            columns.append(column)
    if geometry is not None and INTERCO_GEOMETRY_COLUMNS[geometry] not in columns:
        columns.append(INTERCO_GEOMETRY_COLUMNS[geometry])
    return ", ".join(columns)


def interco_json_select_sql(
    api_fields: set[str],
    *,
    score_sql: Optional[str] = None,
    geometry: Optional[str] = None,
    geometry_in_properties: bool = True,
) -> str:
    """
    Objet intercommunalité en JSON ; si geometry, Feature GeoJSON dont la
    géométrie est cette colonne (centre, bbox ou contour). Dans une liste
    GeoJSON, la géométrie n'est pas répétée dans les propriétés
    (geometry_in_properties=False).
    """
    field_sql = interco_field_json_sql(geojson=geometry is not None)
    pairs = [
        (field, sql)
        for field, sql in field_sql.items()
        if field in api_fields and (geometry_in_properties or field != geometry)
    ]
    if score_sql is not None:
        pairs.insert(2, ("_score", score_sql))
    properties_sql = json_object_sql(pairs)
    if geometry is None:
        return properties_sql
    return (
        f"json_object('type', 'Feature', 'properties', {properties_sql}, "
        f"'geometry', {field_sql[geometry]})"
    )


def parse_communes_code(raw: Optional[str]) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(code).strip() for code in parsed if code and str(code).strip()]


def validate_interco_fields(
    fields: Optional[list[str]],
    *,
    entity_label: str = "intercommunalité",
) -> None:
    """400 si un champ demandé n'existe pas pour les intercommunalités."""
    for field in fields or []:
        if field not in INTERCO_API_TO_SQL:
            raise HTTPException(
                status_code=400,
                detail=f"Le champ '{field}' n'est pas reconnu pour les {entity_label}s.",
            )


def interco_filter_sql(
    params: dict,
    *,
    natures: Optional[Sequence[str]] = None,
    type_filter: Optional[str] = None,
) -> str:
    clause = ""
    if natures:
        quoted = ", ".join(f"'{nature}'" for nature in natures)
        clause += f" AND nature IN ({quoted})"
    if type_filter is not None:
        clause += " AND nature = :type_filter"
        params["type_filter"] = type_filter
    return clause


def interco_exists(
    db: Session,
    code: str,
    *,
    natures: Optional[Sequence[str]] = None,
) -> bool:
    params: dict = {"code": code}
    row = db.execute(
        text(
            "SELECT 1 FROM interco WHERE siren = :code"
            + interco_filter_sql(params, natures=natures)
            + " LIMIT 1",
        ),
        params,
    ).fetchone()
    return row is not None


def _interco_where(
    params: dict,
    *,
    code: Optional[str],
    natures: Optional[Sequence[str]],
    type_filter: Optional[str],
    code_departement: Optional[str],
    code_region: Optional[str],
) -> str:
    """Filtres de list_interco_entities (WHERE ...)."""
    where = " WHERE 1=1" + interco_filter_sql(
        params, natures=natures, type_filter=type_filter
    )
    if code is not None:
        where += " AND siren = :siren"
        params["siren"] = code
    if code_departement:
        where += " AND departements_code LIKE :code_departement"
        params["code_departement"] = f'''%"{code_departement.strip()}"%'''
    if code_region:
        where += " AND regions_code LIKE :code_region"
        params["code_region"] = f'''%"{code_region.strip()}"%'''
    return where


def list_interco_entities(
    db: Session,
    *,
    nom: Optional[str] = None,
    code: Optional[str] = None,
    natures: Optional[Sequence[str]] = None,
    type_filter: Optional[str] = None,
    fields: Optional[list[str]] = None,
    code_departement: Optional[str] = None,
    code_region: Optional[str] = None,
    format: Optional[str] = None,
    geometry: Optional[str] = None,
    limit: Optional[int] = None,
    offset: int = 0,
    entity_label: str = "intercommunalité",
    default_properties: Sequence[str] = INTERCO_DEFAULT_PROPERTIES,
) -> str:
    """
    Liste des intercommunalités : JSON de la réponse, construit par SQLite
    (FeatureCollection si geojson, géométrie selon geometry). Tri par nom ;
    recherche par nom : par score décroissant puis SIREN, avec _score.
    """
    nom_query = None
    if nom is not None:
        nom_query = normalize_string(nom)
        if not nom_query:
            return EMPTY_FEATURE_COLLECTION if format == "geojson" else "[]"
    if fields is None or len(fields) == 0:
        fields = [INTERCO_SQL_TO_API[i] for i in default_properties]
    geojson_geometry = None
    if format is not None and format == "geojson":
        geojson_geometry = geometry or "centre"
        if geojson_geometry not in fields:
            fields.append(geojson_geometry)
    # Géométrie inconnue comprise : 400 (champ non reconnu).
    validate_interco_fields(fields, entity_label=entity_label)

    params: dict = {}
    where = _interco_where(
        params,
        code=code,
        natures=natures,
        type_filter=type_filter,
        code_departement=code_departement,
        code_region=code_region,
    )
    api_fields = interco_json_fields(fields, default_properties)
    columns = interco_json_columns(api_fields, geojson_geometry)
    if nom_query is None:
        row_json_sql = interco_json_select_sql(
            api_fields, geometry=geojson_geometry, geometry_in_properties=False
        )
        query = (
            f"SELECT {row_json_sql} "
            f"FROM (SELECT {columns} FROM interco{where}) AS c ORDER BY c.nom"
        )
        if limit is not None or offset:
            # SQLite : LIMIT avant OFFSET, et OFFSET exige LIMIT (-1 = sans limite).
            query += " LIMIT :limit OFFSET :offset"
            params["limit"] = limit if limit is not None else -1
            params["offset"] = offset
        rows = db.execute(text(query), params).fetchall()
    else:
        where_nom = where + nom_search_sql_clause(params, nom_query)
        candidates = db.execute(
            text(
                f"SELECT siren, nom_recherche FROM interco{where_nom} "
                "LIMIT :candidate_limit"
            ),
            {**params, "candidate_limit": NOM_SEARCH_CANDIDATE_LIMIT},
        ).fetchall()
        ranked = rank_by_nom(
            (
                (siren, nom_recherche, None, siren)
                for siren, nom_recherche in candidates
            ),
            nom_query,
            limit=limit,
            offset=offset,
        )
        rows = ranked_json_rows(
            db,
            interco_json_select_sql(
                api_fields,
                score_sql=RANKED_SCORE_SQL,
                geometry=geojson_geometry,
                geometry_in_properties=False,
            ),
            f"SELECT {columns} FROM interco{where}",
            "siren",
            ranked,
            params,
        )
    items = json_array_text(rows)
    if geojson_geometry is not None:
        return '{"type":"FeatureCollection","features":' + items + "}"
    return items


def list_intercommunalite_entities(
    db: Session,
    *,
    nom: Optional[str] = None,
    type_filter: Optional[str] = None,
    fields: Optional[list[str]] = None,
    code_departement: Optional[str] = None,
    code_region: Optional[str] = None,
    format: Optional[str] = None,
    geometry: Optional[str] = None,
    limit: Optional[int] = None,
    offset: int = 0,
) -> str:
    return list_interco_entities(
        db,
        nom=nom,
        type_filter=type_filter,
        fields=fields,
        code_departement=code_departement,
        code_region=code_region,
        format=format,
        geometry=geometry,
        limit=limit,
        offset=offset,
    )


def get_interco_entity_by_code(
    code: str,
    fields: Optional[list[str]],
    format: Literal["json", "geojson"],
    db: Session,
    geometry: Optional[str] = None,
    *,
    natures: Optional[Sequence[str]] = None,
    not_found_detail: str,
    entity_label: str = "intercommunalité",
    default_properties: Sequence[str] = INTERCO_DEFAULT_PROPERTIES,
) -> str:
    """
    Intercommunalité par code, JSON construit par SQLite. En GeoJSON, la
    géométrie de la Feature est celle de geometry (centre par défaut, bbox ou
    contour) ; les propriétés sont celles de fields.
    """
    validate_interco_fields(fields, entity_label=entity_label)
    geojson_geometry = None
    if format == "geojson":
        geojson_geometry = geometry or "centre"
        if geojson_geometry not in INTERCO_GEOMETRY_COLUMNS:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Géométrie '{geojson_geometry}' non reconnue "
                    f"(valeurs possibles : {', '.join(INTERCO_GEOMETRY_COLUMNS)})."
                ),
            )
    api_fields = interco_json_fields(fields, default_properties)
    params: dict = {"code": code}
    nature_filter = interco_filter_sql(params, natures=natures)
    row = db.execute(
        text(
            f"SELECT {interco_json_select_sql(api_fields, geometry=geojson_geometry)} "
            f"FROM (SELECT {interco_json_columns(api_fields, geojson_geometry)} "
            f"FROM interco WHERE siren = :code{nature_filter} LIMIT 1) AS c"
        ),
        params,
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=not_found_detail)
    return row[0]


def get_groupement_commune_codes(db: Session, code: str) -> list[str]:
    """Communes liées au groupement via la table interco_commune (compétences OUI)."""
    if not interco_exists(db, code):
        raise HTTPException(
            status_code=404,
            detail=f"Groupement de collectivités territoriales avec le code {code} non trouvé",
        )

    try:
        rows = db.execute(
            text("""
                SELECT DISTINCT commune_code
                FROM interco_commune
                WHERE interco_siren = :code
                  AND commune_code IS NOT NULL
                  AND TRIM(commune_code) != ''
                ORDER BY commune_code
            """),
            {"code": code},
        ).fetchall()
    except Exception:
        rows = []

    return [row[0] for row in rows]


def get_intercommunalite_entity_by_code(
    code: str,
    fields: Optional[list[str]],
    format: Literal["json", "geojson"],
    db: Session,
    geometry: Optional[str],
) -> str:
    return get_interco_entity_by_code(
        code,
        fields,
        format,
        db,
        geometry,
        not_found_detail=f"Intercommunalité avec le code {code} non trouvée",
    )


class Format(str, Enum):
    json = "json"
    geojson = "geojson"


class IntercommunaliteGeometry(str, Enum):
    centre = "centre"
    contour = "contour"
    bbox = "bbox"


INTERCOMMUNALITE_LIST_PARAMS = {
    "nom": Query(None, description="Recherche par nom (partiel, normalisé)"),
    "code": Query(None, description="Recherche par code SIREN"),
    "type": Query(
        None,
        description="Filtrer par nature juridique (CC, CA, CU, METRO, SIVOM, etc.)",
    ),
    "fields": Query(
        None,
        description="Champs à inclure (centre, contour, bbox, surface, population, type, financement, membres_siren, codesDepartements, codesRegions)",
    ),
    "codeDepartement": Query(
        None,
        description="Filtrer par code département (ex: 75, 2A, 972)",
    ),
    "codeRegion": Query(
        None,
        description="Filtrer par code région",
    ),
    "format": Query(
        Format.json,
        description="Format de réponse attendu",
    ),
    "geometry": Query(
        IntercommunaliteGeometry.centre,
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
