-- Population des noms de l'index nom_ (boost=population), après
-- nom_index.sql et nom_words.sql : la recherche ne lit pas les vues pour
-- classer (la population des communes est dans les lignes des géométries,
-- longues à lire). NULL sans population.

ALTER TABLE nom_norm ADD COLUMN population INTEGER;

UPDATE nom_norm SET population = (
  SELECT s.population FROM nom_source s
  WHERE s.collection = nom_norm.collection AND s.code = nom_norm.code
);

DROP TABLE nom_source;

ANALYZE nom_norm;
