# 🔄 Workflow — Installation et utilisation

## 📋 Pipeline complet (8 scripts + API)

Les scripts sont dans `build_data/` et se lancent **depuis la racine du dépôt** :
ils lisent et écrivent `raw/`, `data/` et `sources/` relativement au répertoire
courant, et importent des modules de `app/`.

```bash
python3 build_data/0_download_raw.py                            # ⓪ Fichiers originaux des sources → raw/ (seul accès réseau)
python3 build_data/1_prepare_decoupage_administratif_data.py   # ① Données tabulaires (COG, Banatic, La Poste, AOM…)
python3 build_data/2_extract_geometry_archives.py                 # ② ADMIN EXPRESS (IGN) + communes des COM → sources/
python3 build_data/3_convert_admin_express_into_geojson.py      # ③ GPKG → GeoJSON
python3 build_data/4_assemble_communes_and_mairies_from_source.py  # ④ Communes complètes, mairies, arrondissements
python3 build_data/5_simplify_geojson.py                        # ⑤ Simplification 5m (--all-levels : + 10m / 100m / 1000m)
python3 build_data/6_assemble_by_admin_units.py                 # ⑥ Départements, régions, intercos, AOM par union
python3 build_data/7_load_into_spatialite.py                    # ⑦ Chargement dans data/apigeo.db (SpatiaLite)
uvicorn app.main:app --reload                                   # ⑧ API (développement)
```

