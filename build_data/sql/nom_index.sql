-- Tables de mots de la recherche par nom (nom=), en SQL seulement.
-- Même calcul que l'API historique (api-geo : lunr 1.0, TF-IDF) ; la
-- recherche elle-même est dans app/nom_search.py. Voir SCORING_LEGACY.md.
--
-- Prérequis : char_fold (build_data/sql/char_fold.sql) et les vues communes,
-- departements, regions, interco et aom. Ne lit que les noms : se relance sur
-- une base existante (python build_data/7_load_into_spatialite.py
-- --migrate-nom-index). Fonctions mathématiques de SQLite requises (ln, sqrt).
--
-- collection : un index par liste de l'API, comme l'API historique (l'idf
-- dépend de la collection). code : la clé de la ligne dans sa vue.
--   nom_postings (collection, word, code, tf) : mots de chaque nom, avec leur
--                fréquence dans le nom (nombre d'occurrences / nombre de mots)
--   nom_idf (collection, word, idf)           : 1 + ln(noms / noms ayant le mot)
--   nom_norm (collection, code, norm, population) : norme du vecteur TF-IDF
--                du nom, et population (boost=population ; NULL sans
--                population) : la recherche ne lit pas les vues pour classer
--                (la population des communes est dans les lignes des
--                géométries, longues à lire)

DROP TABLE IF EXISTS nom_postings;
DROP TABLE IF EXISTS nom_idf;
DROP TABLE IF EXISTS nom_norm;

CREATE TEMP TABLE nom_source AS
  SELECT 'communes' AS collection, code_insee AS code, nom, population
  FROM communes WHERE type_commune IN ('COM', 'ARM')
  UNION ALL
  SELECT 'communes_associees_deleguees', code_insee, nom, population
  FROM communes WHERE type_commune IN ('COMA', 'COMD')
  UNION ALL
  SELECT 'departements', code_departement, nom, NULL FROM departements
  UNION ALL
  SELECT 'regions', code_region, nom, NULL FROM regions
  UNION ALL
  SELECT 'epcis', siren, nom, population FROM interco
  WHERE nature IN ('CA', 'CU', 'CC', 'MET69', 'METRO')
  UNION ALL
  SELECT 'groupements', siren, nom, population FROM interco
  UNION ALL
  SELECT 'aom', siren, nom, NULL FROM aom;
CREATE INDEX temp.nom_source_code ON nom_source (collection, code);

CREATE TABLE nom_postings (
  collection TEXT NOT NULL,
  word TEXT NOT NULL,
  code TEXT NOT NULL,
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
INSERT INTO nom_postings (collection, word, code, tf)
  SELECT k.collection, k.w, k.code, count(*) * 1.0 / l.n
  FROM kept k JOIN lengths l USING (collection, code)
  GROUP BY k.collection, k.w, k.code;

CREATE TABLE nom_idf (
  collection TEXT NOT NULL,
  word TEXT NOT NULL,
  idf REAL NOT NULL,
  PRIMARY KEY (collection, word)
) WITHOUT ROWID;

WITH docs AS (
  SELECT collection, count(DISTINCT code) AS n FROM nom_postings GROUP BY collection
)
INSERT INTO nom_idf (collection, word, idf)
  SELECT p.collection, p.word, 1 + ln(docs.n * 1.0 / count(*))
  FROM nom_postings p JOIN docs USING (collection)
  GROUP BY p.collection, p.word;

CREATE TABLE nom_norm (
  collection TEXT NOT NULL,
  code TEXT NOT NULL,
  norm REAL NOT NULL,
  population INTEGER,
  PRIMARY KEY (collection, code)
) WITHOUT ROWID;

INSERT INTO nom_norm (collection, code, norm, population)
  SELECT n.collection, n.code, n.norm, s.population
  FROM (
    SELECT p.collection, p.code, sqrt(sum((p.tf * i.idf) * (p.tf * i.idf))) AS norm
    FROM nom_postings p JOIN nom_idf i USING (collection, word)
    GROUP BY p.collection, p.code
  ) AS n
  JOIN nom_source s ON s.collection = n.collection AND s.code = n.code;

DROP TABLE nom_source;

-- Statistiques des seules nouvelles tables (un ANALYZE de toute la base
-- serait long) : le plan de la recherche en dépend.
ANALYZE char_fold;
ANALYZE nom_postings;
ANALYZE nom_idf;
ANALYZE nom_norm;
