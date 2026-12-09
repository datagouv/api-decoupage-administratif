"""Diagnostic options are reported at startup (SECURITY.md, point 5).

PROFILING, SQLALCHEMY_MONITOR_GLOBAL and SQLALCHEMY_MONITOR_EACH are off by
default and not meant for production: each one turned on must be visible in
the log. Unit tests calling the helper directly.
"""

import logging

from app.main import DEBUG_OPTIONS, warn_debug_options


def test_nothing_reported_when_all_off(caplog):
    with caplog.at_level(logging.WARNING, logger="app.main"):
        enabled = warn_debug_options(dict.fromkeys(DEBUG_OPTIONS, False))
    assert enabled == []
    assert caplog.records == []


def test_each_enabled_option_is_reported(caplog):
    with caplog.at_level(logging.WARNING, logger="app.main"):
        enabled = warn_debug_options(
            {
                "PROFILING": True,
                "SQLALCHEMY_MONITOR_GLOBAL": False,
                "SQLALCHEMY_MONITOR_EACH": True,
            }
        )
    assert enabled == ["PROFILING", "SQLALCHEMY_MONITOR_EACH"]
    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 2
    assert all("production" in message for message in messages)
    assert "PROFILING" in messages[0] and ".pstats" in messages[0]
    assert "SQLALCHEMY_MONITOR_EACH" in messages[1]
