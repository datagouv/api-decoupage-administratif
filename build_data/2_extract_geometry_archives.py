#!/usr/bin/env python3
"""
Prépare dans sources/ les géométries des communes : extrait le GeoPackage de
l'archive ADMIN EXPRESS et assemble les communes des collectivités d'outre-mer
absentes d'ADMIN EXPRESS (Polynésie française, Nouvelle-Calédonie, et sans
géométrie TAAF, Wallis-et-Futuna et Clipperton).

Les sources sont lues dans raw/, et téléchargées seulement si elles y
manquent (raw_sources.raw_path, 0_download_raw.py).
"""

import shutil
import sys
from pathlib import Path

import geopandas as gpd
import pandas as pd
import py7zr
from raw_sources import raw_path

# Configuration des sources : sources/ relatif au répertoire courant (racine
# du dépôt), comme les scripts 3 et 4 qui les lisent. Les archives
# originales sont dans raw/ (raw_sources), sources/ ne garde que les
# fichiers extraits.
SOURCES_PATH = Path("sources")
COMMUNES_COM_PATH = SOURCES_PATH / "communes-com-without-admin-express.geojson"

COLLECTIVITES_OUTREMER = "assets/collectivites-outremer.csv"
# Saint-Pierre-et-Miquelon, Saint-Barthélemy, Saint-Martin : dans ADMIN EXPRESS
# (étape 4).
COLLECTIVITES_IN_ADMIN_EXPRESS = ["975", "977", "978"]
# Contours seulement dans OpenStreetMap (ODbL) : géométrie nulle.
COLLECTIVITES_WITHOUT_GEOMETRY = ["984", "986", "989"]


def decompress_admin_express_files() -> None:
    """
    Décompresse l'archive ADMIN EXPRESS en extrayant uniquement
    les fichiers relatifs aux communes, communes associées/déléguées
    et arrondissements municipaux.
    """
    # Vérifier si les fichiers sont déjà extraits
    if (SOURCES_PATH / "admin_express.gpkg").exists():
        print("ADMIN EXPRESS files already extracted. Skip decompression.")
        return

    print("Decompressing ADMIN EXPRESS archive…")

    archive_path = raw_path("admin_express")

    try:
        with py7zr.SevenZipFile(archive_path, mode="r") as archive:
            all_files = archive.getnames()

            # Filtrer les fichiers à extraire
            files_to_extract = []
            for file_name in all_files:
                # Vérifier si le nom de fichier (sans le chemin) correspond aux patterns
                base_name = Path(file_name).name
                if ".gpkg" in base_name:
                    files_to_extract.append(file_name)

            if len(files_to_extract) == 1:
                print(f"Extracting {len(files_to_extract)} files…")
                archive.extract(targets=files_to_extract)
                shutil.move(
                    Path(files_to_extract[0]), SOURCES_PATH / "admin_express.gpkg"
                )
                dir_to_clean = files_to_extract[0].split("/")[0]
                shutil.rmtree(dir_to_clean)

                print("✓ ADMIN EXPRESS archive decompressed successfully")
            else:
                print("✗ No matching files found in archive")

    except py7zr.exceptions.Bad7zFile as e:
        print(f"✗ Error decompressing ADMIN EXPRESS archive: {e}")
        raise
    except Exception as e:
        print(f"✗ Unexpected error: {e}")
        raise


def polynesie_communes() -> gpd.GeoDataFrame:
    """Communes de Polynésie française (987) : union des communes associées
    de chaque commune (code_com_i), en EPSG:4326."""
    gdf = gpd.read_file(f"zip://{raw_path('polynesie_communes')}", engine="pyogrio")
    gdf["code_insee"] = gdf["code_com_i"].astype(int).astype(str)
    gdf = gdf.dissolve(by="code_insee", aggfunc={"nom": "first"}).reset_index()
    return gdf[["code_insee", "nom", "geometry"]].to_crs(4326)


