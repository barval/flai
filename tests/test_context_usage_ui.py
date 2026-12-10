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
    assert "window.updateContextUsage(data.result.prompt_tokens)" in _read("app/static/js/events.js")


def test_a_new_chat_resets_the_badge():
    js = _read("app/static/js/chat-sessions.js")
    block = js[js.index("function createNewSession"):js.index("function updateSessionTitle")]
    assert "window.updateContextUsage(0)" in block


def test_a_non_streamed_answer_updates_it_too():
    """An image, SVG or camera answer has no stream to finalize (measured 02:11)."""
    js = _read("app/static/js/events.js")
    completed = js[js.index("function handleCompletedResult"):js.index("function handleTranscriptionResult")]
    assert "window.updateContextUsage(result.prompt_tokens)" in completed
    assert "resultSessionId === currentSessionId" in completed

    message_new = js[js.index("function onMessageNew"):]
    assert "window.updateContextUsage(msg.prompt_tokens)" in message_new
    assert "data.session_id === currentSessionId" in message_new
