#!/bin/sh
# Recompile le paquet Debian de SQLite avec une limite mmap plus haute.
#
# Pourquoi : SQLite plafonne PRAGMA mmap_size à SQLITE_MAX_MMAP_SIZE, fixé à la
# compilation. Debian ne le définit pas, donc SQLite prend sa valeur par défaut,
# 0x7fff0000 (2 Go) : sur la base de 4,6 Go, seuls 2 Go sont mappés (avertissement
# "mmap_size plafonné par SQLite" de app/database.py).
#
# Paquets : paquet source "sqlite3", paquet binaire "libsqlite3-0"
# (/lib/x86_64-linux-gnu/libsqlite3.so.0). C'est la bibliothèque qu'utilisent le
# module sqlite3 de Python des images python:*-slim-trixie et
# libsqlite3-mod-spatialite : les remplacer suffit, sans recompiler Python.
#
# Ce que fait le script (en root, sur Debian trixie, par exemple dans un
# RUN de Dockerfile) :
#   1. active les dépôts de sources (deb-src) ;
#   2. installe les outils et les dépendances de compilation de sqlite3 ;
#   3. télécharge et extrait les sources Debian de sqlite3 ;
#   4. ajoute -DSQLITE_MAX_MMAP_SIZE à debian/rules (patch) ;
#   5. ajoute une entrée au debian/changelog : version locale "+mmap1", plus
#      haute que celle de Debian, pour qu'apt ne la remplace pas ;
#   6. compile les paquets binaires (dpkg-buildpackage) ;
#   7. copie les .deb dans OUT_DIR et, si INSTALL_LIBSQLITE=1, installe libsqlite3-0 et
#      le bloque (apt-mark hold) ;
#   8. vérifie la limite effective avec Python.
#
# Usage :
#   sh build_sqlite_mmap.sh
#   SQLITE_MAX_MMAP_SIZE=0x1000000000 OUT_DIR=/debs INSTALL_LIBSQLITE=0 sh build_sqlite_mmap.sh
#
# Attention : une mise à jour de sécurité Debian de sqlite3 (+deb13u3...) ne
# sera pas appliquée tant que le paquet est bloqué : relancer ce script sur la
# nouvelle version (il prend toujours la version courante des dépôts).
set -eu

# Limite en octets. 1 Tio : bien au-delà de la base ; SQLite ne mappe jamais
# plus que la taille du fichier. La valeur effective reste celle de
# PRAGMA mmap_size (app/database.py) ; le défaut (SQLITE_DEFAULT_MMAP_SIZE=0,
# pas de mmap sans PRAGMA) ne change pas.
SQLITE_MAX_MMAP_SIZE="${SQLITE_MAX_MMAP_SIZE:-0x10000000000}"
BUILD_DIR="${BUILD_DIR:-/tmp/sqlite-build}"
OUT_DIR="${OUT_DIR:-/tmp/sqlite-debs}"
INSTALL_LIBSQLITE="${INSTALL_LIBSQLITE:-1}"
# INSTALL est lu par ./configure comme chemin du programme install : une
# valeur héritée de l'environnement casserait "make install".
unset INSTALL
LOCAL_SUFFIX="${LOCAL_SUFFIX:-+mmap1}"

export DEBIAN_FRONTEND=noninteractive

# --- 1. Dépôts de sources ----------------------------------------------------
if [ -f /etc/apt/sources.list.d/debian.sources ]; then
    # Format deb822 (trixie) : "Types: deb" -> "Types: deb deb-src"
    sed -i 's/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/debian.sources
else
    # Ancien format sources.list
    sed -n 's/^deb /deb-src /p' /etc/apt/sources.list > /etc/apt/sources.list.d/deb-src.list
fi
apt-get update

# --- 2. Outils et dépendances de compilation ---------------------------------
apt-get install -y --no-install-recommends build-essential dpkg-dev fakeroot
apt-get build-dep -y sqlite3

# --- 3. Sources Debian ---------------------------------------------------------
rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR"
cd "$BUILD_DIR"
apt-get source sqlite3
cd "$(find . -maxdepth 1 -type d -name 'sqlite3-*' | head -1)"
DEB_VERSION="$(dpkg-parsechangelog -S Version)"
echo "Sources sqlite3 $DEB_VERSION extraites dans $PWD"

# --- 4. Patch de debian/rules ------------------------------------------------
# Ajoute l'option à la liste des -D de CFLAGS, après la dernière option.
# La ligne de contexte vide du diff n'a pas d'espace initial (hook
# trailing-whitespace) : GNU patch l'accepte comme ligne vide de contexte.
patch -p1 <<EOF
--- a/debian/rules
+++ b/debian/rules
@@ -60,7 +60,8 @@
 	-DSQLITE_ENABLE_SESSION \\
 	-DSQLITE_ENABLE_STMTVTAB \\
 	-DSQLITE_STRICT_SUBTYPE=1 \\
-	-DSQLITE_MAX_VARIABLE_NUMBER=250000
+	-DSQLITE_MAX_VARIABLE_NUMBER=250000 \\
+	-DSQLITE_MAX_MMAP_SIZE=${SQLITE_MAX_MMAP_SIZE}

 configure: configure-stamp
 configure-stamp:
EOF
grep -n "SQLITE_MAX_MMAP_SIZE" debian/rules

# --- 5. Version locale ---------------------------------------------------------
NEW_VERSION="${DEB_VERSION}${LOCAL_SUFFIX}"
{
    printf 'sqlite3 (%s) UNRELEASED; urgency=medium\n\n' "$NEW_VERSION"
    printf '  * Local build: -DSQLITE_MAX_MMAP_SIZE=%s (mmap above 2 GB).\n\n' "$SQLITE_MAX_MMAP_SIZE"
    printf ' -- Local build <root@localhost>  %s\n\n' "$(date -R)"
    cat debian/changelog
} > debian/changelog.new
mv debian/changelog.new debian/changelog
dpkg-parsechangelog -S Version

# --- 6. Compilation ------------------------------------------------------------
# -B : paquets dépendant de l'architecture seulement (pas la doc) ;
# -us -uc : sans signature.
DEB_BUILD_OPTIONS="nocheck parallel=$(nproc)" dpkg-buildpackage -B -us -uc -j"$(nproc)"

# --- 7. Paquets ----------------------------------------------------------------
mkdir -p "$OUT_DIR"
cp ../*.deb "$OUT_DIR"/
ls -l "$OUT_DIR"

if [ "$INSTALL_LIBSQLITE" = "1" ]; then
    dpkg -i "$OUT_DIR"/libsqlite3-0_*.deb
    apt-mark hold libsqlite3-0
fi

# --- 8. Vérification ---------------------------------------------------------
if [ "$INSTALL_LIBSQLITE" = "1" ] && command -v python3 >/dev/null; then
    python3 - <<'PY'
import sqlite3
con = sqlite3.connect(":memory:")
options = [row[0] for row in con.execute("PRAGMA compile_options")]
print("SQLite", sqlite3.sqlite_version, [o for o in options if "MMAP" in o])
PY
fi
