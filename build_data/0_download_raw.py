#!/usr/bin/env python3
"""
Télécharge dans raw/ les fichiers originaux de toutes les sources du build.

Les étapes 1 à 7 lisent ensuite ces fichiers (raw_sources.raw_path) : avec un
raw/ complet, le build ne fait aucun accès réseau (BUILD_OFFLINE=1 le
garantit). raw/manifest.json garde l'URL, la date, la taille et le sha256 de
chaque fichier.

Exemples :
  python3 build_data/0_download_raw.py                    # fichiers manquants
  python3 build_data/0_download_raw.py --refresh          # tout retélécharger
  python3 build_data/0_download_raw.py --refresh aom cog_communes
  python3 build_data/0_download_raw.py --list             # état de raw/
"""

import argparse
import sys

from download_urls import SOURCES
from raw_sources import raw_dir, raw_path, read_manifest


def list_sources() -> None:
    manifest = read_manifest()
    for name, (url, file_name, _) in SOURCES.items():
        entry = manifest.get(name)
        path = raw_dir() / file_name
        if not path.exists():
            state = "missing"
        elif entry:
            state = (
                f"{entry['size']:,} bytes, {entry['downloaded_at'] or 'date unknown'}"
            )
        else:
            state = "present, not in the manifest"
        print(f"{name:28} {file_name:60} {state}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download the original source files into raw/",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"Sources: {', '.join(SOURCES)}",
    )
    parser.add_argument(
        "--refresh",
        nargs="*",
        metavar="NAME",
        help="download again the named sources (all of them without a name)",
    )
    parser.add_argument("--list", action="store_true", help="show raw/ and exit")
    args = parser.parse_args()

    if args.list:
        list_sources()
        return 0

    refresh = set(SOURCES) if args.refresh == [] else set(args.refresh or [])
    unknown = refresh - set(SOURCES)
    if unknown:
        parser.error(f"unknown sources: {', '.join(sorted(unknown))}")

    failed = []
    for name in SOURCES:
        try:
            raw_path(name, refresh=name in refresh)
        except Exception as e:
            print(f"❌ {name}: {e}")
            failed.append(name)

    if failed:
        print(f"\n❌ {len(failed)} source(s) not downloaded: {', '.join(failed)}")
        return 1
    print(f"\n✅ All {len(SOURCES)} sources are in {raw_dir()}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
