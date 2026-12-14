"""
Historique des communes depuis 1943 (/historique_communes).

Table communes_simple_history : fichier INSEE v_commune_depuis_1943.csv,
colonnes en minuscules (build_data/7_load_into_spatialite.py,
load_communes_history). Recherche par nom sur libelle avec l'index
history_nom_* (même calcul que les autres listes, sans population ni boost).
Ne lit aucune autre table que celles-ci et char_fold.
"""

from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.input_limits import CODE_MAX_LENGTH, NOM_MAX_LENGTH
from app.nom_search import (
    NOM_SCORE_SQL,
    nom_search_limit,
    nom_search_rows,
    normalize_nom_query,
)
from app.sql_json import json_array_text, json_object_sql

HISTORY_TABLE = "communes_simple_history"
HISTORY_COLUMNS = (
    "typecom",
    "com",
    "code_departement",
    "tncc",
    "ncc",
    "nccenr",
    "libelle",
    "date_debut",
    "date_fin",
)
DATE_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"

COMMUNES_HISTORY_PARAMS = {
    "nom": Query(
        None,
        description=(
            "Recherche par nom (libelle : partiel, normalisé ; nom exact pour "
            "1 ou 2 lettres)"
        ),
        max_length=NOM_MAX_LENGTH,
    ),
    "code": Query(
        None,
        description=(
            "Code INSEE (com) contenant ce texte, sans tenir compte de la casse "
            "(% et _ sont des caractères comme les autres)"
        ),
        max_length=CODE_MAX_LENGTH,
    ),
    "codeDepartement": Query(
        None,
        description="Code département exact (2 caractères, 3 en outre-mer : 97x, 98x)",
        max_length=CODE_MAX_LENGTH,
    ),
    "date_debut": Query(
        None,
        description=(
            "Début de la période (AAAA-MM-JJ) : communes qui existaient ce jour "
            "ou après"
        ),
        pattern=DATE_PATTERN,
    ),
    "date_fin": Query(
        None,
        description=(
            "Fin de la période (AAAA-MM-JJ) : communes qui existaient ce jour ou avant"
        ),
        pattern=DATE_PATTERN,
    ),
    "limit": Query(
        None,
        ge=1,
        description="Nombre maximum de résultats (tous par défaut, 50 avec nom)",
    ),
    "offset": Query(0, ge=0, description="Offset pour la pagination"),
}


def reject_unknown_history_params(request: Request) -> None:
    """
    400 pour un paramètre inconnu : sans cela, un nom mal écrit (codeDebut
    pour date_debut) est ignoré et la réponse contient toutes les lignes.
    """
    unknown = sorted(set(request.query_params) - set(COMMUNES_HISTORY_PARAMS))
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Paramètre(s) inconnu(s) : {', '.join(unknown)}. "
                f"Paramètres acceptés : {', '.join(COMMUNES_HISTORY_PARAMS)}."
            ),
        )


class CommuneHistorySchema(BaseModel):
    """Ligne de l'historique des communes (colonnes du fichier INSEE)."""

    typecom: str = Field(..., description="Type de commune (COM, ARM)")
    com: str = Field(..., description="Code INSEE de la commune")
    code_departement: str = Field(
        ...,
        description="Code département : 3 premiers caractères de com en 97 et 98, 2 sinon",
    )
    tncc: Optional[str] = Field(None, description="Type de nom en clair (article)")
    ncc: Optional[str] = Field(None, description="Nom en clair (majuscules)")
    nccenr: Optional[str] = Field(None, description="Nom en clair (typographie riche)")
    libelle: str = Field(..., description="Nom en clair, avec article")
    date_debut: str = Field(..., description="Premier jour de validité (AAAA-MM-JJ)")
    date_fin: Optional[str] = Field(
        None,
        description=(
            "Jour du changement qui met fin à la ligne (AAAA-MM-JJ) ; null : "
            "la commune existe encore"
        ),
    )
    score: Optional[float] = Field(
        None,
        validation_alias="_score",
        serialization_alias="_score",
        description="Pertinence de la recherche par nom (TF-IDF, comme les autres listes)",
    )


def parse_day(value: Optional[str], name: str) -> Optional[str]:
    """Date AAAA-MM-JJ (format vérifié par Query) : 422 si le jour n'existe pas."""
    if value is None:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail=f"{name} : date invalide {value!r} (format AAAA-MM-JJ).",
        )


def history_row_json_sql(score_sql: Optional[str] = None) -> str:
    """Objet JSON d'une ligne (colonnes de la sous-requête « c »)."""
    pairs = [(column, f"c.{column}") for column in HISTORY_COLUMNS]
    if score_sql is not None:
        pairs.append(("_score", score_sql))
    return json_object_sql(pairs)


def list_communes_history(
    db: Session,
    *,
    nom: Optional[str] = None,
    code: Optional[str] = None,
    code_departement: Optional[str] = None,
    date_debut: Optional[str] = None,
    date_fin: Optional[str] = None,
    limit: Optional[int] = None,
    offset: int = 0,
) -> str:
    """
    Lignes de l'historique qui existaient au moins un jour de la période
    [date_debut, date_fin] (une borne absente : pas de limite de ce côté),
    filtrées par nom, code (com contenant ce texte, casse ignorée) et
    code_departement (exact) ; JSON construit par SQLite.

    date_fin de la table est le jour du changement : la ligne n'existe plus ce
    jour-là (comparée par >), date_debut est son premier jour (<=).
    """
    debut = parse_day(date_debut, "date_debut")
    fin = parse_day(date_fin, "date_fin")
    if debut is not None and fin is not None and debut > fin:
        raise HTTPException(
            status_code=400,
            detail="date_debut doit être antérieure ou égale à date_fin.",
        )
    nom_query = normalize_nom_query(nom)

    params: dict = {}
    where = " WHERE 1=1"
    if code is not None:
        # Recherche littérale (instr, pas LIKE : % et _ ne sont pas des
        # jokers), sans tenir compte de la casse (2a004 trouve 2A004).
        where += " AND instr(upper(com), upper(:code)) > 0"
        params["code"] = code
    if code_departement is not None:
        where += " AND code_departement = :code_departement"
        params["code_departement"] = code_departement
    if fin is not None:
        where += " AND date_debut <= :periode_fin"
        params["periode_fin"] = fin
    if debut is not None:
        where += " AND (date_fin IS NULL OR date_fin > :periode_debut)"
        params["periode_debut"] = debut
    columns = ", ".join(("id", "nom_recherche", *HISTORY_COLUMNS))

    if nom_query is None:
        params["limit"] = -1 if limit is None else limit
        params["offset"] = offset
        rows = db.execute(
            text(
                f"SELECT {history_row_json_sql()} FROM "
                f"(SELECT {columns} FROM {HISTORY_TABLE}{where} "
                "ORDER BY com, date_debut LIMIT :limit OFFSET :offset) AS c "
                "ORDER BY c.com, c.date_debut"
            ),
            params,
        ).fetchall()
        return json_array_text(rows)

    rows = nom_search_rows(
        db,
        collection=HISTORY_TABLE,
        table=HISTORY_TABLE,
        key_column="id",
        where=where,
        columns=columns,
        row_json_sql=history_row_json_sql(NOM_SCORE_SQL),
        params=params,
        nom=nom,
        nom_query=nom_query,
        limit=nom_search_limit(limit),
        offset=offset,
        index="history_nom_",
    )
    return json_array_text(rows)
