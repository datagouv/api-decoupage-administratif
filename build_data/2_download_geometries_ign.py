#!/usr/bin/env python3
"""
Extrait dans sources/ les géométries des archives ADMIN EXPRESS et OSM.

Les archives sont lues dans raw/, et téléchargées seulement si elles y
manquent (raw_sources.raw_path, 0_download_raw.py).
"""

import shutil
import sys
import zipfile
from pathlib import Path

import py7zr
from raw_sources import raw_path

# Configuration des sources : sources/ relatif au répertoire courant (racine
# du dépôt), comme les scripts 3 et 4 qui les lisent. Les archives
# originales sont dans raw/ (raw_sources), sources/ ne garde que les
# fichiers extraits.
SOURCES_PATH = Path("sources")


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


def decompress_osm_communes_com_without_admin_express_files() -> None:
    """
    Décompresse l'archive OSM communes-com et renomme les fichiers
    en osm-communes-com.
    """
    # Vérifier si les fichiers sont déjà extraits
    if (SOURCES_PATH / "osm-communes-com-without-admin-express.shp").exists():
        print(
            "OSM osm-communes-com-without-admin-express files already extracted. Skip decompression."
        )
        return

    print("Decompressing OSM osm-communes-com-without-admin-express archive…")

    archive_path = raw_path("osm_communes_com")

    try:
        with zipfile.ZipFile(archive_path, "r") as zip_file:
            # Lister tous les fichiers qui commencent par 'communes-com'
            files_to_extract = [
                name
                for name in zip_file.namelist()
                if name.startswith("osm-communes-com-without-admin-express")
            ]

            if not files_to_extract:
                print(
                    "✗ No osm-communes-com-without-admin-express files found in archive"
                )
                return

            print(f"Extracting and renaming {len(files_to_extract)} files…")

            for file_name in files_to_extract:
                # Extraire le fichier
                file_data = zip_file.read(file_name)
                file_path = SOURCES_PATH / file_name

                # Écrire le fichier avec le nouveau nom
                with open(file_path, "wb") as f:
                    f.write(file_data)

            print(
                "✓ OSM osm-communes-com-without-admin-express archive decompressed successfully"
            )

    except zipfile.BadZipFile as e:
        print(f"✗ Error decompressing OSM communes-com archive: {e}")
        raise
    except Exception as e:
        print(f"✗ Unexpected error: {e}")
        raise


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

        # Décompresser ADMIN EXPRESS et OSM communes-com (archives de raw/)
        decompress_admin_express_files()
        decompress_osm_communes_com_without_admin_express_files()

        print("\n✓ All sources prepared successfully!")
        return 0

    except Exception as e:
        print(f"\n✗ Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
