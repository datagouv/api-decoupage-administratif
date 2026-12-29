#!/bin/sh
# Régénère les fichiers de dépendances verrouillés (SECURITY.md, point 8) :
#   requirements.in      -> requirements.txt      (construction de la base + API)
#   requirements-api.in  -> requirements-api.txt  (image de l'API)
# Chaque paquet, dépendances indirectes comprises, à une version exacte avec
# ses hashes ; pip les installe avec --require-hashes (Dockerfile).
#
# requirements-api.txt est contraint par requirements.txt : la construction de
# la base et l'API ont les mêmes versions des paquets communs (shapely, sqlalchemy...).
#
# Usage :
#   sh update_requirements.sh            # garde les versions actuelles si possible
#   sh update_requirements.sh --upgrade  # passe aux dernières versions permises
# puis : sh security_scan.sh, les tests, et commit des .in et .txt.
#
# Nécessite uv (https://docs.astral.sh/uv/) ; --universal : valable sur
# Linux, macOS et Windows, Python 3.13 et plus (image python:3.13).
set -eu

UPGRADE="${1:-}"
COMMON="--universal --python-version 3.13 --generate-hashes --no-header --quiet"

# shellcheck disable=SC2086
uv pip compile $COMMON $UPGRADE requirements.in -o requirements.txt
# shellcheck disable=SC2086
uv pip compile $COMMON $UPGRADE requirements-api.in -c requirements.txt -o requirements-api.txt

for f in requirements.txt requirements-api.txt; do
    echo "$f : $(grep -c '^[a-zA-Z0-9]' "$f") paquets"
done
