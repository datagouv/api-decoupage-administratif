# API Découpage Administratif (reboot) 🗺️

API REST pour accéder aux données géographiques et administratives des communes françaises et entités associées.

Basé sur le **COG INSEE**, les géométries **IGN Admin Express**, **Banatic**, **La Poste** et le référentiel **AOM** (data.gouv.fr).

**Architecture** : SQLite pur (`data/apigeo.db`) — géométries en WKT + GeoJSON pré-calculé, filtres spatiaux via Shapely au runtime (pas d’extension SpatiaLite requise).

## 🚀 Démarrage rapide

### Prérequis

- Python 3.11+
- Dépendances : `pip install --require-hashes -r requirements.txt` (construction de la base et API ;
  `requirements-api.txt` pour l’API seule). Versions exactes et hashes, générés depuis les
  fichiers `.in` par `update_requirements.sh`.

### Installation complète

Préparer l'environnement avec

```bash
uv venv venv
source venv/bin/activate
```

```bash

# 1. Installer les dépendances
uv pip install --require-hashes -r requirements.txt

# 2. Télécharger dans raw/ les fichiers originaux de toutes les sources (seul accès réseau)
python3 build_data/0_download_raw.py

# 3. Préparer les données administratives (COG, Banatic, AOM, intercos…) depuis raw/
python3 build_data/1_prepare_decoupage_administratif_data.py

# 4. Extraire les géométries IGN et assembler celles des COM (collectivités d'Outre Mer) absentes d'ADMIN EXPRESS
python3 build_data/2_extract_geometry_archives.py

# 5. Convertir depuis les GPKG en GeoJSON depuis Admin Express (commune, arrondissement_municipal, commune_associee_ou_deleguee, collectivite_territoriale")
python3 build_data/3_convert_admin_express_into_geojson.py

# 6. Assemble communes from sources AdminExpress and the COM, generate data for mairies
python3 build_data/4_assemble_communes_and_mairies_from_source.py

# 7. Simplifier les GeoJSON des communes, des arrondissements municpaux et des communes déléguées et associées, à 5m (--all-levels : aussi 10m, 100m, 1000m)
python3 build_data/5_simplify_geojson.py

# 8. Assembler les unités administratives supérieures depuis les données simplifiées des communes (régions, départements, intercommunalités, AOM)
python3 build_data/6_assemble_by_admin_units.py

# 9. Charger dans SQLite
python3 build_data/7_load_into_spatialite.py

# 10. Lancer l'API
uvicorn app.main:app --reload
```

L'API est accessible sur **http://localhost:8000**

## 📦 Avec Docker

```bash
# Lancer l'API : la base est téléchargée pendant la construction de l'image
docker compose up -d --build
```

Avec une base construite en local :

```bash
# Préparer les données (une fois)
python3 build_data/0_download_raw.py
python3 build_data/1_prepare_decoupage_administratif_data.py
python3 build_data/2_extract_geometry_archives.py
python3 build_data/3_convert_admin_express_into_geojson.py
python3 build_data/4_assemble_communes_and_mairies_from_source.py
python3 build_data/5_simplify_geojson.py
python3 build_data/6_assemble_by_admin_units.py
python3 build_data/7_load_into_spatialite.py

# Lancer l'API
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```

## 📖 Documentation

- **Swagger UI** : http://localhost:8000/docs
- **ReDoc** : http://localhost:8000/redoc
- **Workflow détaillé** : [WORKFLOW.md](WORKFLOW.md)

## 🔍 Endpoints principaux

### Communes

```bash
GET /communes
GET /communes/{code}
GET /communes_associees_deleguees
GET /communes_associees_deleguees/{code}
```

Filtres : `nom`, `codePostal`, `codeDepartement`, `departement`, `region`, `lat`/`lon`, `fields`, `limit`, `offset`.

### Départements et régions

```bash
GET /departements
GET /departements/{code}
GET /departements/{code}/communes
GET /regions
GET /regions/{code}
GET /regions/{code}/departements
GET /regions/{code}/communes
```

### EPCI et groupements

```bash
GET /epcis                          # CA, CU, CC, MET69, METRO
GET /epcis/{code}
GET /epcis/{code}/communes          # ?fields=competences
GET /groupement_collectivites_territoriales
GET /groupement_collectivites_territoriales/{code}
GET /groupement_collectivites_territoriales/{code}/communes  # ?fields=competences
```

### Statistiques

```bash
GET /stats
GET /health
```

## 🗂️ Structure du projet

