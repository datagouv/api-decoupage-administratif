"""
Recherche par nom (nom=) avec score de pertinence, en SQL seulement.

Même calcul que l'API historique (api-geo : lunr 1.0, TF-IDF et similarité
cosinus, mots de la requête étendus aux mots indexés qui commencent par eux,
boost=population multiplie le score par 1 + population / 100000) : mêmes
résultats et mêmes _score (à l'arrondi flottant près). Voir SCORING_LEGACY.md.

Tables (build_data/sql/, construites par build_data/7_load_into_spatialite.py) :
char_fold, et les tables de mots d'un index : nom_postings, nom_idf, nom_norm
(listes de l'API) ou history_nom_* (/historique_communes, sans population).

Différences voulues avec l'API historique :
- nom exact en tête : comparé à la requête normalisée (normalize_string),
  quelle que soit sa casse ou ses accents (l'API historique compare le nom
  normalisé à la requête brute : « paris » met Paris en tête, « Paris » non) ;
- requête de 1 ou 2 lettres : nom exact seulement ; sans lettre : 400 ;
- limit par défaut de 50 avec nom=.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.normalize_string import normalize_string

# Requête normalisée (lettres a-z seulement, voir normalize_string) : en
# dessous de NOM_MIN_LENGTH lettres, égalité exacte seulement (16 communes ont
# un nom de 1 ou 2 lettres : Y, Eu, Oz...) ; aucune lettre : 400.
NOM_MIN_LENGTH = 3
# limit par défaut d'une recherche par nom (les listes sans nom= ne sont pas
# limitées : les grosses réponses sont gérées par un cache).
NOM_DEFAULT_LIMIT = 50

# Lignes classées de la collection :nom_collection pour la requête brute :nom,
# ranked(code, score). Étapes, comme lunr 1.0 :
# 1. chars, split, q : découpage de la requête (char_fold, mots séparés par
#    les espaces, d'/l' retirés en tête de mot) ; q(i, w) = i-ème mot ;
# 2. exp : chaque mot étendu aux mots indexés qui commencent par lui (plage
#    sur la clé de nom_idf), poids idf × (1 si égal, sinon
#    1 / ln(max(3, écart de longueur))) / nombre de mots ; k = rang du mot
#    indexé parmi ses doublons (un mot atteint par deux mots de la requête
#    compte deux fois dans la norme, une seule dans le produit scalaire) ;
# 3. scored : une passe sur les postings de ces mots ; un nom doit contenir
#    un mot de chaque mot de la requête ;
# 4. ranked : produit scalaire / (norme de la requête × norme du nom), et la
#    population du nom (boost=population), lue dans nom_norm.
# CROSS JOIN et MATERIALIZED fixent le plan (sinon SQLite parcourt tous les
# postings ou toute la vue : 30-40 ms au lieu de 1,5 ms).
_NOM_RANKED_CTE_TEMPLATE = """
chars(pos, out) AS (
  SELECT 0, ''
  UNION ALL
  SELECT pos + 1, out || coalesce(
           (SELECT f FROM char_fold WHERE c = substr(:nom, pos + 1, 1)), '#')
  FROM chars WHERE pos < length(:nom)
),
split(rest, word) AS (
  SELECT ltrim(' ' || (SELECT out FROM chars WHERE pos = length(:nom)) || ' '), NULL
  UNION ALL
  SELECT ltrim(substr(rest, instr(rest, ' '))), substr(rest, 1, instr(rest, ' ') - 1)
  FROM split WHERE rest <> ''
),
q(i, w) AS MATERIALIZED (
  SELECT row_number() OVER (), w FROM (
    SELECT replace(replace(
             CASE WHEN word GLOB '[dl]''*' THEN substr(word, 3) ELSE word END,
             '''', ''), '#', '') AS w
    FROM split WHERE word IS NOT NULL
  ) WHERE w <> ''
),
exp AS MATERIALIZED (
  SELECT i, word, idf, qv, row_number() OVER (PARTITION BY word ORDER BY i) AS k
  FROM (
    SELECT q.i, x.word, x.idf,
           x.idf * (CASE WHEN x.word = q.w THEN 1.0
                         ELSE 1.0 / ln(max(3, length(x.word) - length(q.w))) END)
                 / (SELECT count(*) FROM q) AS qv
    FROM q JOIN __idf__ x
      ON x.collection = :nom_collection AND x.word >= q.w AND x.word < q.w || '{'
  )
),
scored AS (
  SELECT p.code, count(DISTINCT e.i) AS matched,
         sum(CASE WHEN e.k = 1 THEN e.qv * p.tf * e.idf ELSE 0 END) AS dot
  FROM exp e CROSS JOIN __postings__ p
    ON p.collection = :nom_collection AND p.word = e.word
  GROUP BY p.code
),
ranked(code, score, population) AS MATERIALIZED (
  SELECT s.code, s.dot / ((SELECT sqrt(sum(qv * qv)) FROM exp) * d.norm), __population__
  FROM scored s JOIN __norm__ d ON d.collection = :nom_collection AND d.code = s.code
  WHERE s.matched = (SELECT count(*) FROM q)
)"""

# Index de recherche : préfixe des tables de mots → nom_norm a une colonne
# population (boost=population). Liste fixe : le préfixe entre dans le SQL.
NOM_INDEXES = {"nom_": True, "history_nom_": False}


def nom_ranked_cte(index: str = "nom_") -> str:
    """CTE ranked de l'index (clé de NOM_INDEXES) ; population NULL sans
    colonne population."""
    with_population = NOM_INDEXES[index]
    return (
        _NOM_RANKED_CTE_TEMPLATE.replace("__idf__", f"{index}idf")
        .replace("__postings__", f"{index}postings")
        .replace("__norm__", f"{index}norm")
        .replace("__population__", "d.population" if with_population else "NULL")
    )


NOM_RANKED_CTE = nom_ranked_cte("nom_")

# Score d'une ligne de la recherche, à passer aux expressions JSON (score_sql).
NOM_SCORE_SQL = "t.score"


def normalize_nom_query(nom: Optional[str]) -> Optional[str]:
    """
    Paramètre nom= normalisé (nom exact en tête, requêtes courtes) ; None si
    nom= est absent. HTTP 400 si la requête ne contient aucune lettre une
    fois normalisée.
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


def parse_boost(boost: Optional[str]) -> bool:
    """boost= : True pour population ; absent : False ; autre valeur : 400."""
    if boost is None or boost == "":
        return False
    if boost != "population":
        raise HTTPException(
            status_code=400,
            detail="Valeur de boost non supportée. Utilisez boost=population.",
        )
    return True


def nom_search_limit(limit: Optional[int]) -> int:
    """limit d'une recherche par nom : NOM_DEFAULT_LIMIT si absent."""
    return NOM_DEFAULT_LIMIT if limit is None else limit


def nom_search_rows(
    db: Session,
    *,
    collection: str,
    table: str,
    key_column: str,
    where: str,
    columns: str,
    row_json_sql: str,
    params: dict[str, Any],
    nom: str,
    nom_query: str,
    limit: int,
    offset: int = 0,
    boost_population: bool = False,
    join_sql: str = "",
    index: str = "nom_",
) -> list:
    """
    Recherche par nom en une requête SQL : objets JSON (première colonne) des
    lignes de table{where} trouvées, dans l'ordre : nom exact en tête (sans
    boost), score décroissant, puis key_column.

    collection : index de nom_postings ; table, key_column : la vue et sa clé
    (code de nom_postings) ; where : filtres de la liste (« WHERE ... ») ;
    columns : colonnes lues par row_json_sql (sous-requête « c »), qui lit le
    score avec NOM_SCORE_SQL. nom : requête brute (découpée en SQL) ;
    nom_query : requête normalisée (normalize_nom_query). boost_population :
    score × (1 + population / 100000), sans nom exact en tête, comme l'API
    historique. join_sql : jointures de row_json_sql sur « c ». index :
    tables de mots (clé de NOM_INDEXES) ; boost_population exige un index
    avec population.
    """
    if boost_population and not NOM_INDEXES[index]:
        raise ValueError(f"index {index} sans population : pas de boost")
    filters = f"SELECT {key_column}, nom_recherche FROM {table}{where}"
    if len(nom_query) < NOM_MIN_LENGTH:
        filters += " AND nom_recherche = :nom_query"
    if boost_population:
        score = "r.score * (1 + coalesce(r.population, 0) / 100000.0)"
        exact = "1"
    else:
        score = "r.score"
        exact = "CASE WHEN f.nom_recherche = :nom_query THEN 0 ELSE 1 END"
    # top : les seules lignes de la page (clé, score, rang), sur des colonnes
    # légères ; les objets JSON ne sont construits que pour elles.
    sql = f"""
        WITH RECURSIVE {nom_ranked_cte(index)},
        top AS MATERIALIZED (
          SELECT f.{key_column} AS code, {score} AS score, {exact} AS exact
          FROM ranked r CROSS JOIN ({filters}) AS f ON f.{key_column} = r.code
          ORDER BY exact, score DESC, f.{key_column}
          LIMIT :nom_limit OFFSET :nom_offset
        )
        SELECT {row_json_sql}
        FROM top t CROSS JOIN (SELECT {columns} FROM {table}{where}) AS c
          ON c.{key_column} = t.code
        {join_sql}
        ORDER BY t.exact, t.score DESC, t.code
    """
    return db.execute(
        text(sql),
        {
            **params,
            "nom": nom,
            "nom_query": nom_query,
            "nom_collection": collection,
            "nom_limit": limit,
            "nom_offset": offset,
        },
    ).fetchall()
