"""PostgreSQL major-version migration in the deployment scripts."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = (ROOT / "deploy.sh", ROOT / "deploy-ru.sh")


def _migration_body(script: Path) -> str:
    source = script.read_text(encoding="utf-8")
    return source.split("migrate_postgres_major_if_needed() {", 1)[1].split("\n}\n", 1)[0]


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_the_scripts_detect_the_postgres_major_version(script: Path):
    source = script.read_text(encoding="utf-8")
    for marker in (
        "postgres_volume_name()",
        "detect_postgres_image_major()",
        "detect_existing_postgres_major()",
        "migrate_postgres_major_if_needed()",
        "PG_VERSION",
        "migrate_postgres_major_if_needed\n",
    ):
        assert marker in source


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_migration_backs_up_before_replacing_the_volume(script: Path):
    body = _migration_body(script)
    assert "pg_dump" in body
    assert "pre-pg-migration_" in body
    assert '-s "$dump"' in body
    assert "postgres_data_pg${old_major}_" in body
    assert "docker volume rm \"$volume\"" in body
    assert body.index("pg_dump") < body.index("docker stop")
    assert body.index("czf -") < body.index("docker volume rm")
    assert "up -d postgres" in body
    assert "psql -v ON_ERROR_STOP=1" in body
    assert "down -v" not in body


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_migration_runs_before_the_stack_is_rebuilt(script: Path):
    source = script.read_text(encoding="utf-8")
    main = source.split("main() {", 1)[1]
    assert main.index("migrate_postgres_major_if_needed") < main.index("if build_and_launch")
