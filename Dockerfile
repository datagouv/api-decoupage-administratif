# Trois étapes :
# 0. sqlite-mmap : recompile le paquet Debian libsqlite3-0 pour que SQLite
#    puisse mapper en mémoire toute la base (PRAGMA mmap_size, plafonné à 2 Go
#    par la libsqlite3 de Debian) ; voir build_sqlite_mmap.sh. Installé dans
#    l'étape api, sans les outils de compilation.
# 1. api : l'image de l'API, sans base. docker-compose.dev.yml la construit
#    seule (target: api) et monte une base data/apigeo.db locale : rien n'est alors
#    téléchargé.
# 2. image finale (docker build . sans --target) : l'étape api avec la base
#    téléchargée depuis DB_URL (~5 Go).
#
# La base est construite hors de Docker, par les scripts de build_data/
# (WORKFLOW.md), puis publiée à l'adresse DB_URL.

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
# Étape 1 : image de l'API, sans base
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

# Dossier de la base, créé ici en 755 : l'étape 2 le créerait avec le mode de
# son ADD --chmod=644, et l'utilisateur de l'API ne pourrait pas y entrer.
RUN mkdir -m 755 data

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
# Étape 2 : image complète, API + base téléchargée
# ---------------------------------------------------------------------------
FROM api

# Adresse de la base. Pour en utiliser une autre, définie dans la variable
# d'environnement DB_URL : docker build --build-arg DB_URL .
ARG DB_URL=https://dataeng-open.s3.rbx.io.cloud.ovh.net/api-decoupage-administratif/apigeo.db
# Facultatif : sha256 attendu de la base, calculé sur la machine qui l'a
# générée (WORKFLOW.md) ; s'il diffère, la construction s'arrête. Vide : pas
# de vérification.
ARG DB_SHA256=

# BuildKit interroge DB_URL à chaque construction et ne retélécharge la base
# que si elle a changé (ETag). --chmod : un fichier téléchargé par ADD est en
# 600, illisible pour l'utilisateur de l'API.
ADD --checksum=${DB_SHA256:+sha256:}${DB_SHA256} --chmod=644 ${DB_URL} /app/data/apigeo.db
