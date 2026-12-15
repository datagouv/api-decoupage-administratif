"""Original source files of the build, kept in raw/.

Every step of build_data/ reads its sources through raw_path(): the file is
taken from raw/ when it is there and downloaded into raw/ otherwise. A build
from a complete raw/ needs no network, so it still works when a source has
changed or is no longer online.

- RAW_DIR (environment): the folder, raw/ by default, relative to the
  current directory (the repository root, like data/ and sources/).
- BUILD_OFFLINE=1 (environment): never download; a missing file stops the
  build with the name of the file and its URL.
- raw/manifest.json: for each file, its URL, download time, size and sha256,
  to know which version of each source a build used.

0_download_raw.py downloads every source, or downloads them again
(--refresh).
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import requests
from download_urls import SOURCES

# (connect, read) in seconds: the read timeout applies between two chunks.
TIMEOUT = (30, 300)
CHUNK_SIZE = 1024 * 1024


class RawSourceMissing(RuntimeError):
    """A raw file is missing and downloading is not allowed."""


def raw_dir() -> Path:
    return Path(os.environ.get("RAW_DIR", "raw"))


def offline() -> bool:
    return os.environ.get("BUILD_OFFLINE", "") not in ("", "0")


def manifest_path() -> Path:
    return raw_dir() / "manifest.json"


def read_manifest() -> dict:
    path = manifest_path()
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_manifest(manifest: dict) -> None:
    path = manifest_path()
    tmp = path.with_suffix(".json.part")
    tmp.write_text(
        json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    tmp.replace(path)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _record(name: str, path: Path, downloaded_at: str | None) -> dict:
    url, file_name, _ = SOURCES[name]
    entry = {
        "file": file_name,
        "url": url,
        "downloaded_at": downloaded_at,
        "size": path.stat().st_size,
        "sha256": _sha256(path),
    }
    manifest = read_manifest()
    manifest[name] = entry
    _write_manifest(manifest)
    return entry


def _download(url: str, dest: Path) -> None:
    """Download url into dest through dest.part: never a half-written file."""
    part = dest.with_name(dest.name + ".part")
    try:
        with requests.get(url, stream=True, timeout=TIMEOUT) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length", 0))
            done = 0
            with open(part, "wb") as handle:
                for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                    handle.write(chunk)
                    done += len(chunk)
                    if total > 10 * CHUNK_SIZE:
                        print(f"\r  {done * 100 // total}%", end="", flush=True)
            if total > 10 * CHUNK_SIZE:
                print()
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)


def raw_path(name: str, refresh: bool = False) -> Path:
    """Local path of the source `name` (a key of download_urls.SOURCES).

    Downloads it into raw/ when it is missing, or when refresh is true.
    """
    url, file_name, legacy = SOURCES[name]
    path = raw_dir() / file_name

    if path.exists() and not refresh:
        if name not in read_manifest():
            # Placed by hand (restored archive, moved file): record it.
            _record(name, path, downloaded_at=None)
        return path

    if legacy and not path.exists() and Path(legacy).exists():
        print(
            f"⚠️  {name}: an earlier build kept this file in {legacy}. To reuse "
            f"it instead of downloading it again: mv {legacy} {path}"
        )

    if offline():
        raise RawSourceMissing(
            f"{path} is missing and BUILD_OFFLINE is set. Restore it into "
            f"{raw_dir()}/ or download it with build_data/0_download_raw.py "
            f"({url})"
        )

    raw_dir().mkdir(parents=True, exist_ok=True)
    previous = read_manifest().get(name, {}).get("sha256") if path.exists() else None
    print(f"📥 {name}: downloading {url}")
    _download(url, path)
    entry = _record(
        name,
        path,
        downloaded_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    if previous is None:
        print(f"✓ {path} ({entry['size']:,} bytes)")
    elif previous == entry["sha256"]:
        print(f"✓ {path}: unchanged")
    else:
        print(f"✓ {path}: new version ({entry['size']:,} bytes)")
    return path
