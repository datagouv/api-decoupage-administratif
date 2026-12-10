"""
Types des paramètres format, geometry et fields, tolérants comme l'API
historique (geo.api.gouv.fr) : une valeur inconnue n'est pas refusée (422).
format et geometry prennent la valeur par défaut (format → json, geometry →
centre) ; un champ inconnu de fields est ignoré.
Les valeurs possibles restent celles de l'Enum, affichées dans OpenAPI.
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, Iterable, Literal, Optional

from fastapi import Query
from pydantic import BeforeValidator

from app.entities.aom import AomGeometry
from app.entities.communes import (
    CommuneAssocieeDelegueeField,
    CommuneAssocieeDelegueeGeometry,
    CommuneGeometry,
    Format,
)
from app.entities.departements import DepartementGeometry
from app.entities.intercommunalites import IntercommunaliteGeometry
from app.entities.regions import RegionGeometry
from app.input_limits import LIST_MAX_VALUES


def or_default(allowed: Iterable[Any], default: Any) -> BeforeValidator:
    """Validateur : valeur hors de allowed → default (sinon inchangée)."""
    values = {getattr(value, "value", value) for value in allowed}

    def fallback(value: Any) -> Any:
        return value if getattr(value, "value", value) in values else default

    return BeforeValidator(fallback)


def _enum_or(member: Enum) -> BeforeValidator:
    return or_default(type(member), member)


def known_fields(enum: type[Enum]) -> BeforeValidator:
    """Validateur de fields : valeurs hors de l'Enum ignorées ; s'il n'en
    reste aucune, nom et code (comme app.sql_json.keep_known_fields)."""
    values = {member.value for member in enum}

    def keep(fields: Any) -> Any:
        if not isinstance(fields, list):
            return fields
        requested = [f for f in fields if str(getattr(f, "value", f)).strip()]
        if not requested:
            return fields
        kept = [f for f in requested if getattr(f, "value", f) in values]
        return kept or ["nom", "code"]

    return BeforeValidator(keep)


# Query() est dans le type (Annotated) : avec « param: Type = Query(...) »,
# FastAPI ignore le validateur. La route donne seulement la valeur par défaut.
_FORMAT_QUERY = Query(
    description=(
        "json : objet ou liste ; geojson : Feature ou FeatureCollection "
        "(valeur inconnue : json)"
    )
)
_CENTRE_QUERY = Query(
    description=(
        "Géométrie de la sortie GeoJSON (format=geojson) ; centre par défaut "
        "et pour une valeur inconnue"
    )
)
FormatOrJson = Annotated[Format, _enum_or(Format.json), _FORMAT_QUERY]
JsonOrGeojson = Annotated[
    Literal["json", "geojson"], or_default(("json", "geojson"), "json"), _FORMAT_QUERY
]

CommuneGeometryOrCentre = Annotated[
    CommuneGeometry, _enum_or(CommuneGeometry.centre), _CENTRE_QUERY
]
# mairie (absente pour COMA / COMD) donne aussi centre, comme l'API historique.
CommuneAssocieeDelegueeGeometryOrCentre = Annotated[
    CommuneAssocieeDelegueeGeometry,
    _enum_or(CommuneAssocieeDelegueeGeometry.centre),
    _CENTRE_QUERY,
]
DepartementGeometryOrCentre = Annotated[
    DepartementGeometry, _enum_or(DepartementGeometry.centre), _CENTRE_QUERY
]
RegionGeometryOrCentre = Annotated[
    RegionGeometry, _enum_or(RegionGeometry.centre), _CENTRE_QUERY
]
IntercommunaliteGeometryOrCentre = Annotated[
    IntercommunaliteGeometry, _enum_or(IntercommunaliteGeometry.centre), _CENTRE_QUERY
]
AomGeometryOrCentre = Annotated[
    AomGeometry, _enum_or(AomGeometry.centre), _CENTRE_QUERY
]

CommuneAssocieeDelegueeFields = Annotated[
    Optional[list[CommuneAssocieeDelegueeField]],
    known_fields(CommuneAssocieeDelegueeField),
    Query(
        description=(
            "Liste des champs à inclure, séparés par des virgules ; un champ "
            "non proposé (siren, population, codesPostaux, zone…) est ignoré"
        ),
        max_length=LIST_MAX_VALUES,
    ),
]
