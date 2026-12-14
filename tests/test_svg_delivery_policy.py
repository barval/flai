"""A drawing asked for viewing is shown in the chat, not saved as a document.

Measured 2026-12-05: "make an SVG of <description>" produced a document because the
always-injected capability catalogue said "I create files ... SVG" and nothing
said where a drawing belongs. The rule now lives in both catalogues and in the
tool description, and this test keeps it there.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


@pytest.mark.unit
@pytest.mark.parametrize("path", ["prompts/ru/skills.txt", "prompts/en/skills.txt"])
def test_the_catalogue_says_a_drawing_is_shown_in_the_answer(path):
    text = (REPO / path).read_text(encoding="utf-8").lower()

    assert "svg" in text
    # The clause that separates "show it" from "save it".
    assert "показываю" in text or "shown in the answer" in text
    assert "файлом" in text or "as a file" in text


@pytest.mark.unit
def test_the_tool_description_sends_a_viewing_drawing_back_to_the_chat():
    text = (REPO / "app" / "tools.py").read_text(encoding="utf-8")

    assert "A drawing to view is a ```svg block, not a" in text
    assert "```svg block" in text
