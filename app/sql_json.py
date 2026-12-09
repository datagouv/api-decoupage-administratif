"""
Réponses JSON construites par SQLite (json_object), communes à toutes les
entités : SQLite construit chaque objet, Python ne fait que les joindre (et le
score de la recherche par nom). Les routes renvoient ce texte tel quel, sans
validation Pydantic.

Les expressions lisent les colonnes d'une sous-requête nommée « c ».
"""

from __future__ import annotations

import json
from typing import Any, Iterable, Mapping, Optional, Sequence

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.nom_search import nom_match_score

EMPTY_FEATURE_COLLECTION = '{"type":"FeatureCollection","features":[]}'

# Champs géométriques : en GeoJSON, jamais dans les propriétés d'une Feature
# (même demandés dans fields), comme l'API historique.
GEOMETRY_FIELDS = frozenset({"centre", "contour", "bbox", "mairie"})

# Clé absente d'un objet : json_remove ne fait alors rien.
_ABSENT_PATH = "'$.__absent__'"


def geojson_column_sql(column: str) -> str:
    """Géométrie GeoJSON stockée en texte ; JSON invalide ou vide → null."""
    return f"CASE WHEN json_valid(c.{column}) THEN json(c.{column}) END"


def comma_list_sql(column: str) -> str:
    """Liste « a,b » → ["a","b"] ; vide → [] (comme value.split(","))."""
    return (
        f"CASE WHEN COALESCE(c.{column}, '') = '' THEN json('[]') "
        f"ELSE json('[\"' || replace(c.{column}, ',', '\",\"') || '\"]') END"
    )


def json_object_sql(
    pairs: Sequence[tuple[str, str]],
    omit_when: Optional[Mapping[str, str]] = None,
) -> str:
    """
    json_object des paires (clé, expression), dans cet ordre.
    omit_when : clé → condition SQL ; si elle est vraie, la clé est retirée
    de l'objet (champ non renseigné, absent de la réponse Pydantic).
    """
    obj = "json_object(" + ", ".join(f"'{key}', {sql}" for key, sql in pairs) + ")"
    keys = {key for key, _ in pairs}
    for key, condition in (omit_when or {}).items():
        if key in keys:
            obj = (
                f"json_remove({obj}, CASE WHEN {condition} "
                f"THEN '$.{key}' ELSE {_ABSENT_PATH} END)"
            )
    return obj


def json_array_text(rows: Iterable[Sequence[Any]]) -> str:
    """Joint les objets JSON (première colonne de chaque ligne) en tableau."""
    return "[" + ",".join(row[0] for row in rows) + "]"


def json_list_or_features_text(rows: Iterable[Sequence[Any]], geojson: bool) -> str:
    """Tableau des objets JSON, ou FeatureCollection de ces Features si geojson."""
    items = json_array_text(rows)
    if geojson:
        return '{"type":"FeatureCollection","features":' + items + "}"
    return items


def enum_value(value: Any) -> Any:
    """Valeur d'un paramètre Enum (str, Enum) ; autre valeur telle quelle."""
    return getattr(value, "value", value)


def rank_by_nom(
    candidates: Iterable[tuple[Any, Optional[str], Any, Any]],
    nom_query: str,
    *,
    limit: Optional[int],
    offset: int,
    boost_population: bool = False,
) -> list[tuple[Any, float]]:
    """
    Recherche par nom : candidates = (clé, nom_recherche, population, départage).
    Renvoie (clé, _score) des candidats de score > 0, triés par score
    décroissant puis départage, et paginés (offset, limit).
    """
    scored = []
    for key, candidate, population, tiebreak in candidates:
        score = nom_match_score(
            nom_query,
            candidate or "",
            population,
            boost_population=boost_population,
        )
        if score > 0:
            scored.append((score, tiebreak, key))
    scored.sort(key=lambda item: (-item[0], item[1]))
    if limit is not None:
        scored = scored[offset : offset + limit]
    elif offset:
        scored = scored[offset:]
    return [(key, score) for score, _, key in scored]


# Score d'une ligne classée (voir ranked_json_rows), à passer en score_sql.
RANKED_SCORE_SQL = "json(r.value -> 1)"


def ranked_json_rows(
    db: Session,
    row_json_sql: str,
    source_sql: str,
    key_column: str,
    ranked: list[tuple[Any, float]],
    params: Mapping[str, Any],
    join_sql: str = "",
) -> list:
    """
    Objets JSON des lignes classées (rank_by_nom), dans l'ordre du classement.
    source_sql : requête des lignes, terminée par sa clause WHERE (filtrée ici
    sur les seules clés classées), jointe sous le nom « c » sur key_column ;
    row_json_sql peut lire le score avec RANKED_SCORE_SQL.
    """
    if not ranked:
        return []
    source_sql += f" AND {key_column} IN (SELECT value ->> 0 FROM json_each(:ranked))"
    # MATERIALIZED : les lignes classées sont lues une seule fois. Garde-fou :
    # sur une vue sans index sur la clé, SQLite la parcourrait pour chaque
    # ligne classée (interco avant idx_interco_metadata_nn_siren, step 7).
    return db.execute(
        text(f"""
            WITH c AS MATERIALIZED ({source_sql})
            SELECT {row_json_sql}
            FROM json_each(:ranked) AS r
            JOIN c ON c.{key_column} = r.value ->> 0
            {join_sql}
            ORDER BY r.key
        """),
        {**params, "ranked": json.dumps([[key, score] for key, score in ranked])},
    ).fetchall()


def keep_known_fields(
    fields: Optional[list[str]], known: Iterable[str]
) -> Optional[list[str]]:
    """
    Comme l'API historique : un champ que l'endpoint ne propose pas est
    ignoré (pas de 400). fields absent ou vide : inchangé (champs par défaut) ;
    aucun champ connu : nom et code seulement.
    """
    requested = [field for field in fields or [] if field and field.strip()]
    if not requested:
        return fields
    known = set(known)
    return [field for field in requested if field in known] or ["nom", "code"]
