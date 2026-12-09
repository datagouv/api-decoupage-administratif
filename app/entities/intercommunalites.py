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
    json_array_text,
    json_object_sql,
    keep_known_fields,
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


def interco_field_json_sql() -> dict[str, str]:
    """
    Champ API → expression SQLite de sa valeur JSON (colonnes de la
    sous-requête « c »), dans l'ordre de EpciResponseSchema.
    """
    return {
        "nom": "c.nom",
        "code": "c.siren",
        "codesDepartements": _json_list_sql("departements_code"),
        "codesRegions": _json_list_sql("regions_code"),
        # Entier (INTEGER, build_data/7_load_into_spatialite.py).
        "population": "c.population",
        "type": "c.nature",
        "financement": "c.financement",
        # Valeurs nettoyées (trim), vides retirées.
        "membres_siren": (
            "CASE WHEN json_type(c.membres_siren) = 'array' THEN json(("
            "SELECT json_group_array(trim(j.value)) FROM json_each(c.membres_siren) AS j"
            " WHERE trim(COALESCE(j.value, '')) <> '')) ELSE json('[]') END"
        ),
        # Surface stockée, calculée au chargement (geometry_columns de
        # build_data/7_load_into_spatialite.py).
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


# 1 pour une intercommunalité d'une région d'outre-mer (01 à 06), sinon 0.
OUTRE_MER_SQL = (
    "EXISTS (SELECT 1 FROM json_each(interco.regions_code) "
    "WHERE value IN ('01', '02', '03', '04', '06'))"
)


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
) -> str:
    """
    Objet intercommunalité en JSON ; si geometry, Feature GeoJSON dont la
    géométrie est cette colonne (centre, bbox ou contour). Aucun champ géométrique dans les
    propriétés d'une Feature (GEOMETRY_FIELDS).
    """
    field_sql = interco_field_json_sql()
    pairs = [
        (field, sql)
        for field, sql in field_sql.items()
        if field in api_fields and (geometry is None or field not in GEOMETRY_FIELDS)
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


def interco_filter_sql(
    params: dict,
    *,
    natures: Optional[Sequence[str]] = None,
) -> str:
    clause = ""
    if natures:
        placeholders = []
        for i, nature in enumerate(natures):
            params[f"nature_{i}"] = nature
            placeholders.append(f":nature_{i}")
        clause += f" AND nature IN ({', '.join(placeholders)})"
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
    code_departement: Optional[str],
    code_region: Optional[str],
) -> str:
    """Filtres de list_interco_entities (WHERE ...)."""
    where = " WHERE 1=1" + interco_filter_sql(params, natures=natures)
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
    fields: Optional[list[str]] = None,
    code_departement: Optional[str] = None,
    code_region: Optional[str] = None,
    format: Optional[str] = None,
    geometry: Optional[str] = None,
    limit: Optional[int] = None,
    offset: int = 0,
    default_properties: Sequence[str] = INTERCO_DEFAULT_PROPERTIES,
    legacy_order: bool = False,
) -> str:
    """
    Liste des intercommunalités : JSON de la réponse, construit par SQLite
    (FeatureCollection si geojson, géométrie selon geometry). Tri par nom ;
    recherche par nom : par score décroissant puis SIREN, avec _score.
    """
    # Recherche par nom : 400 sans lettre, limit par défaut NOM_DEFAULT_LIMIT.
    nom_query = normalize_nom_query(nom)
    if nom_query is not None:
        limit = nom_search_limit(limit)
    fields = keep_known_fields(fields, INTERCO_API_TO_SQL)
    if fields is None or len(fields) == 0:
        fields = [INTERCO_SQL_TO_API[i] for i in default_properties]
    geojson_geometry = None
    if format is not None and format == "geojson":
        # Enum de la route → texte (il entre dans le SQL).
        geojson_geometry = enum_value(geometry) or "centre"
        if geojson_geometry not in fields:
            fields.append(geojson_geometry)

    params: dict = {}
    where = _interco_where(
        params,
        code=code,
        natures=natures,
        code_departement=code_departement,
        code_region=code_region,
    )
    api_fields = interco_json_fields(fields, default_properties)
    columns = interco_json_columns(api_fields, geojson_geometry)
    if nom_query is None:
        row_json_sql = interco_json_select_sql(api_fields, geometry=geojson_geometry)
        if legacy_order:
            # Ordre de l'API historique (/epcis) : métropole puis outre-mer,
            # chacun par code.
            columns += f", {OUTRE_MER_SQL} AS outre_mer"
            order_by = "c.outre_mer, c.siren"
        else:
            order_by = "c.nom"
        query = (
            f"SELECT {row_json_sql} "
            f"FROM (SELECT {columns} FROM interco{where}) AS c ORDER BY {order_by}"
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
    natures: Optional[list[str]] = None,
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
        natures=list(dict.fromkeys(natures)) if natures else None,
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
    default_properties: Sequence[str] = INTERCO_DEFAULT_PROPERTIES,
) -> str:
    """
    Intercommunalité par code, JSON construit par SQLite. En GeoJSON, la
    géométrie de la Feature est celle de geometry (centre par défaut, bbox ou
    contour) ; les propriétés sont celles de fields.
    """
    fields = keep_known_fields(fields, INTERCO_API_TO_SQL)
    geojson_geometry = None
    if format == "geojson":
        # Enum de la route → texte (il entre dans le SQL).
        geojson_geometry = enum_value(geometry) or "centre"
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
    row_json_sql = interco_json_select_sql(api_fields, geometry=geojson_geometry)
    row = db.execute(
        text(
            f"SELECT {row_json_sql} "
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
    "nom": Query(
        None,
        description=(
            "Recherche par nom (partiel, normalisé ; nom exact pour 1 ou 2 lettres)"
        ),
        max_length=NOM_MAX_LENGTH,
    ),
    "code": Query(
        None, description="Recherche par code SIREN", max_length=CODE_MAX_LENGTH
    ),
    "type": Query(
        None,
        description=(
            "Filtrer par nature juridique, une ou plusieurs valeurs séparées "
            "par des virgules (CC, CA, CU, METRO, SIVOM, etc.)"
        ),
        max_length=LIST_MAX_VALUES,
    ),
    "fields": Query(
        None,
        description="Champs à inclure (centre, contour, bbox, surface, population, type, financement, membres_siren, codesDepartements, codesRegions)",
        max_length=LIST_MAX_VALUES,
    ),
    "codeDepartement": Query(
        None,
        description="Filtrer par code département (ex: 75, 2A, 972)",
        max_length=CODE_MAX_LENGTH,
    ),
    "codeRegion": Query(
        None,
        description="Filtrer par code région",
        max_length=CODE_MAX_LENGTH,
    ),
    "limit": Query(
        None,
        ge=1,
        le=1000,
        description="Nombre maximum de résultats (sans limite par défaut, 50 avec nom)",
    ),
    "offset": Query(0, ge=0, description="Offset pour la pagination"),
}
