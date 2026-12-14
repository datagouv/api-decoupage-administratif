-- Index de recherche par nom (nom=) des listes de l'API : noms à indexer.
-- Même calcul que l'API historique (api-geo : lunr 1.0, TF-IDF) ; la
-- recherche elle-même est dans app/nom_search.py. Voir SCORING_LEGACY.md.
--
-- Étapes (build_nom_index, build_data/7_load_into_spatialite.py) :
--   1. ce fichier : table temporaire nom_source (collection, code, nom,
--      population), lue dans les vues communes, departements, regions,
--      interco et aom ;
--   2. nom_words.sql avec le préfixe nom_ : nom_postings, nom_idf, nom_norm ;
--   3. nom_population.sql : population dans nom_norm.
-- Ne lit que les noms : se relance sur une base existante
-- (python build_data/7_load_into_spatialite.py --migrate-nom-index).
--
-- collection : un index par liste de l'API, comme l'API historique (l'idf
-- dépend de la collection). code : la clé de la ligne dans sa vue.

DROP TABLE IF EXISTS temp.nom_source;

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
