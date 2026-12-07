"""Logique métier communes (COM) et communes associées/déléguées (COMA/COMD)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, List, Literal, Optional, Type

from fastapi import HTTPException, Query
from shapely.geometry import Point
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.entities.aom import load_aom_for_commune
from app.entities.geometry import (
    geometry_shape_from_column,
    parse_geometry,
    resolve_lat_lon_point,
)
from app.nom_search import (
    NOM_SEARCH_CANDIDATE_LIMIT,
    nom_match_score,
    nom_search_sql_clause,
)
from app.normalize_string import normalize_string
from app.schemas import CommuneResponseSchema

match_type_params_with_sql_dict = {
    "arrondissement-municipal": "ARM",
    "commune-actuelle": "COM",
}


def pick_nearest_commune_row(
    rows: list,
    list_properties: List[str],
    lon: float,
    lat: float,
):
    """Parmi les lignes candidates, retourne celle dont le contour est le plus proche du point."""
    if not rows:
        return None
    if "geometry_geojson" not in list_properties:
        return rows[0]

    geom_idx = list_properties.index("geometry_geojson")
    pt = Point(lon, lat)
    best_row = None
    best_dist = float("inf")
    best_area = float("inf")

    for row in rows:
        geom_shape = geometry_shape_from_column(row[geom_idx])
        if geom_shape is None or geom_shape.is_empty:
            continue
        if geom_shape.covers(pt):
            dist = 0.0
        else:
            dist = geom_shape.distance(pt)
        area = geom_shape.area
        if dist < best_dist or (dist == best_dist and area < best_area):
            best_dist = dist
            best_area = area
            best_row = row

    return best_row


# SpatiaLite (/communes?lat=&lon=), étape KNN2 : rayon de recherche fixe en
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

_communes_spatialite_ready: Optional[bool] = None


def communes_spatialite_ready(db: Session) -> bool:
    """SpatiaLite chargé et vue communes avec la colonne geom (vérifié une fois)."""
    global _communes_spatialite_ready
    if _communes_spatialite_ready is None:
        try:
            db.execute(text("SELECT spatialite_version()"))
            has_geom = db.execute(
                text("SELECT 1 FROM pragma_table_info('communes') WHERE name = 'geom'")
            ).fetchone()
            _communes_spatialite_ready = has_geom is not None
        except Exception:
            _communes_spatialite_ready = False
    return _communes_spatialite_ready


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
    2. sinon la plus proche à moins de KNN2_RADIUS_DEG (KNN2, distance
       géodésique en mètres) ;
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

    # 2. Plus proches voisins (KNN2). MATERIALIZED : KNN2 est évalué une seule
    #    fois, puis joint à la vue. L'ordre des contraintes KNN2 compte :
    #    f_geometry_column juste après f_table_name, sinon KNN2 ne renvoie rien.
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
    use_spatialite: bool = False,
) -> CommuneResponseSchema:
    """
    Commune la plus proche du point (contour si possible, sinon distance au polygone).
    use_spatialite : recherche en SQL SpatiaLite (ST_Within puis KNN2) au lieu
    de shapely.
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
    # Toujours lu (une seule ligne) : shapely en a besoin, et sa présence
    # active le repli mairie → centre dans build_commune_properties.
    if "geometry_geojson" not in list_properties:
        list_properties.append("geometry_geojson")

    if use_spatialite:
        nearest = locate_commune_row_spatialite(
            db,
            list_properties,
            lon,
            lat,
            config,
            nom_recherche=nom_recherche,
            code_postal=code_postal,
            code_departement=code_departement,
            region=region,
        )
    else:
        list_properties_sql = ", ".join(list_properties)
        query = f"""
            SELECT {list_properties_sql}
            FROM communes
            WHERE geometry_geojson IS NOT NULL
        """
        params: dict = {}
        query += config.type_filter_sql(params)

        if nom_recherche is not None:
            query += " AND nom_recherche LIKE :nom_recherche"
            params["nom_recherche"] = f"%{nom_recherche}%"
        if code_postal:
            query += " AND (',' || codes_postaux || ',') LIKE :code_postal_pattern"
            params["code_postal_pattern"] = f"%,{code_postal.strip()},%"
        use_parent = config.enrich_from_parent
        if code_departement:
            query += commune_code_departement_sql(
                params,
                code_departement,
                enrich_from_parent=use_parent,
            )
        if region:
            query += commune_code_region_sql(
                params, region, enrich_from_parent=use_parent
            )

        # Pré-filtre SQL rapide (bbox), puis choix du plus proche en géométrie
        query += """
            AND min_lon IS NOT NULL
            AND min_lon <= :lon AND max_lon >= :lon
            AND min_lat <= :lat AND max_lat >= :lat
        """
        params["lon"] = lon
        params["lat"] = lat

        rows = db.execute(text(query), params).fetchall()

        if not rows:
            # Point hors bbox (frontière, bbox manquante) : candidats par centre de bbox
            fallback_query = f"""
                SELECT {list_properties_sql}
                FROM communes
                WHERE geometry_geojson IS NOT NULL
                  AND min_lon IS NOT NULL
            """
            fallback_query += config.type_filter_sql(params)
            if nom_recherche is not None:
                fallback_query += " AND nom_recherche LIKE :nom_recherche"
            if code_postal:
                fallback_query += (
                    " AND (',' || codes_postaux || ',') LIKE :code_postal_pattern"
                )
            if code_departement:
                fallback_query += commune_code_departement_sql(
                    params,
                    code_departement,
                    enrich_from_parent=use_parent,
                )
            if region:
                fallback_query += commune_code_region_sql(
                    params,
                    region,
                    enrich_from_parent=use_parent,
                )
            fallback_query += """
                ORDER BY
                  ((min_lon + max_lon) / 2.0 - :lon) * ((min_lon + max_lon) / 2.0 - :lon)
                + ((min_lat + max_lat) / 2.0 - :lat) * ((min_lat + max_lat) / 2.0 - :lat)
                LIMIT 30
            """
            rows = db.execute(text(fallback_query), params).fetchall()

        nearest = pick_nearest_commune_row(rows, list_properties, lon, lat)
    if nearest is None:
        raise HTTPException(status_code=404, detail=config.not_found_point)

    dep_names = (
        load_departement_names(db) if "departement" in requested_fields else None
    )
    reg_names = load_region_names(db) if "region" in requested_fields else None
    interco_by_siren = None
    if "intercommunalites" in requested_fields:
        siren_idx = (
            list_properties.index("siren") if "siren" in list_properties else None
        )
        siren = nearest[siren_idx] if siren_idx is not None else None
        if siren:
            interco_by_siren, _ = load_interco_batch(db, [siren])
    if format == "geojson":
        return build_commune_geojson_feature(
            nearest,
            list_properties,
            requested_fields,
            db,
            fields,
            geom_for_centre=geometry,
            config=config,
        )

    return build_commune_properties(
        nearest,
        list_properties,
        requested_fields,
        db,
        fields,
        dep_names=dep_names,
        reg_names=reg_names,
        interco_by_siren=interco_by_siren,
        config=config,
    )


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
)

