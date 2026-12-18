"""CLI commands declared in app/cli.py are attached to the Flask app."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit


def test_memory_migrate_slm_is_registered(test_app):
    assert "memory-migrate-slm" in test_app.cli.commands
