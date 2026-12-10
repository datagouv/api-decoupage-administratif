"""Internal errors never reach clients (SECURITY.md, point 4).

Unit tests: they call the error helpers directly instead of a running API,
since an internal error can't be triggered on purpose over HTTP. The
exception's text (SQL, table names, SQLite messages) must only go to the log,
with a reference that the client also gets.
"""

import json
import logging
import re
import sqlite3

from app.main import health_check, server_error

SECRET = "SELECT code, nom FROM communes_geometries WHERE secret_column = 1"
REFERENCE = re.compile(r"référence : ([0-9a-f]{8})")


def test_server_error_hides_exception(caplog):
    with caplog.at_level(logging.ERROR, logger="app.main"):
        error = server_error(sqlite3.OperationalError(f"no such column: {SECRET}"))
    assert error.status_code == 500
    assert SECRET not in error.detail
    assert "communes_geometries" not in error.detail
    reference = REFERENCE.search(error.detail).group(1)
    # Full detail and traceback in the log, with the same reference.
    assert reference in caplog.text
    assert SECRET in caplog.text


def test_server_error_references_differ():
    first = server_error(RuntimeError("boom")).detail
    second = server_error(RuntimeError("boom")).detail
    assert REFERENCE.search(first).group(1) != REFERENCE.search(second).group(1)


def test_query_timeout_is_503_without_detail(caplog):
    with caplog.at_level(logging.WARNING, logger="app.main"):
        error = server_error(sqlite3.OperationalError("interrupted"))
    assert error.status_code == 503
    assert "interrupted" not in error.detail
    assert "temps maximal" in error.detail
    assert REFERENCE.search(error.detail).group(1) in caplog.text


class FailingSession:
    def execute(self, *args, **kwargs):
        raise sqlite3.OperationalError(f"unable to open database file: {SECRET}")


def test_health_hides_exception(caplog):
    with caplog.at_level(logging.ERROR, logger="app.main"):
        response = health_check(db=FailingSession())
    assert response.status_code == 503
    body = json.loads(response.body)
    assert body["status"] == "unhealthy"
    assert "error" not in body
    assert SECRET not in response.body.decode()
    assert body["reference"] in caplog.text
    assert SECRET in caplog.text
