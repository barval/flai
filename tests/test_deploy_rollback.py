"""`--rollback` restores the previous image only after a database backup."""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = (ROOT / "deploy.sh", ROOT / "deploy-ru.sh")


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_rollback_flag_is_parsed_and_documented(script: Path):
    source = script.read_text(encoding="utf-8")
    assert "--rollback)                      ROLLBACK=true" in source
    assert "--rollback" in source.split("usage() {", 1)[1].split("\nUSAGE", 1)[0]


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_rollback_takes_a_backup_before_starting_previous_images(script: Path):
    source = script.read_text(encoding="utf-8")
    body = source.split("run_rollback() {", 1)[1].split("\n}\n", 1)[0]
    assert "flai-postgres pg_dump" in body
    assert "pre-rollback_" in body
    assert '-s "$dump"' in body
    assert "docker compose -f \"$compose_file\" $profiles up -d" in body
    assert "down -v" not in body
    assert "export FLAI_IMAGE_TAG=\"$prev\"" in body
    assert "restore the backup" in body.lower() or "восстановите копию" in body.lower()


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_deployment_records_the_previous_tag_and_stack_state(script: Path):
    source = script.read_text(encoding="utf-8")
    assert 'DEPLOY_STATE_FILE=".flai-deploy-state"' in source
    assert "capture_previous_image_tag" in source
    assert "save_deploy_state" in source
    assert "PREVIOUS_IMAGE_TAG" in source
    body = source.split("save_deploy_state() {", 1)[1].split("\n}\n", 1)[0]
    assert 'set_env_key_value FLAI_IMAGE_TAG "$IMAGE_TAG"' in body


@pytest.mark.unit
def test_deploy_state_file_is_git_ignored():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".flai-deploy-state" in ignored
