"""
Endpoints et logique métier pour les EPCI (intercommunalités à fiscalité propre).
"""

from __future__ import annotations

from enum import Enum
from typing import Literal, Optional

from fastapi import HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.entities.intercommunalites import (
    EPCI_DEFAULT_PROPERTIES,
    INTERCOMMUNALITE_LIST_PARAMS,
    get_interco_entity_by_code,
    interco_filter_sql,
    list_interco_entities,
    parse_communes_code,
)
from app.entities.intercommunalites import (
    interco_exists as _interco_exists,
)
from app.input_limits import CODE_MAX_LENGTH, LIST_MAX_VALUES
from app.nom_search import parse_boost


class EpciNature(str, Enum):
    """Natures juridiques des EPCI ; valeurs acceptées par type sur /epcis."""

    CA = "CA"
    CU = "CU"
    CC = "CC"
    MET69 = "MET69"
    METRO = "METRO"


EPCI_NATURES = tuple(nature.value for nature in EpciNature)


def epci_exists(db: Session, code: str) -> bool:
    return _interco_exists(db, code, natures=EPCI_NATURES)


def get_epci_commune_codes(db: Session, code: str) -> list[str]:
    params: dict = {"code": code}
    row = db.execute(
        text(
            "SELECT communes_code FROM interco WHERE siren = :code"
            + interco_filter_sql(params, natures=EPCI_NATURES)
            + " LIMIT 1",
        ),
        params,
    ).fetchone()
    if not row:
        raise HTTPException(
            status_code=404,
            detail=f"EPCI avec le code {code} non trouvé",
        )
    return parse_communes_code(row[0])


def list_epci_entities(
    db: Session,
    *,
    nom: Optional[str] = None,
    code: Optional[str] = None,
    natures: Optional[list[str]] = None,
    fields: Optional[list[str]] = None,
    code_departement: Optional[str] = None,
    code_region: Optional[str] = None,
    format: Optional[str] = None,
    geometry: Optional[str] = None,
    limit: Optional[int] = None,
    offset: int = 0,
    boost: Optional[str] = None,
) -> str:
    # natures : sous-ensemble de EPCI_NATURES (validé par EpciNature) ;
    # sans filtre, toutes les natures d'EPCI.
    return list_interco_entities(
        db,
        nom=nom,
        natures=list(dict.fromkeys(natures)) if natures else EPCI_NATURES,
        code=code,
        fields=fields,
        format=format,
        code_departement=code_departement,
        code_region=code_region,
        geometry=geometry,
        limit=limit,
        offset=offset,
        default_properties=EPCI_DEFAULT_PROPERTIES,
        legacy_order=True,
        nom_collection="epcis",
        boost_population=parse_boost(boost),
    )


def get_epci_entity_by_code(
    code: str,
    fields: Optional[list[str]],
    format: Literal["json", "geojson"],
    db: Session,
    geometry: Optional[str] = None,
) -> str:
    return get_interco_entity_by_code(
        code,
        fields,
        format,
        db,
        geometry,
        natures=EPCI_NATURES,
        not_found_detail=f"EPCI avec le code {code} non trouvé",
        default_properties=EPCI_DEFAULT_PROPERTIES,
    )


EPCI_LIST_PARAMS = {
    "nom": INTERCOMMUNALITE_LIST_PARAMS["nom"],
    "code": INTERCOMMUNALITE_LIST_PARAMS["code"],
    "type": Query(
        None,
        description=(
            "Filtrer par nature juridique, une ou plusieurs valeurs séparées "
            f"par des virgules ({', '.join(EPCI_NATURES)})"
        ),
        max_length=LIST_MAX_VALUES,
    ),
    "fields": INTERCOMMUNALITE_LIST_PARAMS["fields"],
    "codeDepartement": INTERCOMMUNALITE_LIST_PARAMS["codeDepartement"],
    "codeRegion": INTERCOMMUNALITE_LIST_PARAMS["codeRegion"],
    "boost": Query(
        None,
        description="Avec nom : boost=population pour favoriser les EPCI les plus peuplés (api-geo)",
        max_length=CODE_MAX_LENGTH,
    ),
    "limit": INTERCOMMUNALITE_LIST_PARAMS["limit"],
    "offset": INTERCOMMUNALITE_LIST_PARAMS["offset"],
}
