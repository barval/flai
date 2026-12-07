"""`--down` stops the whole installation, not one compose project.

Measured on the reference stack 2026-12-01: `docker compose -f docker-compose.gpu.yml
down` left eleven `flai-*` containers running, because every optional service lives in
a profile and `down` without `--profile` only sees the unprofiled ones. The camera
sidecar is a separate compose project and is never touched by that command either.
"""

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = (ROOT / "deploy.sh", ROOT / "deploy-ru.sh")


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_the_flag_exists_and_is_documented(script: Path):
    source = script.read_text(encoding="utf-8")

    assert "--down)                          DOWN=true" in source
    assert "--down              " in source


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_every_profile_is_included_in_the_stop(script: Path):
    """Without `--profile "*"` the optional services survive the stop."""
    source = script.read_text(encoding="utf-8")
    body = source.split("stop_stack() {", 1)[1].split("\n}", 1)[0]

    assert '--profile "*" down --remove-orphans' in body


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_the_camera_sidecar_is_stopped_too(script: Path):
    """It is its own compose project under services/room-snapshot-api."""
    source = script.read_text(encoding="utf-8")
    body = source.split("stop_stack() {", 1)[1].split("\n}", 1)[0]

    assert "services/room-snapshot-api/docker-compose-local.yml" in body
    assert 'docker compose -f "$cam_file" down' in body


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_leftovers_are_reported_not_silently_ignored(script: Path):
    source = script.read_text(encoding="utf-8")
    body = source.split("stop_stack() {", 1)[1].split("\n}", 1)[0]

    assert "docker ps -a --format '{{.Names}}'" in body
    assert "grep -E '^flai-'" in body


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_the_stop_never_asks_for_volumes(script: Path):
    """`down -v` deletes the database and every uploaded document."""
    source = script.read_text(encoding="utf-8")
    body = source.split("stop_stack() {", 1)[1].split("\n}", 1)[0]

    assert " -v" not in body
    assert "--volumes" not in body
