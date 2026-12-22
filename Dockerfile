# Quatre étapes :
# 0. sqlite-mmap : recompile le paquet Debian libsqlite3-0 pour que SQLite
#    puisse mapper en mémoire toute la base (PRAGMA mmap_size, plafonné à 2 Go
#    par la libsqlite3 de Debian) ; voir build_sqlite_mmap.sh. Installé dans
#    les étapes build-data et api, sans les outils de compilation.
# 1. build-data : construit data/apigeo.db en lançant dans l'ordre les scripts
#    de build_data/ (téléchargement dans raw/ des sources COG, Banatic,
#    La Poste, IGN, Polynésie française, Nouvelle-Calédonie... puis
#    conversion, simplification et chargement
#    SpatiaLite, sans accès réseau).
# 2. api : l'image de l'API, sans base. docker-compose.yml la construit seule
#    (target: api) et monte une base data/apigeo.db construite en local :
#    l'étape 1 n'est alors pas exécutée.
# 3. image finale (docker build . sans --target) : l'étape api avec la base
#    copiée depuis l'étape 1. Sources et fichiers intermédiaires (plusieurs
#    dizaines de Go) n'y entrent pas.
#
# Ressources de la machine qui construit : l'étape 1 demande beaucoup de
# mémoire (7_load_into_spatialite.py a été tué par manque de mémoire sur une
# VM de 11 Go) et d'espace disque (~25 Go : sources, GeoJSON intermédiaires,
# base). Elle a besoin d'accès réseau pour 0_download_raw.py (sources) ;
# les scripts suivants lisent raw/ (BUILD_OFFLINE=1).
#
# Les téléchargements sont dans le cache de couches de Docker : pour
# reconstruire la base avec des données à jour, changer DATA_VERSION
# (docker build --build-arg DATA_VERSION=2026-12-09 .) ou --no-cache.

# trixie : SpatiaLite 5.1 (KNN2, utilisé par /communes?lat=&lon=)
# Épinglée par digest (index multi-architecture) : le tag peut changer entre
# deux constructions. Les mises à jour Debian arrivent quand même par
# apt-get upgrade ; pour changer d'image de base, prendre le nouveau digest :
#   docker buildx imagetools inspect python:3.13-slim-trixie | grep -m1 Digest
ARG PYTHON_IMAGE=python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

# ---------------------------------------------------------------------------
# Étape 0 : libsqlite3-0 recompilé (SQLITE_MAX_MMAP_SIZE au-delà de 2 Go)
# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS sqlite-mmap

# Limite de PRAGMA mmap_size, en octets (défaut du script : 1 Tio).
ARG SQLITE_MAX_MMAP_SIZE=0x10000000000

COPY build_sqlite_mmap.sh /tmp/build_sqlite_mmap.sh
# Paquets .deb dans /debs, non installés ici (~6 min, puis en cache).
RUN SQLITE_MAX_MMAP_SIZE="${SQLITE_MAX_MMAP_SIZE}" INSTALL_LIBSQLITE=0 OUT_DIR=/debs \
    sh /tmp/build_sqlite_mmap.sh

# ---------------------------------------------------------------------------
# Étape 1 : construction de data/apigeo.db
# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS build-data

# libsqlite3-0 recompilé (étape 0), bloqué pour qu'apt ne le remplace pas ;
# installé avant SpatiaLite, qui l'utilise. Même bibliothèque que l'API.
# SpatiaLite : 7_load_into_spatialite.py crée une base SpatiaLite
# (InitSpatialMetadata). GDAL, GEOS et PROJ viennent des wheels Python
# (pyogrio, fiona, shapely, pyproj).
# apt-get upgrade : mises à jour de sécurité Debian publiées après l'image de
# base (security_scan.sh les signale) ; libsqlite3-0, bloqué, n'est pas touché.
# libexpat1 : requis par fiona (sinon fourni seulement via SpatiaLite).
COPY --from=sqlite-mmap /debs/libsqlite3-0_*.deb /tmp/
RUN dpkg -i /tmp/libsqlite3-0_*.deb && apt-mark hold libsqlite3-0 \
    && rm /tmp/libsqlite3-0_*.deb \
    && apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
    libexpat1 \
    libsqlite3-mod-spatialite \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
ENV DB_FILE=/build/data/apigeo.db

WORKDIR /build

# requirements.txt : versions exactes et hashes (update_requirements.sh), API
# comprise ; pip refuse tout paquet absent ou dont le hash diffère.
COPY requirements.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements.txt

