"""The bundled flai-help skill: localized guide bound to the read-only flai_check tool."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.skills import discover, parse_skill_text, reset_cache

SKILL_DIR = Path(__file__).resolve().parents[1] / "skills" / "flai-help"
ADMIN_PATH_FORBIDDEN = ("Admin \u2192", "\u0410\u0434\u043c\u0438\u043d-\u043f\u0430\u043d\u0435\u043b\u044c \u2192")

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def fresh_cache():
    reset_cache()
    yield
    reset_cache()


def _parse(name: str):
    return parse_skill_text((SKILL_DIR / name).read_text(encoding="utf-8"), path=str(SKILL_DIR / name))


def test_bundled_flai_help_skill_is_discovered():
    skills = {skill.name: skill for skill in discover()}

    assert "flai-help" in skills
    assert skills["flai-help"].allowed_tools == ("flai_check",)


def test_both_language_variants_parse_and_instruct_the_check_call():
    english = _parse("SKILL.md")
    russian = _parse("SKILL.ru.md")

    assert english.description.strip()
    assert russian.description.strip()
    assert "flai_check" in english.body
    assert "flai_check" in russian.body


def test_skill_forbids_actions_and_admin_paths():
    english = _parse("SKILL.md")
    russian = _parse("SKILL.ru.md")

    assert "perform the action" in english.body.lower()
    assert "flai_check" in english.body
    assert "flai_check" in russian.body
    assert "chat_interface" in english.body
    assert "chat_interface" in russian.body
    for body in (english.body, russian.body):
        for forbidden in ADMIN_PATH_FORBIDDEN:
            assert forbidden not in body
