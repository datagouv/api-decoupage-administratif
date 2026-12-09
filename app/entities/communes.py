"""Logique métier communes (COM) et communes associées/déléguées (COMA/COMD)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, List, Literal, Optional, Type

from fastapi import HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.entities.geometry import resolve_lat_lon_point
from app.input_limits import CODE_MAX_LENGTH, LIST_MAX_VALUES, NOM_MAX_LENGTH
from app.nom_search import (
    NOM_SEARCH_CANDIDATE_LIMIT,
    nom_match_score,
    nom_search_limit,
    nom_search_sql_clause,
    normalize_nom_query,
)
from app.sql_json import (
    EMPTY_FEATURE_COLLECTION,
    GEOMETRY_FIELDS,
    comma_list_sql,
    enum_value,
    geojson_column_sql,
    json_object_sql,
)

match_type_params_with_sql_dict = {
    "arrondissement-municipal": "ARM",
    "commune-actuelle": "COM",
}


# SpatiaLite (/communes et /communes_associees_deleguees ?lat=&lon=), étape
# KNN2 : rayon de recherche fixe en
# degrés (0,15° ≈ 10 à 16 km selon la latitude) et nombre de voisins. Sans
# expand : au-delà du rayon, l'étape 3 prend le relais (sinon KNN2 double son
# rayon jusqu'à la France et calcule des milliers de distances : 85 s pour 0,0).
# Le coût de KNN2 croît avec max_items (distance exacte à chaque polygone) :
# 8 voisins ≈ 15 ms, 64 ≈ 130 ms. Une COMD/COMA est incluse dans sa commune,
# donc la COM la plus proche figure toujours parmi les premiers voisins.
KNN2_RADIUS_DEG = 0.15
KNN2_MAX_ITEMS = 8
# Étape 3 : nombre de communes candidates (bbox les plus proches, lues dans
# l'index R*Tree) dont on calcule ensuite la distance exacte.
NEAREST_BBOX_CANDIDATES = 30


def locate_commune_row_spatialite(
    db: Session,
    list_properties: List[str],
    lon: float,
    lat: float,
    config: "CommunesEndpointConfig",
    *,
    nom_recherche: Optional[str] = None,
    code_postal: Optional[str] = None,
    code_departement: Optional[str] = None,
    region: Optional[str] = None,
):
    """
    Ligne (colonnes list_properties) de la commune au point, en SQL SpatiaLite :
    1. commune dont la géométrie contient le point (ST_Within, index spatial) ;
    2. sinon, si config.use_knn2, la plus proche à moins de KNN2_RADIUS_DEG
       (KNN2, distance géodésique en mètres) ;
    3. sinon (point lointain, ou filtres qui écartent tous les voisins KNN2) :
       parmi les communes filtrées, les NEAREST_BBOX_CANDIDATES bbox les plus
       proches (index R*Tree), puis la plus proche en distance géodésique.
    """
    params: dict = {"lon": lon, "lat": lat}
    filters = config.type_filter_sql(params)
    if nom_recherche is not None:
        filters += " AND nom_recherche LIKE :nom_recherche"
        params["nom_recherche"] = f"%{nom_recherche}%"
    if code_postal:
        filters += " AND (',' || codes_postaux || ',') LIKE :code_postal_pattern"
        params["code_postal_pattern"] = f"%,{code_postal.strip()},%"
    if code_departement:
        filters += commune_code_departement_sql(
            params, code_departement, enrich_from_parent=config.enrich_from_parent
        )
    if region:
        filters += commune_code_region_sql(
            params, region, enrich_from_parent=config.enrich_from_parent
        )
    columns = ", ".join(f"c.{column}" for column in list_properties)
    point = "MakePoint(:lon, :lat, 4326)"

    # 1. Contenu dans un polygone. MATERIALIZED : les candidats viennent d'abord
    #    de l'index spatial (R*Tree), puis sont joints à la vue (sinon SQLite
    #    parcourt toute la vue). Plusieurs polygones : le plus petit, comme
    #    l'ancien choix par aire.
    row = db.execute(
        text(f"""
            WITH s AS MATERIALIZED (
                SELECT rowid AS fid FROM SpatialIndex
                WHERE f_table_name = 'communes_geometries'
                  AND f_geometry_column = 'geom'
                  AND search_frame = {point}
            )
            SELECT {columns}
            FROM s JOIN communes AS c ON c.geom_rowid = s.fid
            WHERE ST_Within({point}, c.geom) = 1
              {filters}
            ORDER BY ST_Area(c.geom)
            LIMIT 1
        """),
        params,
    ).fetchone()
    if row is not None:
        return row

    if config.use_knn2:
        # 2. Plus proches voisins (KNN2). MATERIALIZED : KNN2 est évalué une
        #    seule fois, puis joint à la vue. L'ordre des contraintes KNN2
        #    compte : f_geometry_column juste après f_table_name, sinon KNN2
        #    ne renvoie rien.
        params["radius"] = KNN2_RADIUS_DEG
        params["max_items"] = KNN2_MAX_ITEMS
        row = db.execute(
            text(f"""
                WITH k AS MATERIALIZED (
                    SELECT fid, distance_m FROM KNN2
                    WHERE f_table_name = 'communes_geometries'
                      AND f_geometry_column = 'geom'
                      AND ref_geometry = {point}
                      AND radius = :radius
                      AND max_items = :max_items
                      AND expand = 0
                )
                SELECT {columns}
                FROM k JOIN communes AS c ON c.geom_rowid = k.fid
                WHERE 1 = 1 {filters}
                ORDER BY k.distance_m, ST_Area(c.geom)
                LIMIT 1
            """),
            params,
        ).fetchone()
        if row is not None:
            return row

    # 3. Point lointain ou filtres restrictifs. Distance approchée aux bbox
    #    (degrés, longitude × cos(latitude)), lues dans l'index R*Tree sans
    #    lire les géométries ; puis distance exacte pour ces seuls candidats.
    params["candidates"] = NEAREST_BBOX_CANDIDATES
    dx = "(max(r.xmin - :lon, 0, :lon - r.xmax) * cos(radians(:lat)))"
    dy = "max(r.ymin - :lat, 0, :lat - r.ymax)"
    return db.execute(
        text(f"""
            WITH cand AS MATERIALIZED (
                SELECT c.geom_rowid AS fid
                FROM communes AS c
                JOIN idx_communes_geometries_geom AS r ON r.pkid = c.geom_rowid
                WHERE 1 = 1 {filters}
                ORDER BY {dx} * {dx} + {dy} * {dy}
                LIMIT :candidates
            )
            SELECT {columns}
            FROM cand JOIN communes AS c ON c.geom_rowid = cand.fid
            ORDER BY ST_Distance(c.geom, {point}, 1), ST_Area(c.geom)
            LIMIT 1
        """),
        params,
    ).fetchone()


def locate_commune_at_point(
    db: Session,
    lon: float,
    lat: float,
    fields: Optional[list[CommuneFieldType]],
    config: "CommunesEndpointConfig",
    *,
    nom_recherche: Optional[str] = None,
    code_postal: Optional[str] = None,
    code_departement: Optional[str] = None,
    region: Optional[str] = None,
    format: Optional[str] = None,
    geometry: Optional[str] = None,
) -> str:
    """
    Commune au point, ou la plus proche (SQL SpatiaLite, voir
    locate_commune_row_spatialite). La vue communes doit avoir la colonne geom.
    Renvoie le JSON de la réponse construit par SQLite : liste d'un objet, ou
    FeatureCollection d'une Feature.
    """
    if format is not None and format == "geojson":
        if geometry is None:
            geometry = "centre"  # Can be contour, mairie, bbox or centre if defined
        checkType: Type[CommuneFieldType]
        if config.label == "commune":
            checkType = CommuneField
        else:
            checkType = CommuneAssocieeDelegueeField
        if getattr(checkType, geometry) not in fields:
            fields.append(checkType(dict_apigeo[geometry]))
    list_properties, requested_fields, _ = resolve_commune_field_lists(fields, config)

    # Localisation sur des colonnes légères, puis JSON construit par SQLite.
    located = locate_commune_row_spatialite(
        db,
        ["code_insee", "type_commune"],
        lon,
        lat,
        config,
        nom_recherche=nom_recherche,
        code_postal=code_postal,
        code_departement=code_departement,
        region=region,
    )
    if located is None:
        raise HTTPException(status_code=404, detail=config.not_found_point)
    geojson_geometry = (
        getattr(geometry, "value", geometry) if format == "geojson" else None
    )
    content = commune_json_one(
        db,
        list_properties,
        requested_fields,
        " WHERE code_insee = :code AND type_commune = :type_commune",
        {"code": located[0], "type_commune": located[1]},
        config=config,
        geojson_geometry=geojson_geometry,
        # Ici, repli mairie → centre quel que soit fields.
        mairie_fallback=True,
    )
    if content is None:
        raise HTTPException(status_code=404, detail=config.not_found_point)
    if format == "geojson":
        return '{"type":"FeatureCollection","features":[' + content + "]}"
    return "[" + content + "]"


dict_apigeo = {
    "code": "code_insee",
    "nom": "nom",
    "codeDepartement": "code_departement",
    "codeRegion": "code_region",
    "siren": "siren",
    "codeEpci": "siren_interco",
    "epci": "nom_interco",
    "codesPostaux": "codes_postaux",
    "population": "population",
    "contour": "geometry_geojson",
    "centre": "centre_geojson",
    "bbox": "bbox_geojson",
    "mairie": "mairie_geojson",
    "chefLieu": "commune_parente",
    "type": "type_commune",
    "anciensCodes": "anciens_codes",
    "surface": "surface",
    "associees": "associees",
    "deleguees": "deleguees",
    "zone": "zone",
}

dict_apigeo_reverse = {v: k for k, v in dict_apigeo.items()}

COMMUNE_MINIMAL_PROPERTIES = [
    "nom",
    "code_insee",
    "code_departement",
    "code_region",
    "siren",
    "siren_interco",
    "codes_postaux",
]
COMMUNE_TYPE_COM = "COM"
COMMUNE_TYPES_ASSOCIEE_DELEGUEE = ("COMA", "COMD")

COMMUNE_TYPE_API_LABEL = {
    "COMD": "commune-deleguee",
    "COMA": "commune-associee",
}

COMMUNE_ASSOCIEE_FORBIDDEN_FIELDS = frozenset(
    {"siren", "population", "codesPostaux", "zone"},
)

COMMUNE_INTERCO_COMPETENCES_FIELD = "competences"
COMMUNE_AOM_FIELD = "aom"
# fields= des communes (type COM) absents de CommuneField : intercommunalites
# partout, aom sur /communes/{code}, competences sur les communes d'un
# groupement (voir resolve_commune_field_lists).
COMMUNE_EXTRA_FIELDS = (
    "intercommunalites",
    COMMUNE_INTERCO_COMPETENCES_FIELD,
    COMMUNE_AOM_FIELD,
)


@dataclass(frozen=True)
class CommunesEndpointConfig:
    """Configuration partagée pour /communes et /communes_associees_deleguees."""

    label: str
    default_properties: tuple[str, ...]
    forbidden_fields: frozenset[str]
    type_filter_sql: Callable[[dict], str]
    not_found_code: str
    not_found_point: str
    not_found_search: str
    enrich_from_parent: bool = False
    map_type_label: bool = False
    # Étape KNN2 de locate_commune_row_spatialite. KNN2 parcourt toutes les
    # géométries : les COM couvrent tout le territoire, donc pour COMA/COMD
    # les 8 voisins sont presque toujours des COM écartées par le filtre
    # (~300 ms pour rien) ; on passe alors directement à l'étape 3.
    use_knn2: bool = True
    # Ordre des listes (colonnes de la sous-requête « c »).
    list_order_by: tuple[str, ...] = ("code_insee",)


def commune_type_com_sql(params: dict) -> str:
    """Filtre : communes de type COM uniquement."""
    params["type_commune"] = COMMUNE_TYPE_COM
    return " AND type_commune = :type_commune"


def commune_type_coma_comd_sql(params: dict) -> str:
    """Filtre : communes associées (COMA) et déléguées (COMD)."""
    return " AND type_commune IN ('COMA', 'COMD')"


COMMUNES_CONFIG = CommunesEndpointConfig(
    label="commune",
    default_properties=(
        "nom",
        "code_insee",
        "code_departement",
        "siren",
        "siren_interco",
        "code_region",
        "codes_postaux",
        "population",
    ),
    forbidden_fields=frozenset(),
    type_filter_sql=commune_type_com_sql,
    not_found_code="Commune avec le code {code} non trouvée",
    not_found_point="Aucune commune trouvée pour ces coordonnées",
    not_found_search="Aucune commune trouvée pour ces critères",
)


COMMUNES_ASSOCIEES_CONFIG = CommunesEndpointConfig(
    label="commune associée ou déléguée",
    default_properties=(
        "nom",
        "code_insee",
        "code_departement",
        "siren_interco",
        "code_region",
        "commune_parente",
        "type_commune",
    ),
    forbidden_fields=COMMUNE_ASSOCIEE_FORBIDDEN_FIELDS,
    type_filter_sql=commune_type_coma_comd_sql,
    not_found_code="Commune associée ou déléguée avec le code {code} non trouvée",
    not_found_point="Aucune commune associée ou déléguée trouvée pour ces coordonnées",
    not_found_search="Aucune commune associée ou déléguée trouvée pour ces critères",
    enrich_from_parent=True,
    map_type_label=True,
    use_knn2=False,
    # Comme l'API historique : associées (COMA) puis déléguées (COMD), chacune
    # par code. type_commune est toujours dans « c » (map_type_label).
    list_order_by=("type_commune", "code_insee"),
)


def resolve_code_departement_filter(code_departement: Optional[str]) -> Optional[str]:
    """Code département à partir de codeDepartement (alias)."""
    value = (code_departement or "").strip()
    return value or None


def commune_code_departement_sql(
    params: dict,
    code_departement: str,
    *,
    enrich_from_parent: bool = False,
) -> str:
    """Filtre département ; COMA/COMD : via commune_parente → COM (IN, pas EXISTS corrélé)."""
    params["code_departement"] = code_departement
    if not enrich_from_parent:
        return " AND code_departement = :code_departement"
    params["type_commune_parent"] = COMMUNE_TYPE_COM
    # COMA/COMD : dep vide sur l'enfant ; IN évite un EXISTS lent sur la vue communes
    return """
        AND commune_parente IN (
            SELECT code_insee FROM communes
            WHERE type_commune = :type_commune_parent
              AND code_departement = :code_departement
        )
    """


def commune_code_region_sql(
    params: dict,
    code_region: str,
    *,
    enrich_from_parent: bool = False,
) -> str:
    """Filtre région ; COMA/COMD : via commune_parente → COM (IN, pas EXISTS corrélé)."""
    params["region"] = code_region
    if not enrich_from_parent:
        return " AND code_region = :region"
    params.setdefault("type_commune_parent", COMMUNE_TYPE_COM)
    return """
        AND commune_parente IN (
            SELECT code_insee FROM communes
            WHERE type_commune = :type_commune_parent
              AND code_region = :region
        )
    """


def resolve_commune_field_lists(
    fields: Optional[list[CommuneFieldType]],
    config: CommunesEndpointConfig = COMMUNES_CONFIG,
    *,
    allow_interco_competences: bool = False,
    allow_aom: bool = False,
):
    """Build SQL columns and requested API fields from ?fields=."""
    if fields:
        # Comme l'API historique : un champ que l'endpoint ne propose pas est
        # ignoré (competences : /epcis/{code}/communes et
        # /groupement_collectivites_territoriales/{code}/communes ; aom :
        # /communes/{code} ; forbidden_fields ; intercommunalites sans siren).
        requested_fields = [
            field
            for field in fields
            if not (
                (
                    field == COMMUNE_INTERCO_COMPETENCES_FIELD
                    and not allow_interco_competences
                )
                or (field == COMMUNE_AOM_FIELD and not allow_aom)
                or field in config.forbidden_fields
                or (field == "intercommunalites" and "siren" in config.forbidden_fields)
            )
        ] or [CommuneField.nom, CommuneField.code]
    else:
        requested_fields = []

    if not fields:
        return list(config.default_properties), [], False

    list_properties = COMMUNE_MINIMAL_PROPERTIES.copy()
    for field in requested_fields:
        if field in dict_apigeo and dict_apigeo[field] not in list_properties:
            list_properties.append(dict_apigeo[field])

    if (
        "departement" in requested_fields or "codeDepartement" in requested_fields
    ) and "code_departement" not in list_properties:
        list_properties.append("code_departement")
    if (
        "region" in requested_fields or "codeRegion" in requested_fields
    ) and "code_region" not in list_properties:
        list_properties.append("code_region")
    if "epci" in requested_fields or "codeEpci" in requested_fields:
        if "siren_interco" not in list_properties:
            list_properties.append("siren_interco")
        if "nom_interco" not in list_properties:
            list_properties.append("nom_interco")
    if (
        "intercommunalites" in requested_fields
        and "siren" not in config.forbidden_fields
        and "siren" not in list_properties
    ):
        list_properties.append("siren")
    return list_properties, requested_fields, True


def load_anciens_codes(db) -> dict:
    rows = db.execute(
        text("SELECT ancien_code, code FROM communes_anciens_codes")
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def get_commune_entity_by_code(
    code: str,
    fields: Optional[list[CommuneFieldType]],
    format: Literal["json", "geojson"],
    geometry: Optional[str],
    db: Session,
    config: CommunesEndpointConfig,
    *,
    allow_aom: bool = False,
) -> str:
    """
    Commune par code : JSON de la réponse construit par SQLite (objet, ou
    Feature si geojson).
    """
    list_properties, requested_fields, _ = resolve_commune_field_lists(
        fields,
        config,
        allow_aom=allow_aom,
    )
    if not requested_fields:
        # Sans fields : les propriétés par défaut (default_properties).
        requested_fields = [
            dict_apigeo_reverse[column] for column in config.default_properties
        ]
    geojson_geometry = None
    if format == "geojson":
        # Valeur validée par la route (CommuneGeometry ou
        # CommuneAssocieeDelegueeGeometry : 422 sinon).
        geojson_geometry = enum_value(geometry) or "centre"
    sql_params: dict = {"code": code}
    if config.label == "commune":
        type_filter = " AND type_commune IN ('COM', 'ARM')"
    else:
        type_filter = config.type_filter_sql(sql_params)
    content = commune_json_one(
        db,
        list_properties,
        requested_fields,
        f" WHERE code_insee = :code{type_filter}",
        sql_params,
        config=config,
        geojson_geometry=geojson_geometry,
    )
    if content is None:
        raise HTTPException(
            status_code=404,
            detail=config.not_found_code.format(code=code),
        )
    return content


def _aom_lookup_sql(where: str) -> str:
    return (
        "(SELECT json_object('code', ac.siren_aom, 'nom', a.nom) "
        "FROM aom_commune AS ac LEFT JOIN aom_metadata AS a ON a.siren = ac.siren_aom "
        f"WHERE {where} ORDER BY ac.siren_aom LIMIT 1)"
    )


# AOM de la commune {code, nom} : par code INSEE, sinon par SIREN de la
# commune.
COMMUNE_AOM_SQL = (
    "json(COALESCE("
    + _aom_lookup_sql(
        "ac.commune_code = c.code_insee AND COALESCE(c.code_insee, '') <> ''"
    )
    + ", "
    + _aom_lookup_sql("ac.siren_commune = c.siren AND COALESCE(c.siren, '') <> ''")
    + "))"
)
# Groupements dont la commune est membre (par SIREN de la commune), triés par
# nature puis nom, chacun avec ses compétences pour cette commune (triées).
COMMUNE_INTERCOMMUNALITES_SQL = (
    "json((SELECT json_group_array(json_object("
    "'siren', a.interco_siren, 'nom', a.interco_nom, "
    "'nature', a.interco_nature, 'categorie', a.membre_categorie, "
    "'competences', json((SELECT json_group_array(ic.competence ORDER BY ic.competence) "
    "FROM interco_commune AS ic WHERE ic.commune_siren = a.commune_siren "
    "AND ic.interco_siren = a.interco_siren))) "
    "ORDER BY a.interco_nature, a.interco_nom) "
    "FROM commune_interco_associations AS a WHERE a.commune_siren = c.siren))"
)
# Compétences du groupement :competences_interco pour la commune (triées).
COMMUNE_COMPETENCES_SQL = (
    "json((SELECT json_group_array(ic.competence ORDER BY ic.competence) "
    "FROM interco_commune AS ic WHERE ic.interco_siren = :competences_interco "
    "AND ic.commune_code = c.code_insee AND COALESCE(ic.competence, '') <> ''))"
)

# Champ API → expression SQLite qui donne sa valeur JSON, à partir des colonnes
# de la sous-requête « c » de list_commune_entities. L'ordre est celui de
# CommuneResponseSchema (ordre de sortie de FastAPI avec response_model).
COMMUNE_FIELD_JSON_SQL: dict[str, str] = {
    "nom": "c.nom",
    "code": "c.code_insee",
    "associees": "json(c.associees)",
    "deleguees": "json(c.deleguees)",
    "codeDepartement": "c.code_departement",
    # code_departement et code_region ne sont jamais vides dans la base :
    # l'objet est donc toujours présent quand il est demandé.
    "departement": (
        "json_object('code', c.code_departement, 'nom', "
        "(SELECT libelle FROM departements_metadata WHERE dep = c.code_departement))"
    ),
    "siren": "c.siren",
    "codeEpci": "c.siren_interco",
    "epci": (
        "CASE WHEN COALESCE(c.siren_interco, '') <> '' "
        "OR COALESCE(c.nom_interco, '') <> '' "
        "THEN json_object('code', c.siren_interco, 'nom', c.nom_interco) "
        "ELSE c.nom_interco END"
    ),
    # Seulement sur /communes/{code} (allow_aom) ; absent si aucune AOM.
    "aom": COMMUNE_AOM_SQL,
    "codeRegion": "c.code_region",
    "region": (
        "json_object('code', c.code_region, 'nom', "
        "(SELECT libelle FROM regions_metadata WHERE reg = c.code_region))"
    ),
    "codesPostaux": comma_list_sql("codes_postaux"),
    "population": "c.population",
    "surface": "c.surface",
    "anciensCodes": comma_list_sql("anciens_codes"),
    "zone": "c.zone",
    "contour": geojson_column_sql("geometry_geojson"),
    "centre": geojson_column_sql("centre_geojson"),
    "bbox": geojson_column_sql("bbox_geojson"),
    "mairie": geojson_column_sql("mairie_geojson"),
    "intercommunalites": COMMUNE_INTERCOMMUNALITES_SQL,
    # Seulement sur les communes d'un groupement (interco_code) : paramètre
    # :competences_interco.
    "competences": COMMUNE_COMPETENCES_SQL,
}
# Clé retirée de l'objet quand la condition est vraie (comme un champ non
# renseigné).
COMMUNE_OMIT_WHEN_SQL = {"aom": f"{COMMUNE_AOM_SQL} IS NULL"}


def _from_parent_sql(child_column: str, parent_column: str) -> str:
    # Valeur vide sur la ligne COMA/COMD →
    # celle de la commune parente COM (jointure « p », voir
    # COMMUNE_PARENT_JOIN_SQL).
    return (
        f"CASE WHEN COALESCE(c.{child_column}, '') = '' AND p.com IS NOT NULL "
        f"THEN p.{parent_column} ELSE c.{child_column} END"
    )


# Commune parente (type COM) d'une COMA/COMD, sauf si chefLieu est le code de
# la ligne elle-même.
COMMUNE_PARENT_JOIN_SQL = (
    " LEFT JOIN communes_metadata AS p ON p.com = c.commune_parente"
    f" AND p.typecom = '{COMMUNE_TYPE_COM}' AND c.commune_parente <> c.code_insee"
)

_ASSOCIEE_DEP_SQL = _from_parent_sql("code_departement", "dep")
_ASSOCIEE_REG_SQL = _from_parent_sql("code_region", "reg")
_ASSOCIEE_EPCI_CODE_SQL = _from_parent_sql("siren_interco", "siren_interco")
_ASSOCIEE_EPCI_NOM_SQL = (
    "CASE WHEN COALESCE(c.nom_interco, '') = '' "
    "AND COALESCE(p.nom_interco, '') <> '' THEN p.nom_interco ELSE c.nom_interco END"
)
_ASSOCIEE_TYPE_SQL = (
    "CASE c.type_commune "
    + " ".join(
        f"WHEN '{raw}' THEN '{label}'" for raw, label in COMMUNE_TYPE_API_LABEL.items()
    )
    + " ELSE c.type_commune END"
)

# /communes_associees_deleguees : comme COMMUNE_FIELD_JSON_SQL, dans l'ordre de
# CommuneAssocieeDelegueeResponseSchema, avec chefLieu, le type en libellé
# (map_type_label) et département, région et EPCI repris de la commune parente
# s'ils manquent (enrich_from_parent).
COMMUNE_ASSOCIEE_FIELD_JSON_SQL: dict[str, str] = {
    "nom": "c.nom",
    "code": "c.code_insee",
    "chefLieu": "c.commune_parente",
    "type": _ASSOCIEE_TYPE_SQL,
    "codeDepartement": _ASSOCIEE_DEP_SQL,
    "departement": (
        f"json_object('code', {_ASSOCIEE_DEP_SQL}, 'nom', "
        "(SELECT libelle FROM departements_metadata "
        f"WHERE dep = {_ASSOCIEE_DEP_SQL}))"
    ),
    "codeEpci": _ASSOCIEE_EPCI_CODE_SQL,
    "epci": (
        f"CASE WHEN COALESCE({_ASSOCIEE_EPCI_CODE_SQL}, '') <> '' "
        f"OR COALESCE({_ASSOCIEE_EPCI_NOM_SQL}, '') <> '' "
        f"THEN json_object('code', {_ASSOCIEE_EPCI_CODE_SQL}, "
        f"'nom', {_ASSOCIEE_EPCI_NOM_SQL}) "
        f"ELSE {_ASSOCIEE_EPCI_NOM_SQL} END"
    ),
    "codeRegion": _ASSOCIEE_REG_SQL,
    "region": (
        f"json_object('code', {_ASSOCIEE_REG_SQL}, 'nom', "
        f"(SELECT libelle FROM regions_metadata WHERE reg = {_ASSOCIEE_REG_SQL}))"
    ),
    "surface": "c.surface",
    "contour": geojson_column_sql("geometry_geojson"),
    "centre": geojson_column_sql("centre_geojson"),
    "bbox": geojson_column_sql("bbox_geojson"),
}


def commune_json_join_sql(config: "CommunesEndpointConfig") -> str:
    """Jointure à ajouter après la sous-requête « c » (commune parente)."""
    return COMMUNE_PARENT_JOIN_SQL if config.enrich_from_parent else ""


def commune_json_columns(
    columns: List[str],
    config: "CommunesEndpointConfig",
) -> List[str]:
    """Colonnes de la sous-requête « c » : celles demandées, plus celles que
    lisent les expressions de commune_json_select_sql pour cet endpoint."""
    columns = list(columns)
    if config.enrich_from_parent or config.map_type_label:
        for column in ("code_insee", "commune_parente", "type_commune"):
            if column not in columns:
                columns.append(column)
    return columns


def commune_json_one(
    db: Session,
    list_properties: List[str],
    requested_fields: List[Any],
    where: str,
    params: dict,
    *,
    config: "CommunesEndpointConfig",
    geojson_geometry: Optional[str] = None,
    mairie_fallback: Optional[bool] = None,
) -> Optional[str]:
    """
    JSON (objet commune, ou Feature si geojson_geometry) de la première ligne
    de la vue communes qui vérifie where (« WHERE ... »), construit par SQLite.
    None si aucune ligne.
    """
    requested = {getattr(field, "value", field) for field in requested_fields}
    if mairie_fallback is None:
        mairie_fallback = "contour" in requested
    columns = commune_json_columns(list_properties, config)
    for field, column in (
        ("contour", "geometry_geojson"),
        ("mairie", "mairie_geojson"),
    ):
        if (field in requested or field == geojson_geometry) and column not in columns:
            columns.append(column)
    if geojson_geometry is not None:
        column = dict_apigeo[geojson_geometry]
        if column not in columns:
            columns.append(column)
    if mairie_fallback and "mairie_geojson" in columns:
        for column in ("geometry_geojson", "centre_geojson"):
            if column not in columns:
                columns.append(column)
    row_json_sql = commune_json_select_sql(
        requested_fields,
        geojson_geometry,
        mairie_fallback=mairie_fallback,
        config=config,
    )
    row = db.execute(
        text(
            f"SELECT {row_json_sql} FROM "
            f"(SELECT {', '.join(columns)} FROM communes {where} LIMIT 1) AS c"
            f"{commune_json_join_sql(config)}"
        ),
        params,
    ).fetchone()
    return row[0] if row else None


def commune_json_select_sql(
    requested_fields: List[Any],
    geojson_geometry: Optional[str] = None,
    score_sql: Optional[str] = None,
    mairie_fallback: Optional[bool] = None,
    config: "CommunesEndpointConfig" = COMMUNES_CONFIG,
) -> str:
    """
    Expression SQLite qui construit, pour chaque ligne de la sous-requête « c »,
    l'objet commune en JSON (ou la Feature GeoJSON si geojson_geometry est
    donné).
    score_sql : expression JSON du champ _score (recherche par nom), placé
    après nom et code comme dans CommuneResponseSchema.
    mairie_fallback : mairie absente → centre (défaut : si contour est
    demandé). La sous-requête « c » doit alors avoir centre_geojson.
    config : avec enrich_from_parent (COMA/COMD), champs de
    COMMUNE_ASSOCIEE_FIELD_JSON_SQL ; la requête doit alors ajouter
    commune_json_join_sql(config) après « c ».
    """
    requested = {getattr(field, "value", field) for field in requested_fields}
    if mairie_fallback is None:
        mairie_fallback = "contour" in requested
    field_sql = dict(
        COMMUNE_ASSOCIEE_FIELD_JSON_SQL
        if config.enrich_from_parent
        else COMMUNE_FIELD_JSON_SQL
    )
    if mairie_fallback and "mairie" in field_sql:
        # Mairie absente → centre (pas de champ mairie pour COMA / COMD).
        field_sql["mairie"] = (
            "CASE WHEN json_valid(c.geometry_geojson) "
            f"THEN COALESCE({field_sql['mairie']}, {field_sql['centre']}) "
            f"ELSE {field_sql['mairie']} END"
        )

    pairs = [
        (field, sql)
        for field, sql in field_sql.items()
        if (field in ("nom", "code") or field in requested)
        and (geojson_geometry is None or field not in GEOMETRY_FIELDS)
    ]
    if score_sql is not None:
        pairs.insert(2, ("_score", score_sql))
    properties_sql = json_object_sql(pairs, omit_when=COMMUNE_OMIT_WHEN_SQL)
    if geojson_geometry is None:
        return properties_sql
    return (
        f"json_object('type', 'Feature', 'properties', {properties_sql}, "
        f"'geometry', {field_sql[geojson_geometry]})"
    )


def commune_nom_search_json_rows(
    db: Session,
    list_properties: List[str],
    requested_fields: List[Any],
    geojson_geometry: Optional[str],
    where: str,
    where_nom: str,
    params: dict,
    nom_recherche: str,
    *,
    config: "CommunesEndpointConfig",
    boost_population: bool,
    limit: Optional[int],
    offset: int,
) -> list:
    """
    Recherche par nom, JSON construit par SQLite. Python ne fait que le score
    (nom_match_score), le tri et la pagination, sur des colonnes légères ;
    SQLite construit ensuite les objets des seules communes retenues, avec
    _score, dans l'ordre du classement (score décroissant puis nom).
    """
    candidates = db.execute(
        text(
            "SELECT code_insee, type_commune, nom, nom_recherche, population "
            f"FROM communes{where_nom} LIMIT :candidate_limit"
        ),
        {**params, "candidate_limit": NOM_SEARCH_CANDIDATE_LIMIT},
    ).fetchall()

    scored = []
    for code_insee, type_commune, nom, candidate, population in candidates:
        score = nom_match_score(
            nom_recherche,
            candidate or "",
            population,
            boost_population=boost_population,
        )
        if score > 0:
            scored.append((score, nom, code_insee, type_commune))
    # Tri stable : score décroissant puis nom.
    scored.sort(key=lambda item: (-item[0], item[1]))
    if limit is not None:
        scored = scored[offset : offset + limit]
    elif offset:
        scored = scored[offset:]
    if not scored:
        return []

    # Classement passé en un seul paramètre JSON : [[code, type, score], ...].
    # (code, type) identifie la ligne (un code COMD peut être celui d'une COM).
    ranked = json.dumps([[code, typ, score] for score, _, code, typ in scored])
    columns = commune_json_columns(list_properties, config)
    if "type_commune" not in columns:
        columns.append("type_commune")
    row_json_sql = commune_json_select_sql(
        requested_fields,
        geojson_geometry,
        score_sql="json(r.value -> 2)",
        config=config,
    )
    return db.execute(
        text(f"""
            SELECT {row_json_sql}
            FROM json_each(:ranked) AS r
            JOIN (
                SELECT {", ".join(columns)} FROM communes{where}
                  AND code_insee IN (SELECT value ->> 0 FROM json_each(:ranked))
            ) AS c
              ON c.code_insee = r.value ->> 0 AND c.type_commune = r.value ->> 1
            {commune_json_join_sql(config)}
            ORDER BY r.key
        """),
        {**params, "ranked": ranked},
    ).fetchall()


def list_commune_entities(
    db: Session,
    config: CommunesEndpointConfig,
    *,
    nom: Optional[str] = None,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    code_postal: Optional[str] = None,
    code_departement: Optional[str] = None,
    region: Optional[str] = None,
    code: Optional[str] = None,
    siren: Optional[str] = None,
    code_epci: Optional[str] = None,
    code_parent: Optional[str] = None,
    ancien_code: Optional[str] = None,
    fields: Optional[list[CommuneFieldType]] = None,
    boost: Optional[str] = None,
    limit: Optional[int] = None,
    zone: Optional[list[str]] = None,
    offset: int = 0,
    format: Optional[str] = None,
    geometry: Optional[str] = None,
    type: Optional[
        list[Literal["arrondissement-municipal", "commune-actuelle"]]
    ] = None,
    commune_codes: Optional[list[str]] = None,
    interco_code: Optional[str] = None,
) -> str:
    """
    Liste des communes : JSON de la réponse construit par SQLite (liste, ou
    FeatureCollection si geojson). Avec lat/lon : la commune au point.
    """
    checkType: Type[CommuneFieldType]
    if config.label == "commune":
        checkType = CommuneField
    else:
        checkType = CommuneAssocieeDelegueeField
    if fields is None or len(fields) == 0:
        fields = [checkType(dict_apigeo_reverse[i]) for i in config.default_properties]
    if format is not None and format == "geojson":
        if geometry is None:
            geometry = "centre"  # Can be contour, mairie, bbox or centre if defined
        if getattr(checkType, geometry) not in fields:
            fields.append(getattr(checkType, geometry))

    # Recherche par nom : 400 sans lettre, limit par défaut NOM_DEFAULT_LIMIT.
    nom_recherche = normalize_nom_query(nom)
    if nom_recherche is not None:
        limit = nom_search_limit(limit)

    point = resolve_lat_lon_point(lat, lon)
    if point:
        lon_f, lat_f = point
        return locate_commune_at_point(
            db,
            lon_f,
            lat_f,
            fields,
            config,
            nom_recherche=nom_recherche,
            code_postal=code_postal,
            code_departement=code_departement,
            region=region,
            format=format,
            geometry=geometry,
        )

    boost_population = boost == "population"
    if boost and boost != "population":
        raise HTTPException(
            status_code=400,
            detail="Valeur de boost non supportée. Utilisez boost=population.",
        )

    list_properties, requested_fields, _ = resolve_commune_field_lists(
        fields,
        config,
        allow_interco_competences=interco_code is not None,
    )
    if (
        "geometry_geojson" in list_properties
        and "mairie_geojson" in list_properties
        and "centre_geojson" not in list_properties
    ):
        list_properties.append("centre_geojson")  # repli mairie → centre

    # Filtres (WHERE), communs aux requêtes ci-dessous.
    where = " WHERE 1=1"
    params: dict = {}
    if type is not None:
        if len(type) == 1:
            if type[0] == "commune-actuelle":
                where += config.type_filter_sql(params)
            else:
                params["type_commune"] = "ARM"
                where += " AND type_commune = :type_commune"
        else:
            in_type_param = ",".join(
                [f"'{match_type_params_with_sql_dict[t]}'" for t in type]
            )
            where += f" AND type_commune IN ({in_type_param})"
    else:
        where += config.type_filter_sql(params)

    if code_parent is not None:
        params["code_parent"] = code_parent
        where += " AND commune_parente = :code_parent"
    if code_postal:
        where += " AND (',' || codes_postaux || ',') LIKE :code_postal_pattern"
        params["code_postal_pattern"] = f"%,{code_postal.strip()},%"

    if zone and all([z.strip() in ("metro", "drom", "com") for z in zone]):
        zones = [f"'{z.strip()}'" for z in zone]
        where += f" AND zone IN ({','.join(zones)})"

    use_parent = config.enrich_from_parent
    if code_departement:
        params["code_departement"] = code_departement
        where += " AND code_departement = :code_departement"

    if region:
        where += commune_code_region_sql(params, region, enrich_from_parent=use_parent)

    if commune_codes is not None:
        if not commune_codes:
            return EMPTY_FEATURE_COLLECTION if format == "geojson" else "[]"
        placeholders = ", ".join(f":cc_{i}" for i in range(len(commune_codes)))
        where += f" AND code_insee IN ({placeholders})"
        for i, commune_code in enumerate(commune_codes):
            params[f"cc_{i}"] = commune_code

    if ancien_code is not None:
        anciens_codes = load_anciens_codes(db)
        if ancien_code in anciens_codes:
            code = anciens_codes[ancien_code]
        else:
            return EMPTY_FEATURE_COLLECTION if format == "geojson" else "[]"

    if code is not None:
        where += " AND code_insee = :code_insee"
        params["code_insee"] = code

    if code_epci is not None:
        where += " AND siren_interco = :code_epci"
        params["code_epci"] = code_epci

    if nom_recherche is not None:
        where_nom = where + nom_search_sql_clause(params, nom_recherche)

    if COMMUNE_INTERCO_COMPETENCES_FIELD in requested_fields:
        params["competences_interco"] = interco_code
    # SQLite construit chaque objet JSON ; Python ne fait que les joindre.
    geojson_geometry = (
        getattr(geometry, "value", geometry) if format == "geojson" else None
    )
    if nom_recherche is None:
        columns = commune_json_columns(list_properties, config)
        order_by = ", ".join(config.list_order_by)
        query = f"SELECT {', '.join(columns)} FROM communes{where} ORDER BY {order_by}"
        if limit is not None or offset:
            # SQLite : LIMIT avant OFFSET, et OFFSET exige LIMIT (-1 = sans limite).
            query += " LIMIT :limit OFFSET :offset"
            params["limit"] = limit if limit is not None else -1
            params["offset"] = offset
        row_json_sql = commune_json_select_sql(
            requested_fields, geojson_geometry, config=config
        )
        rows = db.execute(
            text(
                f"SELECT {row_json_sql} FROM ({query}) AS c"
                f"{commune_json_join_sql(config)} ORDER BY "
                + ", ".join(f"c.{column}" for column in config.list_order_by)
            ),
            params,
        ).fetchall()
    else:
        rows = commune_nom_search_json_rows(
            db,
            list_properties,
            requested_fields,
            geojson_geometry,
            where,
            where_nom,
            params,
            nom_recherche,
            config=config,
            boost_population=boost_population,
            limit=limit,
            offset=offset,
        )
    items = ",".join(row[0] for row in rows)
    if format == "geojson":
        return '{"type":"FeatureCollection","features":[' + items + "]}"
    return "[" + items + "]"


class Format(str, Enum):
    json = "json"
    geojson = "geojson"


class CommuneGeometry(str, Enum):
    centre = "centre"
    contour = "contour"
    mairie = "mairie"
    bbox = "bbox"


class CommuneAssocieeDelegueeGeometry(str, Enum):
    """Comme CommuneGeometry, sans mairie (aucune mairie pour COMA / COMD)."""

    centre = "centre"
    contour = "contour"
    bbox = "bbox"


class CommuneField(str, Enum):
    nom = "nom"
    code = "code"
    codeParent = "codeParent"
    codesPostaux = "codesPostaux"
    siren = "siren"
    centre = "centre"
    surface = "surface"
    contour = "contour"
    mairie = "mairie"
    bbox = "bbox"
    codeEpci = "codeEpci"
    epci = "epci"
    codeDepartement = "codeDepartement"
    departement = "departement"
    codeRegion = "codeRegion"
    region = "region"
    population = "population"
    anciensCodes = "anciensCodes"
    deleguees = "deleguees"
    associees = "associees"
    zone = "zone"


class CommuneAssocieeDelegueeField(str, Enum):
    nom = "nom"
    code = "code"
    type = "type"
    codeParent = "codeParent"
    chefLieu = "chefLieu"
    centre = "centre"
    surface = "surface"
    contour = "contour"
    bbox = "bbox"
    codeEpci = "codeEpci"
    epci = "epci"
    codeDepartement = "codeDepartement"
    departement = "departement"
    codeRegion = "codeRegion"
    region = "region"


CommuneFieldType = CommuneField | CommuneAssocieeDelegueeField


class CommuneType(str, Enum):
    commune_actuelle = "commune-actuelle"
    arrondissement_municipal = "arrondissement-municipal"


def get_commune_fields(
    fields: Optional[list[str]] = Query(
        default=None,
        description="Liste des champs à inclure, séparés par des virgules",
        max_length=LIST_MAX_VALUES,
    ),
) -> Optional[list[CommuneFieldType]]:

    if fields is None:
        return []

    valid_fields: dict[str, Any] = {field.value: field for field in CommuneField}
    # Champs hors CommuneField, triés ensuite par resolve_commune_field_lists
    # (ignorés si l'endpoint ne les propose pas).
    valid_fields.update({field: field for field in COMMUNE_EXTRA_FIELDS})

    # Comme l'API historique : champs inconnus ignorés ; s'il n'en reste
    # aucun, nom et code seulement (fields vide : champs par défaut).
    if not any(field.strip() for field in fields):
        return []
    return [valid_fields[field] for field in fields if field in valid_fields] or [
        CommuneField.nom,
        CommuneField.code,
    ]


def normalize_commune_fields(
    fields: Optional[list[CommuneField]],
) -> Optional[list[CommuneFieldType]]:
    if fields is None:
        return None
    return list(fields)


def normalize_commune_associees_deleguees_fields(
    fields: Optional[list[CommuneAssocieeDelegueeField]],
) -> Optional[list[CommuneFieldType]]:
    if fields is None:
        return None
    return list(fields)


COMMUNES_ASSOCIEES_DEFAULT_FIELDS = [
    CommuneAssocieeDelegueeField.nom,
    CommuneAssocieeDelegueeField.code,
    CommuneAssocieeDelegueeField.type,
    CommuneAssocieeDelegueeField.chefLieu,
    CommuneAssocieeDelegueeField.codeEpci,
    CommuneAssocieeDelegueeField.codeDepartement,
    CommuneAssocieeDelegueeField.codeRegion,
]

COMMUNE_LIST_PARAMS = {
    "nom": Query(
        None,
        description=(
            "Recherche par nom (partiel, normalisé ; nom exact pour 1 ou 2 lettres)"
        ),
        max_length=NOM_MAX_LENGTH,
    ),
    "lat": Query(
        None,
        description="Latitude (WGS84) : avec lon, renvoie la commune la plus proche (objet unique)",
    ),
    "lon": Query(
        None,
        description="Longitude (WGS84) : avec lat, renvoie la commune la plus proche (objet unique)",
    ),
    "codePostal": Query(
        None,
        description="Filtrer par code postal",
        max_length=CODE_MAX_LENGTH,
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
    "fields": Query(
        default=[
            CommuneField.nom,
            CommuneField.code,
            CommuneField.codesPostaux,
            CommuneField.siren,
            CommuneField.codeEpci,
            CommuneField.codeDepartement,
            CommuneField.codeRegion,
            CommuneField.population,
        ],
        description="Liste des champs à inclure, séparés par des virgules",
        max_length=LIST_MAX_VALUES,
    ),
    "zone": Query(
        ["metro", "drom", "com"],
        description="Filtrer par zone e.g metro, drom, com",
        max_length=LIST_MAX_VALUES,
    ),
    "code": Query(
        None,
        description="Code de la commune",
        max_length=CODE_MAX_LENGTH,
    ),
    "siren": Query(
        None,
        description="Code SIREN de la commune",
        max_length=CODE_MAX_LENGTH,
    ),
    "codeEpci": Query(
        None,
        description="Code de l'EPCI associé",
        max_length=CODE_MAX_LENGTH,
    ),
    "codeParent": Query(
        None,
        description="Code de la commune si on a un arrondissement",
        max_length=CODE_MAX_LENGTH,
    ),
    "ancienCode": Query(
        None,
        description="Code INSEE ancien de la commune",
        max_length=CODE_MAX_LENGTH,
    ),
    "type": Query(
        ["commune-actuelle"],
        description="",
        max_length=LIST_MAX_VALUES,
    ),
    "boost": Query(
        None,
        description="Avec nom : boost=population pour favoriser les communes les plus peuplées (api-geo)",
        max_length=CODE_MAX_LENGTH,
    ),
    "limit": Query(
        None,
        ge=1,
        le=1000,
        description="Nombre maximum de résultats (sans limite par défaut, 50 avec nom)",
    ),
    "offset": Query(
        0,
        ge=0,
        description="Offset pour la pagination",
    ),
}
