"""The tool loop must keep its prompt inside the model window.

Measured 2026-11-27: three rounds of a 20 KB drawing produced a 65 049-token
prompt for a 24 576-token window; llama-server truncated it, the model lost the
instructions and the answer stopped mid-tag.
"""

import pytest

from app.queue import RedisRequestQueue

pytestmark = pytest.mark.unit

BIG = "<svg>" + ("<circle cx=\"1\" cy=\"1\" r=\"2\"/>\n" * 1200) + "</svg>"


@pytest.fixture
def queue(monkeypatch):
    q = RedisRequestQueue.__new__(RedisRequestQueue)
    q.logger = type("L", (), {"warning": staticmethod(lambda *a, **k: None)})()
    monkeypatch.setattr("app.queue.get_model_config", lambda module: {"context_length": 4096})
    return q


def test_a_huge_drawing_is_shortened_before_the_next_round(queue):
    messages = [
        {"role": "system", "content": "system"},
        {"role": "assistant", "content": BIG,
         "tool_calls": [{"function": {"name": "write_document", "arguments": BIG}}]},
        {"role": "tool", "content": BIG},
    ]

    queue._bound_tool_context(messages, "ru")

    assert len(messages[1]["content"]) < len(BIG)
    assert "truncated" in messages[1]["content"]
    assert len(messages[1]["tool_calls"][0]["function"]["arguments"]) < len(BIG)


def test_the_oldest_tool_result_gives_way_first(queue):
    messages = [
        {"role": "system", "content": "system"},
        {"role": "tool", "content": BIG},
        {"role": "tool", "content": BIG},
    ]

    queue._bound_tool_context(messages, "ru")

    assert messages[1]["content"].startswith("[the tool result was left out")
    # The newest result is what the answer stands on: it stays, shortened.
    assert messages[2]["content"].startswith("<svg")


def test_the_system_prompt_is_never_shortened(queue):
    """The system message carries the whole conversation history.

    Measured 2026-12-08: a 29 739-character system prompt was cut to its first
    10 000 and last 2 000 characters, the page the follow-up had to change fell
    into the dropped middle, and the model answered with the truncation marker.
    """
    system = "правила. " * 2_000
    messages = [{"role": "system", "content": system}]

    queue._bound_tool_context(messages, "ru")

    assert messages[0]["content"] == system


def test_the_persons_own_message_is_never_shortened(queue):
    question = "слово " * 3_000
    messages = [{"role": "system", "content": "system"}, {"role": "user", "content": question}]

    queue._bound_tool_context(messages, "ru")

    assert messages[1]["content"] == question


def test_small_messages_pass_through_untouched(queue):
    messages = [{"role": "system", "content": "system"}, {"role": "user", "content": "привет"}]

    queue._bound_tool_context(messages, "ru")

    assert messages[1]["content"] == "привет"