def nouvelle_caledonie_communes() -> gpd.GeoDataFrame:
    """Communes de Nouvelle-Calédonie (988), lues dans l'ESRI JSON en
    EPSG:3163 et reprojetées en EPSG:4326."""
    gdf = gpd.read_file(raw_path("nouvelle_caledonie_communes"), engine="pyogrio")
    # nom : en majuscules ; nom_minus : le nom en casse normale.
    gdf = gdf[["code_com", "nom_minus", "geometry"]].rename(
        columns={"code_com": "code_insee", "nom_minus": "nom"}
    )
    return gdf.to_crs(4326)


def build_communes_com_without_admin_express() -> None:
    """
    Écrit sources/communes-com-without-admin-express.geojson : les 90
    communes des collectivités d'outre-mer absentes d'ADMIN EXPRESS (toutes
    celles d'assets/collectivites-outremer.csv sauf 975, 977 et 978).

    - Polynésie française (987) et Nouvelle-Calédonie (988) : contours des
      sources ouvertes (download_urls.py) ;
    - TAAF (984), Wallis-et-Futuna (986) et Clipperton (989) : géométrie
      nulle, nom d'assets/collectivites-outremer.csv. Leurs contours venaient
      d'OpenStreetMap, sous ODbL, et ne sont plus repris.

    Remplace osm-communes-com-without-admin-express.shp, préparé par
    contours-administratifs (generate_com/) avec les contours OSM.
    """
    if COMMUNES_COM_PATH.exists():
        print(f"{COMMUNES_COM_PATH} already built. Skip.")
        return

    print(f"Building {COMMUNES_COM_PATH}…")
    outremer = pd.read_csv(COLLECTIVITES_OUTREMER, dtype="string")
    outremer = outremer[
        ~outremer["code_collectivite"].isin(COLLECTIVITES_IN_ADMIN_EXPRESS)
    ]

    with_geometry = pd.concat([polynesie_communes(), nouvelle_caledonie_communes()])
    without_geometry = outremer[
        outremer["code_collectivite"].isin(COLLECTIVITES_WITHOUT_GEOMETRY)
    ].rename(columns={"code_commune": "code_insee", "nom_commune": "nom"})
    without_geometry = gpd.GeoDataFrame(
        without_geometry[["code_insee", "nom"]],
        geometry=[None] * len(without_geometry),
        crs=4326,
    )
    gdf = pd.concat([with_geometry, without_geometry], ignore_index=True)
    gdf = gdf.sort_values("code_insee").reset_index(drop=True)

    # Comme merge_all_com.sh : exactement les communes attendues, une fois.
    expected = set(outremer["code_commune"])
    found = list(gdf["code_insee"])
    if set(found) != expected or len(found) != len(expected):
        raise ValueError(
            f"{COMMUNES_COM_PATH.name}: missing {sorted(expected - set(found))}, "
            f"unexpected {sorted(set(found) - expected)}, "
            f"{len(found) - len(set(found))} duplicates"
        )
    if not gdf.geometry.dropna().is_valid.all():
        raise ValueError(f"{COMMUNES_COM_PATH.name}: invalid geometries")

    gdf.to_file(COMMUNES_COM_PATH, driver="GeoJSON", engine="pyogrio")
    print(
        f"✓ {len(gdf)} communes, {gdf.geometry.isna().sum()} without geometry "
        f"(collectivités {', '.join(COLLECTIVITES_WITHOUT_GEOMETRY)})"
    )


def main() -> int:
    """
    Point d'entrée principal du script.

    Returns:
        Code de sortie (0 si succès, 1 si erreur)
    """
    try:
        # Créer le répertoire sources s'il n'existe pas
        SOURCES_PATH.mkdir(parents=True, exist_ok=True)
        print(f"Using sources directory: {SOURCES_PATH}")

        # Décompresser ADMIN EXPRESS et assembler les communes des COM
        # (sources de raw/)
        decompress_admin_express_files()
        build_communes_com_without_admin_express()

        print("\n✓ All sources prepared successfully!")
        return 0

    except Exception as e:
        print(f"\n✗ Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
