"""build_data/raw_sources.py: original source files kept in raw/.

A local HTTP server stands for the sources: no network and no API needed.
"""

import hashlib
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

BUILD_DATA = Path(__file__).resolve().parent.parent / "build_data"


class Handler(BaseHTTPRequestHandler):
    bodies: dict[str, bytes] = {}
    requests: list[str] = []

    def do_GET(self):
        Handler.requests.append(self.path)
        body = Handler.bodies.get(self.path)
        if body is None:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


@pytest.fixture
def rs(server, tmp_path, monkeypatch):
    """raw_sources with RAW_DIR in tmp_path and two sources on the server."""
    monkeypatch.syspath_prepend(str(BUILD_DATA))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RAW_DIR", str(tmp_path / "raw"))
    monkeypatch.delenv("BUILD_OFFLINE", raising=False)
    sys.modules.pop("raw_sources", None)
    import raw_sources

    monkeypatch.setattr(
        raw_sources,
        "SOURCES",
        {
            "src": (f"{server}/src.csv", "src.csv", None),
            "old": (f"{server}/old.zip", "old.zip", "sources/old.zip"),
            "gone": (f"{server}/gone.csv", "gone.csv", None),
        },
    )
    Handler.bodies = {"/src.csv": b"a;b\n1;2\n", "/old.zip": b"zip"}
    Handler.requests = []
    return raw_sources


def test_missing_file_is_downloaded_and_recorded(rs, tmp_path):
    path = rs.raw_path("src")

    assert path == tmp_path / "raw" / "src.csv"
    assert path.read_bytes() == b"a;b\n1;2\n"
    entry = json.loads((tmp_path / "raw" / "manifest.json").read_text())["src"]
    assert entry["file"] == "src.csv"
    assert entry["url"].endswith("/src.csv")
    assert entry["size"] == 8
    assert entry["sha256"] == hashlib.sha256(b"a;b\n1;2\n").hexdigest()
    assert entry["downloaded_at"]


def test_present_file_is_not_downloaded_again(rs):
    rs.raw_path("src")
    Handler.bodies["/src.csv"] = b"new version"

    assert rs.raw_path("src").read_bytes() == b"a;b\n1;2\n"
    assert Handler.requests == ["/src.csv"]


def test_refresh_downloads_again_and_updates_the_manifest(rs, capsys):
    rs.raw_path("src")
    Handler.bodies["/src.csv"] = b"new version"

    assert rs.raw_path("src", refresh=True).read_bytes() == b"new version"
    assert rs.read_manifest()["src"]["size"] == len(b"new version")
    assert "new version" in capsys.readouterr().out


def test_offline_missing_file_stops_without_request(rs, monkeypatch, tmp_path):
    monkeypatch.setenv("BUILD_OFFLINE", "1")

    with pytest.raises(rs.RawSourceMissing, match="src.csv"):
        rs.raw_path("src")
    assert Handler.requests == []
    assert not (tmp_path / "raw" / "src.csv").exists()


def test_offline_present_file_is_read(rs, monkeypatch):
    rs.raw_path("src")
    monkeypatch.setenv("BUILD_OFFLINE", "1")

    assert rs.raw_path("src").read_bytes() == b"a;b\n1;2\n"


def test_failed_download_leaves_no_file(rs, tmp_path):
    with pytest.raises(Exception):
        rs.raw_path("gone")

    assert list((tmp_path / "raw").iterdir()) == []


def test_file_placed_by_hand_is_recorded_without_date(rs, tmp_path):
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "src.csv").write_bytes(b"archived")

    assert rs.raw_path("src").read_bytes() == b"archived"
    assert Handler.requests == []
    entry = rs.read_manifest()["src"]
    assert entry["downloaded_at"] is None
    assert entry["sha256"] == hashlib.sha256(b"archived").hexdigest()


def test_legacy_location_gives_the_mv_command(rs, tmp_path, monkeypatch, capsys):
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / "old.zip").write_bytes(b"zip")
    monkeypatch.setenv("BUILD_OFFLINE", "1")

    with pytest.raises(rs.RawSourceMissing):
        rs.raw_path("old")
    assert (
        f"mv sources/old.zip {tmp_path / 'raw' / 'old.zip'}" in capsys.readouterr().out
    )
