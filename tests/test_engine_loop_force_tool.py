"""A narrowed catalogue leaves one tool; the model may still answer in prose.

Measured 2026-12-02: the second consecutive "make calm music" request answered
that the song was being created and would arrive in a separate message, without
calling generate_music, so no task was queued and no song arrived. The kernel had already narrowed the
catalogue to that one tool; the model simply ignored it.

The loop retries once with a forced function call when a round came back without
a tool call. The retry happens only when the caller names the tool, so a normal
multi-tool turn and a legitimate clarifying question are untouched.
"""

import pytest

from app.engine.loop import Turn, run_tool_loop

pytestmark = pytest.mark.unit


def _loop(generate, executed):
    return run_tool_loop(
        max_iterations=3,
        generate=generate,
        execute=lambda calls, text: executed.append(calls) or "done",
        is_cancelled=lambda: False,
        on_final_round=lambda: None,
        force_tool="generate_music",
    )


def test_a_prose_answer_is_retried_with_the_forced_tool():
    calls = []

    def generate(tool_choice):
        calls.append(tool_choice)
        if isinstance(tool_choice, dict):
            return Turn(tool_calls=[{"function": {"name": "generate_music", "arguments": "{}"}}])
        if len(calls) == 1:
            return Turn(text="Музыка создаётся")
        return Turn(text="готово")

    executed = []
    result = _loop(generate, executed)

    assert len(calls) == 3  # prose, forced call, then the final answer round
    assert calls[1] == {"type": "function", "function": {"name": "generate_music"}}
    assert executed and executed[0][0]["function"]["name"] == "generate_music"
    assert result.rounds == 2


def test_without_a_forced_tool_the_prose_answer_stands():
    calls = []

    def generate(tool_choice):
        calls.append(tool_choice)
        return Turn(text="просто ответ")

    executed = []
    result = run_tool_loop(
        max_iterations=3,
        generate=generate,
        execute=lambda calls, text: executed.append(calls) or "done",
        is_cancelled=lambda: False,
        on_final_round=lambda: None,
    )

    assert calls == [None]
    assert result.text == "просто ответ"


def test_a_tool_call_on_the_first_round_is_not_retried():
    calls = []

    def generate(tool_choice):
        calls.append(tool_choice)
        if len(calls) == 1:
            return Turn(tool_calls=[{"function": {"name": "generate_music", "arguments": "{}"}}])
        return Turn(text="готово")

    executed = []
    _loop(generate, executed)

    assert len(calls) == 2
    assert executed


def test_a_fenced_deliverable_is_not_replaced_by_the_forced_call():
    """The model may answer a narrowed tool request with the deliverable itself.

    Measured 2026-12-11: a finished ```html 3D scene was written in the first
    round, the forced music call replaced it, and the person received a note
    about music instead of the page.
    """
    page = "```html\n<html><body>scene</body></html>\n```"
    calls = []

    def generate(tool_choice):
        calls.append(tool_choice)
        return Turn(text=page)

    result = _loop(generate, [])

    assert len(calls) == 1
    assert result.text == page
