-- Index de communes_simple_history (/historique_communes), après son
-- chargement par build_data/7_load_into_spatialite.py
-- (load_communes_history) :
--   - noms de l'index history_nom_ (nom=) : libelle de chaque ligne, clé id,
--     dans la table temporaire nom_source, lue ensuite par nom_words.sql
--     avec le préfixe history_nom_ ;
--   - index SQLite du nom exact, des dates, du tri par code (unique sur
--     com, date_debut) et du département.
-- Ne lit que communes_simple_history : indépendant des autres tables.

DROP TABLE IF EXISTS temp.nom_source;

CREATE TEMP TABLE nom_source AS
  SELECT 'communes_simple_history' AS collection, id AS code, libelle AS nom
  FROM communes_simple_history;

CREATE INDEX communes_simple_history_nom_recherche
  ON communes_simple_history (nom_recherche);
CREATE INDEX communes_simple_history_dates
  ON communes_simple_history (date_debut, date_fin);
-- Une seule ligne par commune et date de début : un doublon dans le
-- fichier INSEE arrête le chargement (UNIQUE constraint failed) et laisse
-- l'ancienne table en place (transaction non validée).
CREATE UNIQUE INDEX communes_simple_history_com
  ON communes_simple_history (com, date_debut);
CREATE INDEX communes_simple_history_code_departement
  ON communes_simple_history (code_departement);

ANALYZE communes_simple_history;
