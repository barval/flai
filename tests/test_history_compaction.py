"""A generated page must not make the next short question fail.

Measured 2026-12-07: a 43 604-character HTML answer cost 21 803 reasoning
tokens, the history budget measured it at 14 739 (3 chars/token) while the
final validator measured the assembled prompt at 2 chars/token, and a
114-character follow-up was refused as "Request too long, please simplify your
request" without the model ever being called.
"""

from unittest.mock import MagicMock, patch

import pytest

pytestmark = pytest.mark.unit


def _html(payload: str) -> str:
    return f"```html\n<div>{payload}</div>\n```"


def _rows(*pairs):
    return [
        {"id": index + 1, "role": role, "content": content, "model_type": None}
        for index, (role, content) in enumerate(pairs)
    ]


def test_older_html_documents_are_folded_to_a_size_note():
    old = _html("x" * 500)
    newest = _html("y" * 100)
    rows = _rows(
        ("user", "make a page"),
        ("assistant", old),
        ("user", "fix the colours"),
        ("assistant", newest),
        ("user", "and the title?"),
    )

    with patch("app.db.get_session_messages", return_value=rows):
        from app.db import get_session_text_history

        messages = get_session_text_history("s1", max_messages=10)

    by_id = {message["id"]: message["content"] for message in messages}
    assert "```html" not in by_id[2]
    assert "[HTML-документ:" in by_id[2]
    assert "не повторяется" in by_id[2]
    assert by_id[4] == newest


def test_a_html_block_in_the_persons_own_message_is_never_folded():
    """A ```html snippet in the request is an instruction, not a past answer.

    Measured 2026-12-08: an import map quoted by the person was replaced with
    "[HTML-документ: 189 символов — не повторяется]", so the model was told the
    exact snippet it had to keep was not repeated.
    """
    instruction = _html('<script type="importmap">{"imports": {}}</script>')
    rows = _rows(
        ("user", instruction),
        ("assistant", _html("x" * 100)),
        ("user", "fix it"),
        ("assistant", _html("y" * 100)),
        ("user", "next"),
    )

    with patch("app.db.get_session_messages", return_value=rows):
        from app.db import get_session_text_history

        messages = get_session_text_history("s1", max_messages=10)

    by_id = {message["id"]: message["content"] for message in messages}
    assert by_id[1] == instruction
    assert "[HTML-документ:" in by_id[2]


def test_the_english_session_gets_the_english_note():
    rows = _rows(
        ("user", "page"),
        ("assistant", _html("x" * 10)),
        ("user", "another page"),
        ("assistant", _html("y" * 10)),
        ("user", "next"),
    )

    with patch("app.db.get_session_messages", return_value=rows):
        from app.db import get_session_text_history

        messages = get_session_text_history("s1", max_messages=10, lang="en")

    assert "[HTML document:" in messages[1]["content"]
    assert "not repeated" in messages[1]["content"]
    assert messages[3]["content"].startswith("```html")


def test_the_newest_html_answer_is_folded_when_it_alone_exceeds_the_budget():
    big = _html("x" * 50_000)
    rows = _rows(("user", "make a page"), ("assistant", big), ("user", "why is it blank?"))

    with patch("app.db.get_session_messages", return_value=rows):
        from app.db import get_session_text_history
        from app.utils import estimate_tokens

        kept = get_session_text_history("s1", 500, model_type="reasoning", lang="ru")

    answer = next(message for message in kept if message["role"] == "assistant")
    assert "```html" not in answer["content"]
    assert "[HTML-документ:" in answer["content"]
    assert estimate_tokens(answer["content"], "reasoning", "ru") <= 500


def test_an_oversized_plain_message_is_truncated_with_a_note():
    rows = _rows(("user", "question"), ("assistant", "word " * 10_000))

    with patch("app.db.get_session_messages", return_value=rows):
        from app.db import get_session_text_history
        from app.utils import estimate_tokens

        kept = get_session_text_history("s1", 200, model_type="reasoning", lang="ru")

    answer = kept[-1]
    assert answer["content"].rstrip().endswith("символов]")
    assert "[обрезано:" in answer["content"]
    assert estimate_tokens(answer["content"], "reasoning", "ru") <= 200


def test_a_generated_page_no_longer_overflows_the_reasoning_prompt():
    """The measured failure: 43 604 characters of HTML plus a one-line question."""
    big = _html("x" * 43_580)
    rows = _rows(
        ("user", "make a detailed animated page"),
        ("assistant", big),
        ("user", "why is the preview blank?"),
    )

    from app.context_budget import context_budget
    from app.utils import build_context_prompt, estimate_tokens, reasoning_budget_tokens

    budget = context_budget(24_576, fixed_tokens=1_700, thinking_tokens=reasoning_budget_tokens(24_576))
    available = int(budget.available * 0.85)

    with patch("app.db.get_session_messages", return_value=rows):
        from app.db import get_session_text_history

        kept = get_session_text_history("s1", available, model_type="reasoning", lang="ru")

    history = build_context_prompt(kept, "ru")
    assert "```html" not in history
    assert estimate_tokens(history, "reasoning", "ru") <= available
    assert "why is the preview blank?" in history


def test_the_reasoning_coefficient_wins_over_the_global_character_estimate():
    """The validator used 2.0 chars/token and the budget 3.0 — the whole bug."""
    from app.utils import estimate_tokens

    assert estimate_tokens("x" * 2_000, "reasoning", "ru", token_chars=3) == 1_001
    assert estimate_tokens("x" * 2_000, "multimodal", "ru", token_chars=3) == 801


def test_the_fixed_prompt_is_measured_not_assumed():
    from modules.base import BaseModule

    app = MagicMock()
    app.config = {"TEMPLATE_OVERHEAD_TOKENS": 800, "TOKEN_CHARS": 3}
    app.modules = {}
    module = BaseModule(app)

    measured = module._fixed_prompt_tokens("reasoning", "ru", 800)

    assert measured > 800


def test_the_history_sentence_blames_the_history_and_the_generic_one_does_not():
    from modules.base import prompt_too_long_msgid

    assert prompt_too_long_msgid(context_tokens=8_000, max_tokens=10_000) == (
        "Session history is too long — start a new chat"
    )
    assert prompt_too_long_msgid(context_tokens=0, max_tokens=10_000) == (
        "Request too long, please shorten the request"
    )
