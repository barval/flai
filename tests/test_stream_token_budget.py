"""The output budget is bounded by the window, not by a constant alone.

Measured 2026-12-12: a fixed 8 192 cut a 24 KB page inside its tool-call
arguments, and a small window would have granted a cap it had no room for.
"""

from __future__ import annotations

import pytest

from app.llamacpp_client import MAX_STREAM_TOKENS, _answer_token_budget
from app.tools import invalid_arguments_message
from app.utils import estimate_tokens

pytestmark = pytest.mark.unit


def test_a_large_window_grants_the_ceiling():
    budget = _answer_token_budget([{"role": "user", "content": "hi"}], None, 131072)

    assert budget == MAX_STREAM_TOKENS


def test_a_small_window_never_exceeds_what_the_prompt_leaves():
    prompt = "x" * 40000

    budget = _answer_token_budget([{"role": "user", "content": prompt}], None, 24576)

    assert 0 < budget < MAX_STREAM_TOKENS
    assert budget <= 24576 - estimate_tokens(prompt) - int(24576 * 0.05)


def test_a_short_window_still_grants_a_minimum():
    """A prompt that fills the window must not produce a negative cap."""
    budget = _answer_token_budget([{"role": "user", "content": "x" * 200000}], None, 8192)

    assert budget == 512


def test_the_tool_catalogue_counts_towards_the_prompt():
    tools = [{"type": "function", "function": {"name": "x", "description": "d" * 20000}}]

    with_tools = _answer_token_budget([{"role": "user", "content": "hi"}], tools, 24576)
    without_tools = _answer_token_budget([{"role": "user", "content": "hi"}], None, 24576)

    assert with_tools < without_tools


def test_the_truncated_message_tells_the_model_to_stop_repeating():
    message = invalid_arguments_message("en", "write_document", truncated=True)

    assert "cut off at the output limit" in message
    assert "Do not send the same payload again" in message
    assert "```html block" in message
