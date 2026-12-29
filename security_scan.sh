#!/bin/sh
# Recherche de vulnérabilités connues (SECURITY.md, point 9) :
#   1. pip-audit    sur requirements.txt et requirements-api.txt ;
#   2. osv-scanner  sur les mêmes fichiers (autre base : OSV) ;
#   3. osv-scanner  sur l'image Docker de l'API : paquets Debian (image de base,
#      GEOS, PROJ, SpatiaLite, libsqlite3 recompilée) et paquets Python.
#
# Échec (code 1) si :
#   - une vulnérabilité touche un paquet Python (pip-audit ou osv-scanner) ;
#   - une vulnérabilité d'un paquet Debian de l'image a un correctif publié
#     pour la version de Debian de l'image (DEBIAN_FIX_TAG, "deb13" pour
#     trixie) : une reconstruction de l'image (docker build --pull --no-cache)
#     l'installe.
# Les vulnérabilités Debian sans correctif pour cette version sont comptées
# mais ne font pas échouer le script (rien à faire avant un correctif Debian).
#
# Usage :
#   sh security_scan.sh                    # image : celle de docker-compose.dev.yml
#   IMAGE=mon-image:tag sh security_scan.sh
#   IMAGE= sh security_scan.sh             # sans l'image
#
# Nécessite uv (pour pip-audit), Docker (osv-scanner tourne dans son image
# officielle) et un accès réseau : les deux outils interrogent des bases de
# vulnérabilités en ligne (PyPI / OSV.dev). Rapports dans REPORT_DIR.
set -u

PIP_AUDIT_VERSION="${PIP_AUDIT_VERSION:-2.10.1}"
# osv-scanner v2.7.1, épinglé par digest.
OSV_SCANNER_IMAGE="${OSV_SCANNER_IMAGE:-ghcr.io/google/osv-scanner@sha256:a70ffffc2bfd33482953e5d6b64c6fcdb30239717a07b0f0d3ab2859ce3e4cde}"
IMAGE="${IMAGE-apigeo2_api:dev}"
DEBIAN_FIX_TAG="${DEBIAN_FIX_TAG:-deb13}"
REPORT_DIR="${REPORT_DIR:-security-reports}"
LOCKS="requirements.txt requirements-api.txt"

cd "$(dirname "$0")"
mkdir -p "$REPORT_DIR"
failed=0

echo "=== pip-audit $PIP_AUDIT_VERSION"
for lock in $LOCKS; do
    echo "--- $lock"
    if ! uvx "pip-audit==$PIP_AUDIT_VERSION" -r "$lock" --require-hashes \
        --disable-pip --progress-spinner off; then
        failed=1
    fi
done

echo
echo "=== osv-scanner (fichiers de dépendances)"
for lock in $LOCKS; do
    echo "--- $lock"
    # "requirements.txt:" : format du fichier, quel que soit son nom.
    if ! docker run --rm -v "$PWD:/src:ro" "$OSV_SCANNER_IMAGE" \
        scan -L "requirements.txt:/src/$lock" 2>/dev/null; then
        failed=1
    fi
done

if [ -n "$IMAGE" ]; then
    echo
    echo "=== osv-scanner (image $IMAGE)"
    if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
        echo "Image absente : la construire (docker compose -f docker-compose.yml -f docker-compose.dev.yml build api) ou IMAGE= pour ignorer."
        failed=1
    else
        tmp="$(mktemp -d)"
        docker save "$IMAGE" -o "$tmp/image.tar"
        docker run --rm -v "$tmp:/img:ro" "$OSV_SCANNER_IMAGE" \
            scan image --archive /img/image.tar --format json \
            > "$REPORT_DIR/image.json" 2>/dev/null
        docker run --rm -v "$tmp:/img:ro" "$OSV_SCANNER_IMAGE" \
            scan image --archive /img/image.tar \
            2>/dev/null | grep -vE "Starting filesystem walk|End status" \
            > "$REPORT_DIR/image.txt"
        rm -rf "$tmp"
        echo "Rapport complet : $REPORT_DIR/image.txt (et image.json)"
        if ! python3 - "$REPORT_DIR/image.json" "$DEBIAN_FIX_TAG" <<'PY'
import json
import sys

report, fix_tag = sys.argv[1], sys.argv[2]
fixable, python, unfixed = set(), set(), set()
for result in json.load(open(report)).get("results", []):
    for package in result.get("packages", []):
        info = package["package"]
        ecosystem = info.get("ecosystem", "")
        for vuln in package.get("vulnerabilities", []):
            key = (info["name"], info["version"], vuln["id"])
            if not ecosystem.startswith("Debian"):
                python.add(key)
                continue
            fixes = {
                event["fixed"]
                for affected in vuln.get("affected", [])
                for range_ in affected.get("ranges", [])
                for event in range_.get("events", [])
                if "fixed" in event
            }
            target = fixable if any(fix_tag in fix for fix in fixes) else unfixed
            target.add(key + (", ".join(sorted(fixes)),))
for title, items in (
    ("Paquets non Debian (Python...)", python),
    (f"Debian, correctif publié pour cette version ({fix_tag})", fixable),
):
    print(f"{title} : {len(items)}")
    for item in sorted(items):
        print("  ", *item)
packages = sorted({name for name, *_ in unfixed})
print(f"Debian, sans correctif pour cette version : {len(unfixed)} "
      f"({len(packages)} paquets : {', '.join(packages)})")
sys.exit(1 if fixable or python else 0)
PY
        then
            failed=1
        fi
    fi
fi

echo
if [ "$failed" = 1 ]; then
    echo "RÉSULTAT : vulnérabilités à traiter (voir ci-dessus)."
else
    echo "RÉSULTAT : rien à corriger."
fi
exit "$failed"
