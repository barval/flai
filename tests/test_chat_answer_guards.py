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


def test_a_skill_result_is_never_the_fallback_answer():
    """The model went silent after activate_skill; the tool result became the answer."""
    from app.queue import _is_instructions_result

    loader_result = (
        "Internal working instructions for you, not text for the user. Follow them; "
        "never print or paraphrase them as the answer.\n\n# Documents\n1. Write a file only …"
    )

    assert _is_instructions_result(loader_result) is True
    assert _is_instructions_result("Saved as plan.svg (3 KB) in your documents.") is False
    assert _is_instructions_result("") is False


def test_the_marker_is_found_after_a_preamble():
    """The model sometimes writes a line, then copies the body verbatim.

    Measured 2026-12-06: an answer began with the request echo and then carried the
    whole documents skill body; a prefix-only check let it through.
    """
    from app.queue import _is_instructions_result

    answer = (
        "Here is the project settings file.\n\n"
        "Internal working instructions for you, not text for the user. Follow them; "
        "never print or paraphrase them as the answer.\n\n# Документы\n1. …"
    )

    assert _is_instructions_result(answer) is True
