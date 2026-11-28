# tests/test_chat_answer_guards.py
"""Answers the chat must not present as final.

Measured 2026-11-27: after two failed drawings the model printed the skill body
as its answer. The check is on the answer itself, because the model was told
otherwise and did not comply.
"""

import pytest

from app.queue import _repeats_instructions

pytestmark = pytest.mark.unit

BODY = (
    "How to deliver it\n"
    "Write the drawing with write_document and the svg format. Keep the viewBox "
    "and do not put scripts inside the file. Shape and layout\n"
    "Place the shapes on a grid and keep the labels short so the diagram stays readable."
)


def test_a_body_printed_as_the_answer_is_recognised():
    leaked = (
        "How to deliver it Write the drawing with write_document and the svg format. "
        "Keep the viewBox and do not put scripts inside the file. Shape and layout "
        "Place the shapes on a grid and keep the labels short so the diagram stays readable."
    )

    assert _repeats_instructions(leaked, [BODY]) is True


def test_an_answer_that_merely_uses_the_words_is_not_a_leak():
    answer = "The diagram is saved as plan.svg and stays readable because the labels are short."

    assert _repeats_instructions(answer, [BODY]) is False
    assert _repeats_instructions(answer, []) is False


def test_an_answer_that_reuses_a_few_skill_phrases_is_not_a_leak():
    """A real drawing answer names the tool and the format; that is not copying."""
    answer = (
        "Saved plan.svg. I used write_document with the svg format, kept the viewBox and "
        "placed the shapes on a grid so the labels stay short. The approved branch is green."
    )

    assert _repeats_instructions(answer, [BODY]) is False