ASSOCIEE_PARENT_ENRICH_FIELDS = frozenset({"codeDepartement", "codeRegion", "codeEpci"})
ASSOCIEE_PARENT_NESTED_FIELDS = frozenset({"departement", "region", "epci"})


def needs_associee_parent_enrich(
    requested_fields: list[CommuneFieldType],
    fields_explicit: bool,
) -> bool:
    """True si l'enrichissement parent est nécessaire (codes ou objets imbriqués)."""
    if not fields_explicit:
        return True
    requested = set(requested_fields)
    return bool(
        ASSOCIEE_PARENT_ENRICH_FIELDS.intersection(requested)
        or ASSOCIEE_PARENT_NESTED_FIELDS.intersection(requested),
    )


def associee_parent_enrich_targets(
    requested_fields: List[str],
    fields_explicit: bool,
) -> set[str]:
    """Champs code à remplir depuis la commune parente COM."""
    if not fields_explicit:
        return set(ASSOCIEE_PARENT_ENRICH_FIELDS)
    requested = set(requested_fields)
    targets: set[str] = set()
    if "codeDepartement" in requested or "departement" in requested:
        targets.add("codeDepartement")
    if "codeRegion" in requested or "region" in requested:
        targets.add("codeRegion")
    if "codeEpci" in requested or "epci" in requested:
        targets.add("codeEpci")
    return targets