Pour lancer l’API avec une base déjà construite, voir [🐳 Docker](#-docker).

---

### Étape 0 : `0_download_raw.py` (fichiers originaux dans `raw/`)

Télécharge dans `raw/` le fichier original de chaque source, tel que publié :
COG (communes, mouvements, départements, régions), Banatic (SIREN, export des
groupements et de leurs membres), DGCL (liste et composition des EPCI à
fiscalité propre), La Poste, AOM, ADMIN EXPRESS, communes de Polynésie
française et de Nouvelle-Calédonie. Les
URL et les noms des fichiers sont dans `build_data/download_urls.py` (`SOURCES`).

Les étapes 1 à 7 ne lisent les sources que dans `raw/`
(`build_data/raw_sources.py`). Avec un `raw/` complet, le build se refait sans
réseau, même si une source a changé ou n’est plus en ligne : **archiver `raw/`
avec la base qu’il a produite** permet de la reconstruire plus tard.

- `raw/manifest.json` : URL, date de téléchargement, taille et sha256 de chaque
  fichier (la version de chaque source utilisée par le build) ;
- un fichier déjà présent n’est pas retéléchargé ; `--refresh` retélécharge
  toutes les sources, `--refresh aom cog_communes` celles nommées, et le
  script indique celles qui ont changé ; `--list` montre l’état de `raw/` ;
- `RAW_DIR` change le dossier (`raw/` par défaut) ;
- sans `BUILD_OFFLINE`, une étape qui ne trouve pas un fichier dans `raw/` le
  télécharge ; avec `BUILD_OFFLINE=1`, elle s’arrête en donnant le fichier et
  son URL.

Restaurer un `raw/` archivé puis reconstruire sans réseau :

```bash
tar -xf raw-2026-12-14.tar           # ou RAW_DIR=/chemin/vers/raw
BUILD_OFFLINE=1 python3 build_data/1_prepare_decoupage_administratif_data.py
# … puis les étapes 2 à 7 avec BUILD_OFFLINE=1
```

> Les versions précédentes gardaient certains originaux ailleurs
> (`sources/ADMIN-EXPRESS_*.7z`, `data/base-rt-aom.ods`,
> `data/intercos_membres.xlsx`). Quand l’un d’eux est
> encore là, le script affiche la commande `mv` pour le placer dans `raw/` au
> lieu de le retélécharger.

---

### Étape 1 : `1_prepare_decoupage_administratif_data.py`

Prépare toutes les données tabulaires à partir des fichiers originaux de
`raw/` (étape 0). Les fichiers produits sont toujours recalculés depuis
`raw/` : aucun fichier de `data/` ne sert de cache.

**Produit dans `data/` :**
- `communes.csv`, `arrondissements.csv`, `communes-associees-ou-deleguees.csv`
- `departements.csv`, `regions.csv`
- `siren_insee_mapping.csv`
- `intercos.csv`, `interco_members.csv`, `interco_enriched.csv`
- `aom.csv`, `aom_commune.csv`

**Enrichissements intégrés :**
- SIREN communes (Banatic)
- Intercommunalité principale par commune (Banatic)
- Codes postaux (La Poste + `assets/codes-postaux-missing.json`)
- Liste et membres des intercommunalités (résolution récursive des communes)
- AOM : autorités organisatrices de mobilité + composition communale

> **AOM** : chaque millésime (au 1/1) est une nouvelle ressource du jeu de
> données sur data.gouv.fr — constante `AOM_SOURCE_URL` dans
> `build_data/download_urls.py`, à changer chaque année. C’est le lien par
> identifiant de la ressource (`/api/1/datasets/r/<id>`) : il suit les
> nouvelles versions du même millésime (v2…), que
> `0_download_raw.py --refresh aom` récupère.

---

### Étape 2 : `2_extract_geometry_archives.py`

Extrait dans `sources/` (à la racine du dépôt) les archives de `raw/` :
- ADMIN EXPRESS de l’IGN (GeoPackage WGS84, archive 7z d’environ 600 Mo,
  décompressée en `sources/admin_express.gpkg`, ~1,1 Go) — constante
  `ADMIN_EXPRESS_URL` ;
- les communes de collectivités d’outre-mer absentes d’ADMIN EXPRESS (les 90
  d’`assets/collectivites-outremer.csv` hors 975, 977 et 978), assemblées dans
  `sources/communes-com-without-admin-express.geojson` :
  - Polynésie française (987) : communes associées de « Géographie
    administrative de la Polynésie française » (data.gouv.fr), réunies par
    commune ;
  - Nouvelle-Calédonie (988) : couche « limites_terrestres » de la DTSI
    (ArcGIS, ESRI JSON en EPSG:3163 reprojeté en EPSG:4326) ;
  - TAAF (984), Wallis-et-Futuna (986) et Clipperton (989) : géométrie nulle.
    Leurs contours venaient d’OpenStreetMap (ODbL) et ne sont plus repris.

  L’étape s’arrête si une commune attendue manque ou si un contour est
  invalide.

Les fichiers déjà extraits ne sont pas extraits de nouveau.

---

### Étape 3 : `3_convert_admin_express_into_geojson.py`

Convertit des couches du GeoPackage en GeoJSON compressés dans `data/` :
- `commune` → `communes-admin-express.geojson.gz`
- `arrondissement_municipal` → `arrondissements-columns-to-change.geojson.gz`
- `commune_associee_ou_deleguee` → `communes-deleguees-et-associees.geojson.gz`
- `collectivite_territoriale` → `collectivite_territoriale.geojson.gz`

---

### Étape 4 : `4_assemble_communes_and_mairies_from_source.py`

- `communes.geojson.gz` : communes ADMIN EXPRESS complétées par les communes
  des collectivités d’outre-mer de l’étape 2 (sans contour pour les TAAF,
  Wallis-et-Futuna et Clipperton) ;
- mairies : chefs-lieux ADMIN EXPRESS ; pour les communes des COM (point nul
  quand elles n’ont pas de contour) et les 6
  communes « mortes pour la France » (sans chef-lieu), un point intérieur de
  leur contour (`representative_point`, type `centre`) ;
- `arrondissements.geojson.gz` : arrondissements avec les colonnes harmonisées.

Les trois fichiers sont écrits directement en gzip (module `gzip` de Python,
entité par entité), sans fichier GeoJSON non compressé sur le disque.

---

### Étape 5 : `5_simplify_geojson.py`

Produit des variantes simplifiées (Douglas-Peucker, Shapely) à 5m :
`communes_5m.geojson.gz`, `arrondissements_5m.geojson.gz`,
`communes-deleguees-et-associees_5m.geojson.gz`. L’étape 7, donc l’API, ne lit
que ce niveau. `--all-levels` produit aussi les niveaux 10m, 100m et 1000m
(`communes_10m.geojson.gz`…), qui ne servent pas à la base.

---

### Étape 6 : `6_assemble_by_admin_units.py`

**Agrège** les géométries des communes simplifiées par union des membres, au
niveau 5m (avec `--all-levels`, aussi aux niveaux 10m, 100m et 1000m, que
l’étape 5 doit avoir produits avec `--all-levels`) :
- `departements_<niveau>.geojson.gz`, `regions_<niveau>.geojson.gz`
- `intercommunalites_<niveau>.geojson.gz`, et par nature juridique
  (`intercommunalites_ca_…`, `_cc_…`, `_cu_…`, `_ept_…`, `_met69_…`…)
- `aom_<niveau>.geojson.gz` (communes membres via `aom_commune.csv`)

---

### Étape 7 : `7_load_into_spatialite.py`

Charge tout dans `data/apigeo.db` (chemin modifiable avec `DB_FILE`), une base
**SpatiaLite** : l’extension `mod_spatialite` est requise (paquet Debian
`libsqlite3-mod-spatialite`, ou variable `SPATIALITE_EXTENSION`).

- Métadonnées + géométries communes (table unifiée COM/ARM/COMD/COMA), à partir
  des fichiers `*_5m.geojson.gz`
- Départements, régions, intercommunalités, **AOM**
- Associations `commune_interco_associations`, compétences `interco_commune`
- Points mairie (`communes_mairies`)
- Géométrie SpatiaLite `communes_geometries.geom` avec index spatial (R*Tree),
  pour `/communes?lat=&lon=` (ST_Within, KNN2)
- GeoJSON pré-calculé dans les tables `*_geometries` : contour, bbox, centre,
  surface. Coordonnées arrondies comme l’API historique : 6 décimales pour
  contours et bbox (contour via `shapely.set_precision`, géométrie toujours
  valide), 4 pour centre et mairie. `geom`, le WKT et la surface gardent la
  précision d’origine.
- Petites colonnes avant les grandes dans les tables `*_geometries` (voir
  `GEOMETRY_COLUMNS`) : lire surface/centre/bbox ne parcourt pas le contour
- Vues : `communes`, `departements`, `regions`, `interco`, `aom`
- Index (codes, `nom_recherche`, bbox)
- Tables de la recherche par nom (`nom=`), en SQL après les vues
  (`build_data/sql/char_fold.sql` puis `build_data/sql/nom_index.sql`) :
  `char_fold`, `nom_postings`, `nom_idf`, `nom_norm`, un index par liste de
  l’API (communes, communes associées/déléguées, départements, régions, EPCI,
  groupements, AOM). Environ 9 Mo. Elles ne lisent que les noms (et la
  population pour `boost=population`) : `--migrate-nom-index` les reconstruit
  seules, en quelques secondes. SQLite doit avoir ses fonctions
  mathématiques (`ln`, `sqrt` : Debian, image de l’API). Voir
  [SCORING_LEGACY.md](SCORING_LEGACY.md).

```bash
# Migrations partielles (sans rechargement complet)
python3 build_data/7_load_into_spatialite.py --migrate-bbox
python3 build_data/7_load_into_spatialite.py --migrate-admin-geometries
python3 build_data/7_load_into_spatialite.py --migrate-nom-index
```

> ⚠️ Cette étape demande beaucoup de mémoire : elle a été tuée par manque de
> mémoire sur une VM de 11 Go.

---

### Étape 8 : API

```bash
uvicorn app.main:app --reload
# http://localhost:8000/docs
```

En production : voir [⚙️ Configuration de l’API](#️-configuration-de-lapi).

---

## 🚀 Installation from scratch

```bash
git clone <repo>
cd api-decoupage-administratif
python3 -m venv venv
source venv/bin/activate
pip install --require-hashes -r requirements.txt
sudo apt install libsqlite3-mod-spatialite   # Debian / Ubuntu

python3 build_data/0_download_raw.py
python3 build_data/1_prepare_decoupage_administratif_data.py
python3 build_data/2_extract_geometry_archives.py
python3 build_data/3_convert_admin_express_into_geojson.py
python3 build_data/4_assemble_communes_and_mairies_from_source.py
python3 build_data/5_simplify_geojson.py
python3 build_data/6_assemble_by_admin_units.py
python3 build_data/7_load_into_spatialite.py
uvicorn app.main:app --reload
```

- `requirements.txt` : construction de la base (pandas, geopandas, fiona,
  py7zr…), l’API et `fastapi-sqlalchemy-monitor` (option de diagnostic
  `SQLALCHEMY_MONITOR_GLOBAL`).
- `requirements-api.txt` : l’API seule (image Docker de l’API).
- `requirements-dev.txt` : tests et outils (pytest, pre-commit…), non verrouillé.

Les deux premiers sont **verrouillés** : chaque paquet, dépendances indirectes
comprises, à une version exacte avec ses hashes ; pip refuse un paquet absent
ou modifié (`--require-hashes`). On ne les modifie pas à la main :

```bash
# Ajouter ou changer une dépendance : requirements.in / requirements-api.in, puis
sh update_requirements.sh             # garde les versions actuelles si possible
sh update_requirements.sh --upgrade   # passe aux dernières versions permises
sh security_scan.sh                   # vulnérabilités connues (voir plus bas)
```

`update_requirements.sh` utilise [uv](https://docs.astral.sh/uv/).

Les hooks pre-commit font de même automatiquement : si un `.in` ou un `.txt`
change, `pip-compile` régénère les deux fichiers verrouillés (le commit échoue
s’ils changent : les ajouter et recommencer), puis `pip-audit` les vérifie.

### 🔐 Vulnérabilités connues

`security_scan.sh` lance **pip-audit** et **osv-scanner** sur les deux fichiers
verrouillés, puis osv-scanner sur l’image Docker de l’API (paquets Debian et
Python). Il échoue (code 1) pour toute vulnérabilité d’un paquet Python, et
pour une vulnérabilité Debian dont le correctif est publié pour trixie : il
suffit alors de reconstruire l’image (`docker build --pull --no-cache`, ou
`docker compose -f docker-compose.yml -f docker-compose.dev.yml build --pull --no-cache api`). Les vulnérabilités Debian sans
correctif publié sont seulement comptées. Rapports dans `security-reports/`.

```bash
# Image de l'API sans base : mêmes paquets que l'image complète
docker compose -f docker-compose.yml -f docker-compose.dev.yml build api
sh security_scan.sh
IMAGE= sh security_scan.sh            # sans l’image
```

Nécessite uv, Docker et un accès réseau (bases PyPI et OSV.dev).

De nouvelles vulnérabilités sont publiées sans que rien ne change dans le
dépôt : le workflow GitHub Actions `.github/workflows/security-scan.yml` lance
`security_scan.sh` chaque lundi, à chaque changement des dépendances, du
`Dockerfile` ou du script (sur `main` et dans les pull requests), et à la
demande (onglet Actions). Un échec du workflow planifié est notifié par
GitHub ; les rapports sont dans l’artefact `security-reports`.

| Vérification | Quand | Ce qu’elle couvre |
|---|---|---|
| Hook `pip-compile` | commit qui touche `requirements*` | fichiers verrouillés à jour |
| Hook `pip-audit` | commit qui touche `requirements*.txt` | paquets Python |
| `security_scan.sh` | à la main, avant un déploiement | paquets Python (2 outils) et image Docker |
| Workflow `security-scan` | chaque semaine, changements, à la demande | idem, nouvelles vulnérabilités comprises |

---

## 🐳 Docker

Le `Dockerfile` a trois étapes :

0. **`sqlite-mmap`** : recompile le paquet Debian `libsqlite3-0` avec
   `SQLITE_MAX_MMAP_SIZE` à 1 Tio (`build_sqlite_mmap.sh`, ~6 min la première
   fois, puis en cache). L’étape suivante installe ce paquet (bloqué
   par `apt-mark hold`) avant SpatiaLite ;
1. **`api`** : l’image de l’API, sans base ;
2. **image finale** (sans `--target`) : l’étape `api` avec la base téléchargée
   depuis `DB_URL`.

La base n’est pas construite par Docker : lancer les scripts de `build_data/`
(étapes 0 à 7 ci-dessus), au besoin sur une autre machine ou par un cron, puis
publier `data/apigeo.db` à l’adresse `DB_URL`, et son sha256 à la même adresse
suivie de `.sha256`. Sur la machine qui génère la base :

```bash
(cd data && sha256sum apigeo.db > apigeo.db.sha256)
# puis envoyer apigeo.db et apigeo.db.sha256
```

Sur la machine qui construit l’image (la base n’a pas à y être) :

```bash
docker build -t api-decoupage-administratif .
docker run -p 8000:8000 api-decoupage-administratif

# Autre adresse (--build-arg DB_URL sans valeur : prise dans la variable
# d'environnement DB_URL), et vérification du fichier téléchargé avec le
# sha256 publié (s'il est introuvable, la construction n'est pas lancée)
export DB_URL=https://exemple.fr/apigeo.db
DB_SHA256="$(curl -fsS "$DB_URL.sha256")" && docker build \
  --build-arg DB_URL \
  --build-arg DB_SHA256="${DB_SHA256%% *}" \
  -t api-decoupage-administratif .
```

| Argument (`--build-arg`) | Défaut | Rôle |
|---|---|---|
| `DB_URL` | `https://dataeng-open.s3.rbx.io.cloud.ovh.net/api-decoupage-administratif/apigeo.db` | Adresse de la base |
| `DB_SHA256` | vide | sha256 attendu ; s’il diffère, la construction s’arrête. Vide : pas de vérification |

Le sha256 publié à côté de la base détecte un fichier abîmé, incomplet ou
publié sans son sha256 à jour, pas un remplacement malveillant : qui peut
changer la base à cette adresse peut aussi changer son sha256.

Une nouvelle base publiée à la même adresse est retéléchargée à la
construction suivante ; une base inchangée reste en cache. BuildKit est
nécessaire (par défaut depuis Docker 23). Prévoir au moins 10 Go de disque
libre : la base (~5 Go) est dans le cache de construction et dans l’image.

`.dockerignore` exclut `raw/`, `data/` et `sources/`.

`docker-compose.yml` lance deux services :
- **`api`** : l’image complète, avec la base téléchargée depuis `DB_URL`
  pendant la construction. `DB_URL` et `DB_SHA256` sont lus dans
  l’environnement, sinon le `Dockerfile` donne leurs valeurs par défaut. Pas de
  port publié sur l’hôte ;
- **`nginx`** (`nginx:1.30.8-alpine`) sur le port **8000** : cache de toutes
  les réponses, limites par IP. Configuration dans
  `nginx/templates/default.conf.template`, détails dans [NGINX.md](NGINX.md).

```bash
docker compose up -d --build
# Nouvelle base publiée : la télécharger, et changer de cache
DATA_VERSION=2026-12-09 docker compose up -d --build
nginx/warm_cache.sh                            # préchauffe les grosses réponses
```

Pour le développement, `docker-compose.dev.yml` remplace la base téléchargée
par `data/apigeo.db`, construite en local et montée en lecture seule. Le
fichier doit exister : sinon Docker crée un dossier vide à sa place.

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
```

| Variable (nginx) | Défaut | Rôle |
|---|---|---|
| `DATA_VERSION` | `dev` | Préfixe de la clé de cache et ETag des réponses (`W/"<DATA_VERSION>"`, nginx répond 304 à `If-None-Match`) : le changer à chaque nouvelle base, et à chaque version du code qui change des réponses (sinon les anciennes restent servies jusqu’à `NGINX_CACHE_VALID`, et les clients gardent leur copie) |
| `NGINX_CACHE_MAX_SIZE` | `20g` | Taille maximale du cache (volume `nginx_cache`) |
| `NGINX_CACHE_VALID` | `30d` | Durée de vie d’une entrée |
| `NGINX_CLIENT_MAX_AGE` | `3600` | `Cache-Control` envoyé aux clients, en secondes |
| `NGINX_RATE_LIMIT` / `NGINX_RATE_BURST` | `20r/s` / `100` | Débit par IP des requêtes absentes du cache, puis 429 |
| `NGINX_CONN_PER_IP` | `20` | Connexions simultanées par IP, puis 429 |

Chaque réponse porte un en-tête `X-Cache-Status` (`HIT`, `MISS`…).

Sécurité des conteneurs (voir `SECURITY.md`, point 11) : l’API tourne avec un
utilisateur sans privilèges (UID 10001) ; dans compose, les deux conteneurs
ont un système de fichiers en lecture seule, `no-new-privileges` et aucune
capability Linux (nginx garde `CHOWN`, `SETGID`, `SETUID` pour lancer ses
workers). Les images de base sont épinglées par digest : pour en changer,
`docker buildx imagetools inspect <image>` donne le nouveau digest.

---

## 🔄 Mise à jour des données

```bash
python3 build_data/reset_database.py   # supprime data/apigeo.db
python3 build_data/0_download_raw.py --refresh   # nouvelles versions des sources dans raw/
python3 build_data/1_prepare_decoupage_administratif_data.py
python3 build_data/2_extract_geometry_archives.py
python3 build_data/3_convert_admin_express_into_geojson.py
python3 build_data/4_assemble_communes_and_mairies_from_source.py
python3 build_data/5_simplify_geojson.py
python3 build_data/6_assemble_by_admin_units.py
python3 build_data/7_load_into_spatialite.py
```

Pour l’image Docker complète : publier ensuite `data/apigeo.db` à l’adresse
`DB_URL`, puis relancer `docker build` (voir [🐳 Docker](#-docker)).

Pour l’AOM seulement (nouveau millésime RT) : mettre à jour `AOM_SOURCE_URL`,
lancer `python3 build_data/0_download_raw.py --refresh aom`, puis le script 1
et les étapes 6 → 7.

Après chaque reconstruction, les premières requêtes sont lentes (cache disque
froid) : avec docker compose, changer `DATA_VERSION` puis lancer
`nginx/warm_cache.sh` (voir `NGINX.md`).

---

## ⚙️ Configuration de l’API

Variables d’environnement :

| Variable | Défaut | Rôle |
|---|---|---|
| `DB_FILE` | `data/apigeo.db` | Base SQLite / SpatiaLite |
| `SPATIALITE_EXTENSION` | `mod_spatialite` | Extension chargée à chaque connexion |
| `WEB_CONCURRENCY` | 1 (4 dans le `Dockerfile`) | Nombre de processus uvicorn |
| `UVICORN_LIMIT_CONCURRENCY` | aucune (100 dans le `Dockerfile`) | Par processus : au-delà, 503 immédiat |
| `SQLITE_QUERY_TIMEOUT` | 60 | Durée maximale d’une requête SQL en secondes (0 : sans limite) ; au-delà, 503 |
| `PROFILING` | false | Profilage cProfile, écrit à l’arrêt dans `PROFILING_FILE` |
| `PROFILING_FILE` | `/tmp/output.pstats` | Fichier du profil (`PROFILING`) |
| `SQLALCHEMY_MONITOR_GLOBAL` | false | Statistiques SQL par requête (nécessite `requirements.txt`) |
| `SQLALCHEMY_MONITOR_EACH` | false | Journalise chaque requête SQL |

Les trois options de diagnostic (`PROFILING`, `SQLALCHEMY_MONITOR_*`) ne sont pas faites pour la production :
chacune activée est signalée par un avertissement au démarrage (voir `SECURITY.md`, point 5).

Fonctionnement :
- Les endpoints sont synchrones (`def`) : FastAPI les exécute dans son pool de
  40 threads, et les requêtes SQLite tournent en parallèle. Le pool SQLAlchemy
  a 40 connexions (`DB_POOL_SIZE`), une par thread.
- `PRAGMA mmap_size` vaut la taille de la base : elle est lue directement dans
  le cache du système, partagé par toutes les connexions. La libsqlite3 de
  Debian plafonne cette valeur à 2 Go (un avertissement est journalisé) ; les
  images Docker utilisent une libsqlite3 recompilée sans ce plafond
  (`build_sqlite_mmap.sh`, à relancer aussi pour une installation hors Docker).
  Après une mise à jour de sécurité de sqlite3 dans Debian, reconstruire
  l’image (`docker build --pull --no-cache`).
- Les réponses JSON sont construites par SQLite (`json_object`) et renvoyées
  telles quelles, compressées en gzip (niveau 1) si le client l’accepte.
- `HEAD` est accepté partout (traité comme `GET`, sans corps) ; CORS ouvert à
  toute origine (`*`), préflight compris (voir [HEAD-PREFLY.md](HEAD-PREFLY.md)).

---

## 🎯 Endpoints API

### Communes
- `GET /communes`, `GET /communes/{code}`
- `GET /communes_associees_deleguees`, `GET /communes_associees_deleguees/{code}`
- `?lat=&lon=` : commune au point (recherche spatiale SpatiaLite)

### Départements / Régions
- `GET /departements`, `GET /departements/{code}`, `GET /departements/{code}/communes`
- `GET /regions`, `GET /regions/{code}`, `GET /regions/{code}/departements`, `GET /regions/{code}/communes`

### EPCI (`/epcis`)
- `GET /epcis`, `GET /epcis/{code}`
- Filtre `type` : CA, CU, CC, MET69, METRO
- `GET /epcis/{code}/communes` — `?fields=competences` (table `interco_commune`)

### Groupements (`/groupement_collectivites_territoriales`)
- `GET /groupement_collectivites_territoriales`, `GET /groupement_collectivites_territoriales/{code}`
- Tous types d’intercommunalités (CC, SIVOM, etc.) — `?type=`
- `GET /groupement_collectivites_territoriales/{code}/communes` — `?fields=competences`

### AOM (`/aom`)
- `GET /aom`, `GET /aom/{code}`, `GET /aom/{code}/communes`

### Divers
- `GET /stats`, `GET /health`

### Paramètres communs
- `fields` : `centre`, `contour`, `bbox`, `mairie`, `surface`, `population`,
  `membres_siren`, etc. Valeurs séparées par des virgules ou répétées
  (`fields=a,b` ou `fields=a&fields=b`, de même pour `type` et `zone`).
- `format=geojson` et `geometry=` (`centre`, `contour`, `bbox`, `mairie`) sur
  tous les endpoints de liste.
- `limit` (1–1000) et `offset`. Sans `limit`, les listes sont complètes.
- **Recherche par nom (`nom=`)**, sur tous les endpoints qui l’acceptent :
  - au plus **50** résultats sans `limit` ;
  - requête sans lettre une fois normalisée (`nom=123`, `nom=--`) : **400** ;
  - 1 ou 2 lettres : **nom exact** seulement (Y, Eu, Oz…) ;
  - 3 lettres ou plus : noms dont un mot commence par chaque mot de la
    requête, classés comme l’API historique (TF-IDF de lunr, `_score`
    identique), nom exact en tête quelle que soit la casse ;
  - `boost=population` (communes, EPCI) : score × (1 + population / 100000) ;
  - avec `lat` et `lon` : `nom` est ignoré (la commune au point) ;
  - listes imbriquées (`/departements/{code}/communes`,
    `/regions/{code}/departements`, `/epcis/{code}/communes`…) : pas de
    recherche par nom, `nom` et `boost` sont ignorés, comme l’API historique.

---

## 📈 Performance API

- GeoJSON pré-calculé à l’import et JSON construit par SQLite
- Géométries simplifiées (5m) et coordonnées arrondies (6 / 4 décimales)
- Petites colonnes avant les grandes dans les tables de géométries
- Index SQL sur les clés de filtrage, index spatial pour `lat`/`lon`

Mesures et comparaison avec l’API historique : [BENCHMARK.md](BENCHMARK.md).
Les réponses les plus lourdes sont les listes complètes avec
`format=geojson&geometry=contour` (jusqu’à 727 Mo pour
`/groupement_collectivites_territoriales`) : servies par le cache nginx en
quelques secondes au lieu de 20 à 40 s ([NGINX.md](NGINX.md)). L’API compresse
ses réponses en gzip (niveau 1, environ 2,5 fois plus petites).

---

## 📚 Documentation

- [README.md](README.md)
- [PERFORMANCE.md](PERFORMANCE.md)
- [BENCHMARK.md](BENCHMARK.md) — performances comparées à l’API historique
- [SECURITY.md](SECURITY.md) — revue de sécurité et suivi des corrections
- [NGINX.md](NGINX.md) — reverse proxy nginx et son cache
- [HEAD-PREFLY.md](HEAD-PREFLY.md) — requêtes HEAD, préflight CORS et cache
- [ENRICHISSEMENT_SIREN.md](ENRICHISSEMENT_SIREN.md)
- [ENRICHISSEMENT_EPCI.md](ENRICHISSEMENT_EPCI.md)
- [DEPARTEMENTS.md](DEPARTEMENTS.md)
- [REGIONS.md](REGIONS.md)
- `competences_mapping.json` — libellés des compétences interco

---

## 🆘 Dépannage

1. **Base corrompue** : `python3 build_data/reset_database.py` puis pipeline
   complet.
2. **Géométries manquantes** : vérifier les scripts 2 à 6, la présence de
   `sources/admin_express.gpkg` et des `data/*_5m.geojson.gz`. Les scripts se
   lancent depuis la racine du dépôt (`sources/` et `data/` y sont attendus).
3. **AOM vide** : vérifier `data/aom.csv` et `AOM_SOURCE_URL` (millésime annuel).
4. **Import errors** : `pip install -r requirements.txt` (inclut
   `python-calamine`, qui lit les fichiers Excel et ODS de l’étape 1).
5. **`SpatiaLite introuvable`** : installer `libsqlite3-mod-spatialite` ou
   définir `SPATIALITE_EXTENSION`.
6. **Étape 7 tuée (OOM)** : la construction demande beaucoup de mémoire ; la
   lancer sur une machine plus grosse.
7. **503 « La requête a dépassé le temps maximal autorisé »** : une requête SQL
   a dépassé `SQLITE_QUERY_TIMEOUT`. Sur un montage réseau (sshfs), le cache
   disque est vidé à chaque ouverture du fichier et les premières requêtes sont
   très lentes : y utiliser `SQLITE_QUERY_TIMEOUT=0`, ou placer la base sur un
   disque local.
8. **503 « Exceeded concurrency limit »** : plus de connexions ouvertes que
   `UVICORN_LIMIT_CONCURRENCY` sur un processus ; augmenter la valeur ou
   `WEB_CONCURRENCY`.
9. **429 via nginx** : limite par IP atteinte (débit des requêtes absentes du
   cache ou connexions simultanées). Pour lancer les tests à travers nginx :
   `NGINX_RATE_LIMIT=1000r/s NGINX_RATE_BURST=1000 docker compose up -d`.
