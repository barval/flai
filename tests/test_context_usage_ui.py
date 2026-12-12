# tests/test_context_usage_ui.py
"""The context-window fill indicator beside the composer (static checks)."""

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def test_the_indicator_sits_in_the_composer_row_after_deep_analysis():
    html = _read("app/templates/chat.html")
    row = html[html.index('<div class="rlm-controls">'):html.index('<div class="message-input">')]
    assert 'id="context-usage"' in row
    assert row.index('id="rlm-toggle"') < row.index('id="context-usage"'), "right after the toggle"
    assert 'js/chat-context-usage.js' in html
    assert "window.CONTEXT_WINDOW = {{ context_window|tojson }}" in html


def test_the_window_is_the_answering_models_context_length():
    route = _read("app/routes/chat.py")
    assert 'answer_role = "universal" if universal_mode_enabled() else "reasoning"' in route
    assert 'get_model_config(answer_role)' in route
    assert "context_window=context_window" in route


def test_the_indicator_shows_used_amount_then_its_share():
    js = _read("app/static/js/chat-context-usage.js")
    assert "window.updateContextUsage = function (tokens)" in js
    assert "used / windowSize" in js
    assert "formatTokens(used) + ' (' + percent + '%)'" in js
    assert "message-input" in js
    assert "percent <= 75" in js
    assert "percent > 75 && percent <= 95" in js
    assert "percent >= 96" in js


def test_the_badge_has_three_colour_bands():
    css = _read("app/static/css/chat.css")
    for band in (".context-usage-low", ".context-usage-mid", ".context-usage-high"):
        assert f"{band} {{" in css, band
        assert f"body.dark-theme {band} {{" in css, band
    block = css[css.index("\n.context-usage {"):css.index("\n.assistant-message .rlm-trace")]
    assert "background" not in block, "colour is text only, no filled badge"
    assert "align-self: center" in block, "mobile row stretches its children"

    phone = css[css.index("The context badge is the newcomer"):][:800]
    assert ".chat-container .context-usage {" in phone
    assert "gap: 0.2rem;" in phone, "the badge must not push Send off a 360px screen"
    assert "font-size: 0.72rem;" in phone


def test_both_conversations_and_a_live_answer_update_it():
    assert "window.updateContextUsage(lastPromptTokens)" in _read("app/static/js/chat-messages.js")
    assert "window.updateContextUsage(lastPromptTokens)" in _read("app/static/js/chat-tasks.js")
    assert "window.updateContextUsage(data.result.context_tokens || data.result.prompt_tokens)" in _read(
        "app/static/js/events.js"
    )


def test_the_badge_reads_the_last_calls_prompt_not_the_billed_sum():
    """prompt_tokens sums every call of the request (router + each tool round),
    so five plain answers all reported ~12.2K of a ~8K prompt (measured
    2026-12-12). The stored context_tokens is the newest call's prompt."""
    assert "messages[i].context_tokens || messages[i].prompt_tokens" in _read("app/static/js/chat-messages.js")
    db = _read("app/db.py")
    assert "context_tokens" in db
    assert "context_tokens=context_tokens" in _read("app/queue.py")
    utils = _read("app/utils.py")
    assert 'entry["last_prompt_tokens"] = int(prompt_tokens)' in utils


def test_the_prompt_size_is_announced_when_the_answer_starts():
    """The real usage chunk arrives after generation; the assembled prompt is
    measured first so the badge does not stay on the previous turn's value."""
    js = _read("app/static/js/events.js")
    assert "case 'context_usage':" in js
    assert "function onContextUsage(data)" in js
    queue = _read("app/queue.py")
    assert "def _publish_context_estimate(" in queue
    assert 'self._publish_stream_event(task, "context_usage", {"tokens": tokens})' in queue
    base = _read("modules/base.py")
    assert "on_prompt_ready: Callable[[int], None] | None = None" in base


def test_a_new_chat_resets_the_badge():
    js = _read("app/static/js/chat-sessions.js")
    block = js[js.index("function createNewSession"):js.index("function updateSessionTitle")]
    assert "window.updateContextUsage(0)" in block


def test_a_non_streamed_answer_updates_it_too():
    """An image, SVG or camera answer has no stream to finalize (measured 02:11)."""
    js = _read("app/static/js/events.js")
    completed = js[js.index("function handleCompletedResult"):js.index("function handleTranscriptionResult")]
    assert "window.updateContextUsage(result.context_tokens || result.prompt_tokens)" in completed
    assert "resultSessionId === currentSessionId" in completed

    message_new = js[js.index("function onMessageNew"):]
    assert "window.updateContextUsage(msg.context_tokens || msg.prompt_tokens)" in message_new
    assert "data.session_id === currentSessionId" in message_new