def enrich_commune_from_parent(
    properties: dict,
    db: Session,
    *,
    parent_code: Optional[str] = None,
    requested_fields: Optional[List[str]] = None,
    fields_explicit: bool = False,
) -> None:
    """
    COMD/COMA : département, région et EPCI absents sur la ligne enfant
    → reprise depuis la commune parente (type COM).
    Ne remplit que les champs demandés si ?fields= est précisé.
    """
    parent_code = parent_code or properties.get("chefLieu")
    if not parent_code or parent_code == properties.get("code"):
        return

    parent = db.execute(
        text("""
            SELECT code_departement, code_region, siren_interco, nom_interco
            FROM communes
            WHERE code_insee = :code AND type_commune = :type_commune
            LIMIT 1
        """),
        {"code": parent_code, "type_commune": COMMUNE_TYPE_COM},
    ).fetchone()
    if not parent:
        return

    targets = associee_parent_enrich_targets(requested_fields or [], fields_explicit)
    if "codeDepartement" in targets and not properties.get("codeDepartement"):
        properties["codeDepartement"] = parent[0]
    if "codeRegion" in targets and not properties.get("codeRegion"):
        properties["codeRegion"] = parent[1]
    if "codeEpci" in targets and not properties.get("codeEpci"):
        properties["codeEpci"] = parent[2]
    if "codeEpci" in targets and not properties.get("epci") and parent[3]:
        properties["epci"] = parent[3]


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
        requested_fields = fields
        for field in requested_fields:
            if field == COMMUNE_INTERCO_COMPETENCES_FIELD:
                if not allow_interco_competences:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            "Le champ 'competences' n'est disponible que sur "
                            "/epcis/{code}/communes et "
                            "/groupement_collectivites_territoriales/{code}/communes."
                        ),
                    )
                continue
            if field == COMMUNE_AOM_FIELD:
                if not allow_aom:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            "Le champ 'aom' n'est disponible que sur /communes/{code}."
                        ),
                    )
                continue
            if field in config.forbidden_fields:
                raise HTTPException(
                    status_code=400,
                    detail=f"Le champ '{field}' n'est pas autorisé pour cet endpoint.",
                )
        if (
            "intercommunalites" in requested_fields
            and "siren" in config.forbidden_fields
        ):
            raise HTTPException(
                status_code=400,
                detail="Le champ 'intercommunalites' n'est pas disponible pour cet endpoint.",
            )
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
    if config.enrich_from_parent and needs_associee_parent_enrich(
        requested_fields,
        fields_explicit=True,
    ):
        if "commune_parente" not in list_properties:
            list_properties.append("commune_parente")
    return list_properties, requested_fields, True


def build_commune_geojson_feature(
    result,
    list_properties: List[str],
    requested_fields: List[str],
    db: Session,
    fields: Optional[list[CommuneFieldType]],
    geom_for_centre: Optional[str] = None,
    config: CommunesEndpointConfig = COMMUNES_CONFIG,
):
    """
    Feature GeoJSON : properties selon ?fields= (comme format=json),
    geometry = centre (Point), calculé même si centre n'est pas dans fields.
    """
    properties = build_commune_properties(
        result,
        list_properties,
        requested_fields,
        db,
        fields,
        config=config,
    )
    geom = properties.pop(geom_for_centre)
    if isinstance(geom, str):
        geom = json.loads(geom)
    return {
        "type": "Feature",
        "properties": properties,
        "geometry": geom,
    }


def load_departement_names(db) -> dict:
    rows = db.execute(text("SELECT dep, libelle FROM departements_metadata")).fetchall()
    return {row[0]: row[1] for row in rows}


def load_region_names(db) -> dict:
    rows = db.execute(text("SELECT reg, libelle FROM regions_metadata")).fetchall()
    return {row[0]: row[1] for row in rows}