```
apigeo2/
├── app/
│   ├── main.py                   # Routes FastAPI
│   ├── database.py               # Connexion SQLite
│   ├── schemas.py                # Schémas Pydantic
│   ├── entities/                 # Logique métier par entité
│   │   ├── communes.py
│   │   ├── departements.py
│   │   ├── regions.py
│   │   ├── intercommunalites.py
│   │   └── epcis.py
│   └── ...
├── data/
│   ├── *.csv                     # Métadonnées COG, intercos, AOM…
│   ├── *.geojson                 # Géométries brutes
│   ├── *_5m.geojson              # Géométries simplifiées (utilisées en base)
│   └── apigeo.db                 # Base SQLite
├── raw/                          # Fichiers originaux des sources (0_download_raw.py, manifest.json)
├── sources/                      # Géométries IGN et des COM extraites
├── 1_prepare_decoupage_administratif_data.py
├── 2_extract_geometry_archives.py
├── 3_convert_shape_into_geojson.py
├── 4_simplify_geojson.py
├── 5_load_into_spatialite.py
├── competences_mapping.json      # Libellés compétences interco
├── reset_database.py
├── docker-compose.yml            # API (base incluse dans l'image) + nginx
├── docker-compose.dev.yml        # Base locale data/apigeo.db
└── requirements.txt
```

## 💾 Base de données SQLite

### Principes

- Fichier unique `data/apigeo.db`, portable et sans serveur
- Géométries stockées en **WKT** (`geometry`) et **GeoJSON** (`geometry_geojson`) pré-calculés à l’import
- Vues SQL pour joindre métadonnées et géométries (`communes`, `departements`, `regions`, `interco`, `aom`)
- Index sur codes, `nom_recherche`, bbox des communes

### Tables principales

| Domaine | Métadonnées | Géométries | Liaisons |
|---------|-------------|------------|----------|
| Communes | `communes_metadata` | `communes_geometries` | — |
| Départements | `departements_metadata` | `departements_geometries` | — |
| Régions | `regions_metadata` | `regions_geometries` | — |
| Intercos | `interco_metadata` | `interco_geometries` | `commune_interco_associations`, `interco_commune` |
| AOM | `aom_metadata` | `aom_geometries` | `aom_commune` |

## 🔧 Scripts utilitaires

```bash
# Supprimer la base et recharger
python3 build_data/reset_database.py
python3 build_data/7_load_into_spatialite.py

# Migration bbox seule (base existante)
python3 build_data/7_load_into_spatialite.py --migrate-bbox

# Tables de la recherche par nom seules (base existante, quelques secondes)
python3 build_data/7_load_into_spatialite.py --migrate-nom-index
```

### Accès direct à la base

```bash
sqlite3 data/apigeo.db
SELECT COUNT(*) FROM communes;
SELECT siren, nom FROM aom LIMIT 5;
```

## 📊 Sources de données

- **COG INSEE** : [data.gouv.fr](https://www.data.gouv.fr/datasets/code-officiel-geographique-cog/)
- **IGN Admin Express** : [geoservices.ign.fr](https://geoservices.ign.fr/adminexpress)
- **Banatic** : [tables SIREN - INSEE](https://www.banatic.interieur.gouv.fr/ressources/document), [export des groupements et de leurs membres](https://www.banatic.interieur.gouv.fr/export)
- **DGCL** : [liste et composition des EPCI à fiscalité propre](https://www.collectivites-locales.gouv.fr/etudes-et-statistiques/acces-aux-statistiques-par-thematique/perimetre-des-intercommunalites/liste-et-composition-des-epci-fiscalite-propre) (EPCI de l'API et leurs communes ; fichiers annuels, liens et année dans `build_data/download_urls.py`)
- **La Poste** : codes postaux
- **AOM** : [liste et composition des AOM](https://www.data.gouv.fr/fr/datasets/liste-et-composition-des-autorites-organisatrices-de-la-mobilite-aom/) (fichier ODS annuel — URL à mettre à jour dans le script 1)

Licence Ouverte / Open Licence 2.0.

## 🐛 Dépannage

### Base absente ou incomplète

```bash
ls -lh data/apigeo.db
python3 build_data/7_load_into_spatialite.py
```

### Réinitialisation complète

```bash
python3 build_data/reset_database.py
python3 build_data/0_download_raw.py
python3 build_data/1_prepare_decoupage_administratif_data.py
python3 build_data/2_extract_geometry_archives.py
python3 build_data/3_convert_admin_express_into_geojson.py
python3 build_data/4_assemble_communes_and_mairies_from_source.py
python3 build_data/5_simplify_geojson.py
python3 build_data/6_assemble_by_admin_units.py
python3 build_data/7_load_into_spatialite.py
```

### Géométries manquantes

Vérifier que les scripts 3, 4, 5 et 6 ont bien produit les fichiers `*_5m.geojson` dans `data/`.

## 📚 Documentation complémentaire

- [WORKFLOW.md](WORKFLOW.md) — pipeline pas à pas
- [PERFORMANCE.md](PERFORMANCE.md) — GeoJSON pré-calculé, simplification
- [ENRICHISSEMENT_SIREN.md](ENRICHISSEMENT_SIREN.md)
- [ENRICHISSEMENT_EPCI.md](ENRICHISSEMENT_EPCI.md)
- [DEPARTEMENTS.md](DEPARTEMENTS.md)
- [REGIONS.md](REGIONS.md)

## 📄 Licence

Projet et données sources : Licence Ouverte / Open Licence 2.0.
