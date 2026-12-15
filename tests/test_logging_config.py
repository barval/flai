"""Logging setup: each application record must be emitted once.

Flask attaches its own default handler to ``app.logger``. With the root logger
also carrying the configured console handler, every app-level line was written
twice (measured: 134 app lines and 134 duplicate lines in five minutes).
"""

import pytest


@pytest.mark.unit
def test_app_logger_uses_only_the_root_handler(test_app):
    assert test_app.logger.propagate is True
    assert test_app.logger.handlers == []
