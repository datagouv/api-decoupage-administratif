"""
Recherche par nom avec score de pertinence (inspiré api-geo : lunr + boost population).
Le score renvoyé par l'API est absolu entre 0 et 1 (_score ; 1 = égalité exacte).
"""

from __future__ import annotations

from difflib import SequenceMatcher
from typing import Optional

from fastapi import HTTPException

from app.normalize_string import normalize_string
from app.sql_params import like_contains

# Requête normalisée (lettres a-z seulement, voir normalize_string) : en
# dessous de NOM_MIN_LENGTH lettres, égalité exacte seulement (16 communes ont
# un nom de 1 ou 2 lettres : Y, Eu, Oz...) ; aucune lettre : 400.
NOM_MIN_LENGTH = 3
# limit par défaut d'une recherche par nom (les listes sans nom= ne sont pas
# limitées : les grosses réponses sont gérées par un cache).
NOM_DEFAULT_LIMIT = 50


def nom_match_score(
    query_normalized: str,
    candidate_normalized: str,
    population: Optional[float] = None,
    *,
    boost_population: bool = False,
) -> float:
    """
    Score brut de pertinence (0–1) entre requête et nom_recherche normalisés.
    """
    if not query_normalized or not candidate_normalized:
        return 0.0

    q = query_normalized
    c = candidate_normalized

    if q == c:
        base = 1.0
    elif c.startswith(q):
        base = 0.85 + 0.15 * (len(q) / max(len(c), 1))
    else:
        idx = c.find(q)
        if idx >= 0:
            base = 0.55 if idx == 0 else max(0.2, 0.5 - idx * 0.008)
        else:
            ratio = SequenceMatcher(None, q, c).ratio()
            if ratio < 0.45:
                return 0.0
            base = ratio * 0.35

    if boost_population and population:
        try:
            pop = float(population)
            if pop > 0:
                base = min(1.0, base * (1.0 + pop / 100_000.0))
        except (TypeError, ValueError):
            pass

    return round(min(1.0, max(0.0, base)), 4)


def normalize_nom_query(nom: Optional[str]) -> Optional[str]:
    """
    Paramètre nom= normalisé pour la recherche ; None si nom= est absent.
    HTTP 400 si la requête ne contient aucune lettre une fois normalisée.
    """
    if nom is None:
        return None
    nom_query = normalize_string(nom)
    if not nom_query:
        raise HTTPException(
            status_code=400,
            detail="Le paramètre nom doit contenir au moins une lettre.",
        )
    return nom_query


def nom_search_limit(limit: Optional[int]) -> int:
    """limit d'une recherche par nom : NOM_DEFAULT_LIMIT si absent."""
    return NOM_DEFAULT_LIMIT if limit is None else limit


def nom_search_sql_clause(params: dict, nom_recherche: str) -> str:
    """
    Pré-filtre SQL sur nom_recherche : sous-chaîne (équiv. à = / préfixe /
    contient), ou égalité exacte si la requête a moins de NOM_MIN_LENGTH
    lettres (« eu » trouve Eu, pas toutes les communes contenant « eu »).
    """
    if len(nom_recherche) < NOM_MIN_LENGTH:
        params["nom_exact"] = nom_recherche
        return " AND nom_recherche = :nom_exact"
    params["nom_contains"] = like_contains(nom_recherche)
    return " AND nom_recherche LIKE :nom_contains"


NOM_SEARCH_CANDIDATE_LIMIT = 500