def load_anciens_codes(db) -> dict:
    rows = db.execute(
        text("SELECT ancien_code, code FROM communes_anciens_codes")
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def load_interco_batch(
    db,
    commune_sirens: List[str],
) -> tuple[
    dict[str, list[dict[str, Any]]],
    dict[str, dict[str, list[str]]],
]:
    """Load interco associations and competences for many communes."""
    interco_by_siren: dict[str, list[dict[str, Any]]] = {
        s: [] for s in commune_sirens if s
    }
    competences_by_siren: dict[str, dict[str, list[str]]] = {
        s: {} for s in commune_sirens if s
    }
    sirens = [s for s in commune_sirens if s]
    if not sirens:
        return interco_by_siren, competences_by_siren

    placeholders = ", ".join(f":s{i}" for i in range(len(sirens)))
    params = {f"s{i}": s for i, s in enumerate(sirens)}

    assoc_query = text(f"""
        SELECT commune_siren, interco_siren, interco_nom,
               interco_nature, membre_categorie
        FROM commune_interco_associations
        WHERE commune_siren IN ({placeholders})
        ORDER BY commune_siren, interco_nature, interco_nom
    """)
    for row in db.execute(assoc_query, params).fetchall():
        interco_by_siren.setdefault(row[0], []).append(
            {
                "siren": row[1],
                "nom": row[2],
                "nature": row[3],
                "categorie": row[4],
                "competences": [],
            },
        )

    try:
        comp_query = text(f"""
            SELECT commune_siren, interco_siren, competence
            FROM interco_commune
            WHERE commune_siren IN ({placeholders})
            ORDER BY commune_siren, interco_siren, competence
        """)
        for row in db.execute(comp_query, params).fetchall():
            competences_by_siren.setdefault(row[0], {}).setdefault(row[1], []).append(
                row[2],
            )
    except Exception:
        pass

    for siren, intercos in interco_by_siren.items():
        comp_map = competences_by_siren.get(siren, {})
        for interco in intercos:
            interco["competences"] = comp_map.get(interco["siren"], [])

    return interco_by_siren, competences_by_siren


def load_interco_commune_competences(
    db: Session,
    interco_siren: str,
    commune_codes: list[str],
) -> dict[str, list[str]]:
    """Compétences OUI par commune pour un groupement (table interco_commune)."""
    codes = [code for code in commune_codes if code]
    if not codes:
        return {}

    placeholders = ", ".join(f":cc_{i}" for i in range(len(codes)))
    params: dict = {"interco_siren": interco_siren}
    for i, commune_code in enumerate(codes):
        params[f"cc_{i}"] = commune_code

    try:
        rows = db.execute(
            text(f"""
                SELECT commune_code, competence
                FROM interco_commune
                WHERE interco_siren = :interco_siren
                  AND commune_code IN ({placeholders})
                ORDER BY commune_code, competence
            """),
            params,
        ).fetchall()
    except Exception:
        return {}

    competences_by_commune: dict[str, list[str]] = {}
    for commune_code, competence in rows:
        if not commune_code or not competence:
            continue
        competences_by_commune.setdefault(commune_code, []).append(competence)
    return competences_by_commune


def build_commune_properties(
    result,
    list_properties: List[str],
    requested_fields: List[str],
    db: Session,
    fields: Optional[list[CommuneFieldType]],
    *,
    dep_names: Optional[dict] = None,
    reg_names: Optional[dict] = None,
    interco_by_siren: Optional[dict] = None,
    interco_competences_by_commune: Optional[dict[str, list[str]]] = None,
    config: CommunesEndpointConfig = COMMUNES_CONFIG,
):
    """Build API commune object from a DB row (same rules as GET /communes/{code})."""
    properties = {}
    for i, column_name in enumerate(list_properties):
        if column_name not in dict_apigeo_reverse:
            continue
        api_field = dict_apigeo_reverse[column_name]
        value = result[i]
        if api_field in ["codesPostaux", "anciensCodes"]:
            value = value.split(",") if value else []
        if api_field == "contour":
            parsed_geometry = parse_geometry(value)
            value = parsed_geometry if "contour" in requested_fields else None
        if api_field in ("centre", "bbox", "mairie"):
            value = parse_geometry(value)

        properties[api_field] = value

    code_insee = properties.get("code")

    parent_code = None
    if "commune_parente" in list_properties:
        parent_code = result[list_properties.index("commune_parente")]

    if config.enrich_from_parent:
        enrich_commune_from_parent(
            properties,
            db,
            parent_code=parent_code,
            requested_fields=requested_fields,
            fields_explicit=bool(fields),
        )

    if "departement" in requested_fields:
        dep_code = properties.get("codeDepartement")
        if dep_code:
            if dep_names is not None:
                dep_nom = dep_names.get(dep_code)
            else:
                dep_row = db.execute(
                    text(
                        "SELECT libelle FROM departements_metadata WHERE dep = :dep LIMIT 1",
                    ),
                    {"dep": dep_code},
                ).fetchone()
                dep_nom = dep_row[0] if dep_row else None
            properties["departement"] = {"code": dep_code, "nom": dep_nom}

    if "region" in requested_fields:
        reg_code = properties.get("codeRegion")
        if reg_code:
            if reg_names is not None:
                reg_nom = reg_names.get(reg_code)
            else:
                reg_row = db.execute(
                    text(
                        "SELECT libelle FROM regions_metadata WHERE reg = :reg LIMIT 1",
                    ),
                    {"reg": reg_code},
                ).fetchone()
                reg_nom = reg_row[0] if reg_row else None
            properties["region"] = {"code": reg_code, "nom": reg_nom}

    if "epci" in requested_fields:
        epci_code = properties.get("codeEpci")
        epci_nom = properties.get("epci")
        if epci_code or epci_nom:
            properties["epci"] = {"code": epci_code, "nom": epci_nom}
    else:
        if "epci" in properties:
            properties.pop("epci")
    if COMMUNE_AOM_FIELD in requested_fields:
        aom = load_aom_for_commune(
            db,
            code_insee or "",
            properties.get("siren"),
        )
        if aom:
            properties[COMMUNE_AOM_FIELD] = aom

    if "geometry_geojson" in list_properties and (
        "centre" in requested_fields
        or "bbox" in requested_fields
        or "mairie" in requested_fields
    ):
        geometry = parse_geometry(result[list_properties.index("geometry_geojson")])
        if geometry:
            if "centre" in requested_fields:
                properties["centre"] = parse_geometry(
                    result[list_properties.index("centre_geojson")]
                )
            if "bbox" in requested_fields:
                properties["bbox"] = parse_geometry(
                    result[list_properties.index("bbox_geojson")]
                )
            if "mairie" in requested_fields:
                mairie = None
                if "mairie_geojson" in list_properties:
                    centre_point = parse_geometry(
                        result[list_properties.index("centre_geojson")]
                    )
                    mairie = parse_geometry(
                        result[list_properties.index("mairie_geojson")],
                    )
                properties["mairie"] = mairie or centre_point

    if "intercommunalites" in requested_fields:
        commune_siren = properties.get("siren")
        intercommunalites = []
        if commune_siren:
            if interco_by_siren is not None:
                intercommunalites = interco_by_siren.get(commune_siren, [])
            else:
                assoc_results = db.execute(
                    text("""
                        SELECT interco_siren, interco_nom,
                               interco_nature, membre_categorie
                        FROM commune_interco_associations
                        WHERE commune_siren = :siren
                        ORDER BY interco_nature, interco_nom
                    """),
                    {"siren": commune_siren},
                ).fetchall()
                competences_map: dict[str, list[str]] = {}
                try:
                    for comp_row in db.execute(
                        text("""
                            SELECT interco_siren, competence
                            FROM interco_commune
                            WHERE commune_siren = :siren
                            ORDER BY interco_siren, competence
                        """),
                        {"siren": commune_siren},
                    ).fetchall():
                        competences_map.setdefault(comp_row[0], []).append(comp_row[1])
                except Exception:
                    pass
                for assoc in assoc_results:
                    intercommunalites.append(
                        {
                            "siren": assoc[0],
                            "nom": assoc[1],
                            "nature": assoc[2],
                            "categorie": assoc[3],
                            "competences": competences_map.get(assoc[0], []),
                        },
                    )
        properties["intercommunalites"] = intercommunalites

    if COMMUNE_INTERCO_COMPETENCES_FIELD in requested_fields:
        commune_code = properties.get("code")
        if interco_competences_by_commune is not None and commune_code:
            properties[COMMUNE_INTERCO_COMPETENCES_FIELD] = (
                interco_competences_by_commune.get(commune_code, [])
            )
        else:
            properties[COMMUNE_INTERCO_COMPETENCES_FIELD] = []

    if config.map_type_label and "type_commune" in list_properties:
        if not fields or "type" in requested_fields:
            raw_type = result[list_properties.index("type_commune")]
            if raw_type:
                properties["type"] = COMMUNE_TYPE_API_LABEL.get(raw_type, raw_type)

    if fields:
        allowed = {"nom", "code"} | set(requested_fields)
        properties = {k: v for k, v in properties.items() if k in allowed}
    return properties


def get_commune_entity_by_code(
    code: str,
    fields: Optional[list[CommuneFieldType]],
    format: Literal["json", "geojson"],
    geometry: str,
    db: Session,
    config: CommunesEndpointConfig,
    *,
    allow_aom: bool = False,
):

    list_properties, requested_fields, _ = resolve_commune_field_lists(
        fields,
        config,
        allow_aom=allow_aom,
    )
    query_columns = list(list_properties)

    if format is not None and format == "geojson":
        if geometry is None:
            geometry = "centre"  # Can be contour, mairie, bbox or centre if defined
        if getattr(CommuneField, geometry) not in requested_fields:
            query_columns.append(dict_apigeo[geometry])

    list_properties = tuple(query_columns)
    requested_fields = list(requested_fields)
    requested_fields.append(geometry)
    list_properties_sql = ", ".join(query_columns)
    list_properties = list(query_columns)
    params: dict = {"code": code}
    if config.label == "commune":
        type_filter = " AND type_commune IN ('COM', 'ARM')"
    else:
        type_filter = f"{config.type_filter_sql(params)}"
    sql = (
        f"SELECT {list_properties_sql} FROM communes "
        f"WHERE code_insee = :code{type_filter}"
    )
    result = db.execute(text(sql), params).fetchone()

    if not result:
        raise HTTPException(
            status_code=404,
            detail=config.not_found_code.format(code=code),
        )

    if format == "geojson":
        return build_commune_geojson_feature(
            result,
            list_properties,
            requested_fields,
            db,
            fields,
            geom_for_centre=geometry,
            config=config,
        )

    return build_commune_properties(
        result,
        list_properties,
        requested_fields,
        db,
        fields,
        config=config,
    )


def _geojson_column_sql(column: str) -> str:
    # Comme parse_geometry : JSON invalide ou vide → null.
    return f"CASE WHEN json_valid(c.{column}) THEN json(c.{column}) END"


def _comma_list_sql(column: str) -> str:
    # Comme value.split(",") if value else [] : "a,b" → ["a","b"].
    return (
        f"CASE WHEN COALESCE(c.{column}, '') = '' THEN json('[]') "
        f"ELSE json('[\"' || replace(c.{column}, ',', '\",\"') || '\"]') END"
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
    "codeRegion": "c.code_region",
    "region": (
        "json_object('code', c.code_region, 'nom', "
        "(SELECT libelle FROM regions_metadata WHERE reg = c.code_region))"
    ),
    "codesPostaux": _comma_list_sql("codes_postaux"),
    "population": "c.population",
    "surface": "c.surface",
    "anciensCodes": _comma_list_sql("anciens_codes"),
    "zone": "c.zone",
    "contour": _geojson_column_sql("geometry_geojson"),
    "centre": _geojson_column_sql("centre_geojson"),
    "bbox": _geojson_column_sql("bbox_geojson"),
    "mairie": _geojson_column_sql("mairie_geojson"),
}


def commune_json_select_sql(
    requested_fields: List[Any],
    geojson_geometry: Optional[str] = None,
) -> str:
    """
    Expression SQLite qui construit, pour chaque ligne de la sous-requête « c »,
    l'objet commune en JSON (ou la Feature GeoJSON si geojson_geometry est
    donné). Mêmes règles que build_commune_properties pour /communes.
    """
    requested = {getattr(field, "value", field) for field in requested_fields}
    field_sql = dict(COMMUNE_FIELD_JSON_SQL)
    if "contour" in requested:
        # Avec le contour, mairie absente → centre (comme build_commune_properties).
        field_sql["mairie"] = (
            "CASE WHEN json_valid(c.geometry_geojson) "
            f"THEN COALESCE({field_sql['mairie']}, {field_sql['centre']}) "
            f"ELSE {field_sql['mairie']} END"
        )

    pairs = [
        f"'{field}', {sql}"
        for field, sql in field_sql.items()
        if (field in ("nom", "code") or field in requested)
        and field != geojson_geometry
    ]
    properties_sql = f"json_object({', '.join(pairs)})"
    if geojson_geometry is None:
        return properties_sql
    return (
        f"json_object('type', 'Feature', 'properties', {properties_sql}, "
        f"'geometry', {field_sql[geojson_geometry]})"
    )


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
    as_json_text: bool = False,
    use_spatialite: bool = False,
):
    """
    Liste des communes (dicts), ou, si as_json_text et sans recherche par nom
    ni lat/lon, le JSON de la réponse déjà construit par SQLite (str).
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

    nom_recherche = None
    if nom is not None:
        nom_recherche = normalize_string(nom)
        if not nom_recherche:
            point_early = resolve_lat_lon_point(lat, lon)
            if point_early:
                raise HTTPException(status_code=404, detail=config.not_found_search)
            return []

    point = resolve_lat_lon_point(lat, lon)
    if point:
        lon_f, lat_f = point
        commune_at_point = locate_commune_at_point(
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
            use_spatialite=use_spatialite and communes_spatialite_ready(db),
        )
        if format == "geojson":
            return commune_at_point
        else:
            return [commune_at_point]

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
    if nom_recherche is not None:
        for col in ("nom_recherche", "population"):
            if col not in list_properties:
                list_properties.append(col)
    sql_json = as_json_text and nom_recherche is None
    if (
        sql_json
        and "geometry_geojson" in list_properties
        and "mairie_geojson" in list_properties
        and "centre_geojson" not in list_properties
    ):
        list_properties.append("centre_geojson")  # repli mairie → centre
    list_properties_sql = ", ".join(list_properties)

    query = f"""
        SELECT {list_properties_sql}
        FROM communes
        WHERE 1=1
    """
    params: dict = {}
    if type is not None:
        if len(type) == 1:
            if type[0] == "commune-actuelle":
                query += config.type_filter_sql(params)
            else:
                params["type_commune"] = "ARM"
                query += " AND type_commune = :type_commune"
        else:
            in_type_param = ",".join(
                [f"'{match_type_params_with_sql_dict[t]}'" for t in type]
            )
            query += f" AND type_commune IN ({in_type_param})"
    else:
        query += config.type_filter_sql(params)

    if code_parent is not None:
        params["code_parent"] = code_parent
        query += " AND commune_parente = :code_parent"
    if nom_recherche is not None:
        query += nom_search_sql_clause(params, nom_recherche)
    if code_postal:
        query += " AND (',' || codes_postaux || ',') LIKE :code_postal_pattern"
        params["code_postal_pattern"] = f"%,{code_postal.strip()},%"

    if zone and all([z.strip() in ("metro", "drom", "com") for z in zone]):
        zones = [f"'{z.strip()}'" for z in zone]
        query += f" AND zone IN ({','.join(zones)})"

    use_parent = config.enrich_from_parent
    if code_departement:
        params["code_departement"] = code_departement
        query += " AND code_departement = :code_departement"

    if region:
        query += commune_code_region_sql(params, region, enrich_from_parent=use_parent)

    if commune_codes is not None:
        if not commune_codes:
            return []
        placeholders = ", ".join(f":cc_{i}" for i in range(len(commune_codes)))
        query += f" AND code_insee IN ({placeholders})"
        for i, commune_code in enumerate(commune_codes):
            params[f"cc_{i}"] = commune_code

    if ancien_code is not None:
        anciens_codes = load_anciens_codes(db)
        if ancien_code in anciens_codes:
            code = anciens_codes[ancien_code]
        else:
            return []

    if code is not None:
        query += " AND code_insee = :code_insee"
        params["code_insee"] = code

    if code_epci is not None:
        query += " AND siren_interco = :code_epci"
        params["code_epci"] = code_epci

    if nom_recherche is not None:
        query += " LIMIT :candidate_limit"
        params["candidate_limit"] = NOM_SEARCH_CANDIDATE_LIMIT
    else:
        query += " ORDER BY code_insee"
        if offset:
            query += " OFFSET :offset"
            params["offset"] = offset
        if limit is not None:
            query += " LIMIT :limit"
            params["limit"] = limit

    if sql_json:
        # SQLite construit chaque objet JSON ; Python ne fait que les joindre.
        row_json_sql = commune_json_select_sql(
            requested_fields,
            getattr(geometry, "value", geometry) if format == "geojson" else None,
        )
        rows = db.execute(
            text(f"SELECT {row_json_sql} FROM ({query}) AS c ORDER BY c.code_insee"),
            params,
        ).fetchall()
        items = ",".join(row[0] for row in rows)
        if format == "geojson":
            return '{"type":"FeatureCollection","features":[' + items + "]}"
        return "[" + items + "]"

    results = db.execute(text(query), params).fetchall()

    dep_names = (
        load_departement_names(db) if "departement" in requested_fields else None
    )
    reg_names = load_region_names(db) if "region" in requested_fields else None
    interco_by_siren = None
    if "intercommunalites" in requested_fields:
        siren_idx = (
            list_properties.index("siren") if "siren" in list_properties else None
        )
        sirens = []
        if siren_idx is not None:
            sirens = [row[siren_idx] for row in results if row[siren_idx]]
        interco_by_siren, _ = load_interco_batch(db, sirens)

    nom_idx = (
        list_properties.index("nom_recherche")
        if "nom_recherche" in list_properties
        else None
    )
    pop_idx = (
        list_properties.index("population") if "population" in list_properties else None
    )

    scored_rows: list[tuple[float, tuple]] = []
    for row in results:
        match_score = 0.0
        if nom_recherche is not None and nom_idx is not None:
            pop = row[pop_idx] if pop_idx is not None else None
            match_score = nom_match_score(
                nom_recherche,
                row[nom_idx] or "",
                pop,
                boost_population=boost_population,
            )
            if match_score <= 0:
                continue
        scored_rows.append((match_score, row))

    if nom_recherche is not None:
        scored_rows.sort(
            key=lambda item: (-item[0], item[1][list_properties.index("nom")]),
        )
        if limit is not None:
            scored_rows = scored_rows[offset : offset + limit]
        elif offset:
            scored_rows = scored_rows[offset:]

    interco_competences_by_commune = None
    if COMMUNE_INTERCO_COMPETENCES_FIELD in requested_fields and interco_code:
        code_idx = list_properties.index("code_insee")
        result_codes = [row[code_idx] for _, row in scored_rows if row[code_idx]]
        interco_competences_by_commune = load_interco_commune_competences(
            db,
            interco_code,
            result_codes,
        )

    communes = []
    for match_score, row in scored_rows:
        props = build_commune_properties(
            row,
            list_properties,
            requested_fields,
            db,
            fields,
            dep_names=dep_names,
            reg_names=reg_names,
            interco_by_siren=interco_by_siren,
            interco_competences_by_commune=interco_competences_by_commune,
            config=config,
        )
        if nom_recherche is not None:
            props["_score"] = (
                match_score  # sérialisé via alias _score (schéma Pydantic)
            )
        if props.get("associees") is not None:
            props["associees"] = json.loads(props.get("associees"))
        if props.get("deleguees") is not None:
            props["deleguees"] = json.loads(props.get("deleguees"))

        if format is not None and format == "geojson":
            geom_content = props.pop(geometry)
            if isinstance(geom_content, str):
                geom_content = json.loads(geom_content)
            communes.append(
                {"type": "Feature", "properties": props, "geometry": geom_content}
            )
        else:
            communes.append(props)
    return communes


class Format(str, Enum):
    json = "json"
    geojson = "geojson"


class CommuneGeometry(str, Enum):
    centre = "centre"
    contour = "contour"
    mairie = "mairie"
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
    fields: Optional[list[str]] = Query(default=None),
    description="Liste des champs à inclure, séparés par des virgules",
) -> Optional[list[CommuneFieldType]]:

    if fields is None:
        return []

    valid_fields = {field.value: field for field in CommuneField}

    return [valid_fields[field] for field in fields if field in valid_fields]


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


COMMUNES_ASSOCIEES_FIELDS_PARAM = Query(
    default=[
        CommuneAssocieeDelegueeField.nom,
        CommuneAssocieeDelegueeField.code,
        CommuneAssocieeDelegueeField.type,
        CommuneAssocieeDelegueeField.chefLieu,
        CommuneAssocieeDelegueeField.codeEpci,
        CommuneAssocieeDelegueeField.codeDepartement,
        CommuneAssocieeDelegueeField.codeRegion,
    ],
    description="Liste des champs à inclure, séparés par des virgules",
)

COMMUNE_LIST_PARAMS = {
    "nom": Query(None, description="Recherche par nom (partiel, normalisé)"),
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
    ),
    "codeDepartement": Query(
        None,
        description="Filtrer par code département (ex: 75, 2A, 972)",
    ),
    "codeRegion": Query(
        None,
        description="Filtrer par code région",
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
    ),
    "zone": Query(
        ["metro", "drom", "com"],
        description="Filtrer par zone e.g metro, drom, com",
    ),
    "code": Query(
        None,
        description="Code de la commune",
    ),
    "siren": Query(
        None,
        description="Code SIREN de la commune",
    ),
    "codeEpci": Query(
        None,
        description="Code de l'EPCI associé",
    ),
    "codeParent": Query(
        None,
        description="Code de la commune si on a un arrondissement",
    ),
    "ancienCode": Query(
        None,
        description="Code INSEE ancien de la commune",
    ),
    "format": Query(
        Format.json,
        description="Format de réponse attendu",
    ),
    "geometry": Query(
        CommuneGeometry.centre,
        description="Géométrie à utiliser pour la sortie géographique",
    ),
    "type": Query(
        ["commune-actuelle"],
        description="",
    ),
    "boost": Query(
        None,
        description="Avec nom : boost=population pour favoriser les communes les plus peuplées (api-geo)",
    ),
    "limit": Query(
        None,
        ge=1,
        le=1000,
        description="Nombre maximum de résultats (optionnel)",
    ),
    "offset": Query(
        0,
        ge=0,
        description="Offset pour la pagination",
    ),
}
