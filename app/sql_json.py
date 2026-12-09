"""
Réponses JSON construites par SQLite (json_object), communes à toutes les
entités : SQLite construit chaque objet, Python ne fait que les joindre (la
recherche par nom est dans app/nom_search.py). Les routes renvoient ce texte
tel quel, sans validation Pydantic.

Les expressions lisent les colonnes d'une sous-requête nommée « c ».
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional, Sequence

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