# Les scripts lisent assets/ et importent app/ (normalize_string, géométries) ;
# ils s'exécutent depuis /build (chemins data/ et sources/ relatifs).
COPY assets ./assets
COPY app ./app
COPY build_data ./build_data

# Invalide le cache des étapes suivantes (nouveaux téléchargements).
ARG DATA_VERSION=unset
RUN echo "DATA_VERSION=${DATA_VERSION}" && mkdir -p data sources raw

# Une couche par script : si un script échoue, les précédents restent en cache
# et la reconstruction repart de celui-là. Seul 0_download_raw.py accède au
# réseau : les scripts suivants lisent raw/, et s'arrêtent s'il y manque un
# fichier au lieu de le télécharger.
RUN python build_data/0_download_raw.py
ENV BUILD_OFFLINE=1
RUN python build_data/1_prepare_decoupage_administratif_data.py
RUN python build_data/2_extract_geometry_archives.py
RUN python build_data/3_convert_admin_express_into_geojson.py
RUN python build_data/4_assemble_communes_and_mairies_from_source.py
RUN python build_data/5_simplify_geojson.py
RUN python build_data/6_assemble_by_admin_units.py
RUN python build_data/7_load_into_spatialite.py && ls -l data/apigeo.db

# ---------------------------------------------------------------------------
# Étape 2 : image de l'API, sans base
# ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS api

# libsqlite3-0 recompilé (étape 0) : app/database.py mappe toute la base
# (PRAGMA mmap_size = taille du fichier), au-delà des 2 Go de Debian. Bloqué
# pour qu'apt ne le remplace pas ; une mise à jour de sécurité de sqlite3
# demande de reconstruire l'image (docker build --no-cache, ou --pull).
# Libs runtime pour shapely/pyproj, et SpatiaLite (ST_Within / KNN2 sur
# communes_geometries.geom, créée par build_data/7_load_into_spatialite.py)
# apt-get upgrade : mises à jour de sécurité Debian publiées après l'image de
# base (security_scan.sh les signale) ; libsqlite3-0, bloqué, n'est pas touché.
COPY --from=sqlite-mmap /debs/libsqlite3-0_*.deb /tmp/
RUN dpkg -i /tmp/libsqlite3-0_*.deb && apt-mark hold libsqlite3-0 \
    && rm /tmp/libsqlite3-0_*.deb \
    && apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
    libgeos-c1t64 \
    libproj25 \
    libsqlite3-mod-spatialite \
    && rm -rf /var/lib/apt/lists/*

ENV DB_FILE=/app/data/apigeo.db
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Versions exactes et hashes (update_requirements.sh) : pip refuse tout paquet
# absent du fichier ou dont le hash diffère.
COPY requirements-api.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements-api.txt

COPY app ./app

# Utilisateur sans privilèges, UID/GID numériques fixes (vérifiables par
# runAsNonRoot sous Kubernetes). Le code et les paquets restent à root :
# l'API ne peut pas les modifier. Elle lit la base (lisible par tous) et
# n'écrit que dans /tmp (PROFILING).
RUN groupadd --system --gid 10001 apigeo \
    && useradd --system --uid 10001 --gid 10001 --no-create-home \
       --home-dir /nonexistent --shell /usr/sbin/nologin apigeo
USER 10001:10001

# Processus uvicorn (chacun avec sa boucle d'événements et son pool de
# threads). uvicorn lit WEB_CONCURRENCY à défaut de --workers : à ajuster au
# nombre de cœurs au déploiement (docker run -e WEB_CONCURRENCY=...).
ENV WEB_CONCURRENCY=4
# Par worker : au-delà de 100 connexions ouvertes (inactives en keep-alive
# comprises) ou requêtes en cours, uvicorn répond 503 tout de suite au lieu de
# les empiler. Derrière un reverse proxy, garder cette valeur au-dessus du
# nombre de connexions qu'il maintient ouvertes vers chaque worker.
ENV UVICORN_LIMIT_CONCURRENCY=100
# Durée maximale d'une requête SQL en secondes (app/database.py, 0 : sans limite).
ENV SQLITE_QUERY_TIMEOUT=60

EXPOSE 8000

ENTRYPOINT ["uvicorn"]

CMD ["app.main:app", "--host", "0.0.0.0", "--port", "8000"]

# ---------------------------------------------------------------------------
# Étape 3 : image complète, API + base construite à l'étape 1
# ---------------------------------------------------------------------------
FROM api

COPY --from=build-data /build/data/apigeo.db /app/data/apigeo.db
