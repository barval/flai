"""Smart-help documentation stays paired, linked and aligned with the shipped feature."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.help_topics import HELP_TOPICS

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parent.parent
EN_DOC = ROOT / "docs" / "HELP.md"
RU_DOC = ROOT / "docs" / "HELP-ru.md"


def _heading_levels(path: Path) -> list[int]:
    levels: list[int] = []
    fence: str | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if fence:
            if stripped.startswith(fence):
                fence = None
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            fence = stripped[:3]
            continue
        match = re.match(r"^(#{1,6})\s+\S", line)
        if match and len(match.group(1)) in (2, 3):
            levels.append(len(match.group(1)))
    return levels


def test_help_doc_pair_exists_and_heads_match() -> None:
    assert EN_DOC.exists()
    assert RU_DOC.exists()

    english = _heading_levels(EN_DOC)
    russian = _heading_levels(RU_DOC)
    assert english
    assert english == russian


def test_help_docs_list_every_registered_topic_and_self_check() -> None:
    for path in (EN_DOC, RU_DOC):
        text = path.read_text(encoding="utf-8")
        for topic in HELP_TOPICS:
            assert f"`{topic.id}`" in text, f"{path.name} is missing topic {topic.id}"
        assert 'topic="all"' in text
        assert "performance" in text


def test_readmes_link_help_docs() -> None:
    assert "docs/HELP.md" in (ROOT / "README.md").read_text(encoding="utf-8")
    assert "docs/HELP-ru.md" in (ROOT / "README-ru.md").read_text(encoding="utf-8")


def test_agents_map_names_help_doc() -> None:
    assert "docs/HELP.md" in (ROOT / "AGENTS.md").read_text(encoding="utf-8")


def test_changelog_mentions_smart_help() -> None:
    english = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").lower()
    russian = (ROOT / "CHANGELOG-ru.md").read_text(encoding="utf-8").lower()
    assert "smart help" in english
    assert "умные подсказки" in russian


def test_readme_mentions_sixteen_categories() -> None:
    english = (ROOT / "README.md").read_text(encoding="utf-8").lower()
    russian = (ROOT / "README-ru.md").read_text(encoding="utf-8").lower()
    assert "one of sixteen categories" in english
    assert "одну из шестнадцати категорий" in russian
