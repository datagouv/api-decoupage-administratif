#!/bin/sh
# Préchauffe le cache nginx après un déploiement (nouvelle base ou nouveau
# DATA_VERSION) : demande les réponses les plus lourdes, une par une, pour que
# les premiers utilisateurs ne les attendent pas.
#
# Usage : nginx/warm_cache.sh [URL de base]   (défaut : http://localhost:8000)
set -u
BASE_URL="${1:-http://localhost:8000}"

for path in \
    /communes /communes_associees_deleguees /departements /regions /epcis \
    /groupement_collectivites_territoriales /aom
do
    for query in "" "?format=geojson&geometry=contour" "?fields=contour" \
                 "?format=geojson" "?format=geojson&geometry=centre"
    do
        curl -sS -o /dev/null --compressed --max-time 600 \
            -w "%{http_code} %{time_total}s cache=%header{x-cache-status} ${path}${query}\n" \
            "${BASE_URL}${path}${query}"
    done
done
