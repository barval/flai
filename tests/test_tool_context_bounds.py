# tests/test_tool_context_bounds.py
"""A bounded tool round must stay valid JSON, and a real file must be reported.

llama-server re-parses every tool call in the message history. Cutting the
arguments string as text produced invalid JSON, and the whole next request was
refused in 3 ms (measured 2026-12-10: a 14 KB page in one write_document call).
The user then read that the file was not created, while it was in the library.
"""

import json
import logging
from unittest.mock import patch

import pytest

from app.queue import _OMITTED_ARGUMENTS, RedisRequestQueue, _bounded_arguments, _saved_file_answer

pytestmark = pytest.mark.unit


@pytest.fixture
def queue():
    """The bounding method alone: no worker threads, no Redis, no app."""
    instance = RedisRequestQueue.__new__(RedisRequestQueue)
    instance.logger = logging.getLogger("test-tool-context")
    return instance


def _bound(queue, messages):
    with patch("app.queue.get_model_config", return_value={"context_length": 8192}), patch(
        "app.utils.estimate_tokens", return_value=1
    ):
        queue._bound_tool_context(messages, "ru")


def _call(arguments):
    return {
        "id": "call-1",
        "type": "function",
        "function": {"name": "write_document", "arguments": arguments},
    }


def test_an_oversized_call_keeps_valid_arguments(queue):
    page = "<!DOCTYPE html>\n<html lang=\"ru\">" + "x" * 20_000
    arguments = json.dumps({"name": "winter.html", "format": "html", "content": page}, ensure_ascii=False)
    messages = [{"role": "assistant", "content": "", "tool_calls": [_call(arguments)]}]

    _bound(queue, messages)

    bounded = messages[0]["tool_calls"][0]["function"]["arguments"]
    parsed = json.loads(bounded)  # the server must be able to re-parse it
    assert parsed["name"] == "winter.html"
    assert parsed["format"] == "html"
    assert parsed["content"].startswith("[left out to fit the context window")
    assert page not in bounded


def test_a_call_within_the_cap_is_untouched(queue):
    arguments = json.dumps({"name": "notes.md", "format": "md", "content": "short"})
    messages = [{"role": "assistant", "content": "", "tool_calls": [_call(arguments)]}]

    _bound(queue, messages)

    assert messages[0]["tool_calls"][0]["function"]["arguments"] == arguments


def test_unparsable_arguments_become_a_valid_placeholder():
    assert json.loads(_bounded_arguments('{"content": "cut off here')) == json.loads(_OMITTED_ARGUMENTS)
    assert json.loads(_bounded_arguments("[]")) == json.loads(_OMITTED_ARGUMENTS)


def test_an_oversized_tool_result_is_still_shortened(queue):
    """A tool result is plain text: cutting it cannot break JSON."""
    messages = [{"role": "tool", "tool_call_id": "call-1", "content": "x" * 20_000}]

    _bound(queue, messages)

    shortened = messages[0]["content"]
    assert len(shortened) < 20_000
    assert "did not fit the context window" in shortened


def test_every_argument_string_survives_the_bound(queue):
    page = "{" + '"' * 500 + "}" * 9000
    calls = [
        _call(json.dumps({"name": "a.html", "format": "html", "content": page})),
        _call(json.dumps({"name": "b.json", "format": "json", "content": ["x"] * 4000})),
        _call(json.dumps({"name": "c.md", "format": "md", "content": "tiny"})),
    ]
    messages = [
        {"role": "assistant", "content": "", "tool_calls": calls},
        {"role": "tool", "tool_call_id": "call-1", "content": "saved"},
    ]

    _bound(queue, messages)

    for call in messages[0]["tool_calls"]:
        json.loads(call["function"]["arguments"])  # raises on the measured defect


def test_a_failed_round_answers_with_the_writer_that_succeeded():
    calls = [
        ("net_ping", "64 bytes from 203.0.113.42"),
        ("write_document", "Saved as winter_clearing.html (14 KB) in your documents."),
    ]
    assert _saved_file_answer(calls).startswith("Saved as winter_clearing.html")


def test_a_refused_write_is_not_an_answer():
    assert _saved_file_answer([("write_document", "⚠️ The content did not pass validation")]) == ""
    assert _saved_file_answer([]) == ""
