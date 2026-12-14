-- Tables de mots d'un index de recherche par nom (nom=), en SQL seulement.
-- Même calcul que l'API historique (api-geo : lunr 1.0, TF-IDF) ; la
-- recherche elle-même est dans app/nom_search.py. Voir SCORING_LEGACY.md.
--
-- Modèle commun à plusieurs index : build_data/7_load_into_spatialite.py
-- (nom_words_sql) remplace @prefix@ par le préfixe des tables de l'index
-- (nom_, history_nom_) et @code_type@ par le type de la clé des lignes
-- (TEXT, INTEGER), pris dans une liste fixe.
--
-- Prérequis : char_fold (build_data/sql/char_fold.sql) et une table
-- temporaire nom_source (collection, code, nom) : les noms à indexer.
-- collection : un index par liste de l'API, comme l'API historique (l'idf
-- dépend de la collection). code : la clé de la ligne dans sa table.
-- Fonctions mathématiques de SQLite requises (ln, sqrt).
--   @prefix@postings (collection, word, code, tf) : mots de chaque nom, avec
--                leur fréquence dans le nom (occurrences / nombre de mots)
--   @prefix@idf (collection, word, idf)  : 1 + ln(noms / noms ayant le mot)
--   @prefix@norm (collection, code, norm) : norme du vecteur TF-IDF du nom

DROP TABLE IF EXISTS @prefix@postings;
DROP TABLE IF EXISTS @prefix@idf;
DROP TABLE IF EXISTS @prefix@norm;

CREATE TABLE @prefix@postings (
  collection TEXT NOT NULL,
  word TEXT NOT NULL,
  code @code_type@ NOT NULL,
  tf REAL NOT NULL,
  PRIMARY KEY (collection, word, code)
) WITHOUT ROWID;

-- Découpage comme l'API historique : chaque caractère passe par char_fold
-- (un caractère absent devient '#', retiré après le test d'élision, pour
-- qu'un « " » ou une « ( » devant d'/l' ne l'empêche pas) ; mots séparés par
-- les espaces ; d'/l' en tête de mot retirés, puis les apostrophes.
WITH RECURSIVE
chars(collection, code, nom, pos, out) AS (
  SELECT collection, code, nom, 0, '' FROM nom_source WHERE nom IS NOT NULL
  UNION ALL
  SELECT collection, code, nom, pos + 1, out || coalesce(
           (SELECT f FROM char_fold WHERE c = substr(nom, pos + 1, 1)), '#')
  FROM chars WHERE pos < length(nom)
),
folded AS (
  SELECT collection, code, ' ' || out || ' ' AS s
  FROM chars WHERE pos = length(nom)
),
split(collection, code, rest, word) AS (
  SELECT collection, code, ltrim(s), NULL FROM folded
  UNION ALL
  SELECT collection, code,
         ltrim(substr(rest, instr(rest, ' '))),
         substr(rest, 1, instr(rest, ' ') - 1)
  FROM split WHERE rest <> ''
),
words AS (
  SELECT collection, code,
         replace(replace(
           CASE WHEN word GLOB '[dl]''*' THEN substr(word, 3) ELSE word END,
           '''', ''), '#', '') AS w
  FROM split WHERE word IS NOT NULL
),
kept AS (SELECT collection, code, w FROM words WHERE w <> ''),
lengths AS (
  SELECT collection, code, count(*) AS n FROM kept GROUP BY collection, code
)
INSERT INTO @prefix@postings (collection, word, code, tf)
  SELECT k.collection, k.w, k.code, count(*) * 1.0 / l.n
  FROM kept k JOIN lengths l USING (collection, code)
  GROUP BY k.collection, k.w, k.code;

CREATE TABLE @prefix@idf (
  collection TEXT NOT NULL,
  word TEXT NOT NULL,
  idf REAL NOT NULL,
  PRIMARY KEY (collection, word)
) WITHOUT ROWID;

WITH docs AS (
  SELECT collection, count(DISTINCT code) AS n FROM @prefix@postings GROUP BY collection
)
INSERT INTO @prefix@idf (collection, word, idf)
  SELECT p.collection, p.word, 1 + ln(docs.n * 1.0 / count(*))
  FROM @prefix@postings p JOIN docs USING (collection)
  GROUP BY p.collection, p.word;

CREATE TABLE @prefix@norm (
  collection TEXT NOT NULL,
  code @code_type@ NOT NULL,
  norm REAL NOT NULL,
  PRIMARY KEY (collection, code)
) WITHOUT ROWID;

INSERT INTO @prefix@norm (collection, code, norm)
  SELECT p.collection, p.code, sqrt(sum((p.tf * i.idf) * (p.tf * i.idf)))
  FROM @prefix@postings p JOIN @prefix@idf i USING (collection, word)
  GROUP BY p.collection, p.code;

-- Statistiques des seules nouvelles tables (un ANALYZE de toute la base
-- serait long) : le plan de la recherche en dépend.
ANALYZE @prefix@postings;
ANALYZE @prefix@idf;
ANALYZE @prefix@norm;
