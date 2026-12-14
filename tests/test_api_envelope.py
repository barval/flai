"""The public API returns the prose of a media message, not its web envelope.

Media handlers store {"prefix", "text"} so the web UI can draw a caption. The API
sent that JSON verbatim (measured 2026-12-13: an image request answered with the
envelope instead of the sentence).
"""

from __future__ import annotations

import pytest

from app.api_bridge import result_text, sanitize_api_task_result, unwrap_message_text

pytestmark = pytest.mark.unit

ENVELOPE = '{"prefix": "🎨 Image generated for: ", "text": "a red circle"}'


def test_an_envelope_becomes_one_sentence():
    assert unwrap_message_text(ENVELOPE) == "🎨 Image generated for: a red circle"


def test_a_music_envelope_with_lyrics_is_unwrapped_too():
    text = '{"prefix": "🎵 Song: ", "text": "about Romashka", "lyrics": "[verse]"}'
    assert unwrap_message_text(text) == "🎵 Song: about Romashka"


def test_plain_text_and_model_json_are_left_alone():
    assert unwrap_message_text("просто ответ") == "просто ответ"
    assert unwrap_message_text('{"answer": 42}') == '{"answer": 42}'


def test_result_text_unwraps_the_response_and_the_messages():
    assert result_text({"response": ENVELOPE}) == "🎨 Image generated for: a red circle"
    assert result_text({"messages": [{"response": ENVELOPE}]}) == "🎨 Image generated for: a red circle"


def test_the_task_result_carries_the_same_prose():
    safe = sanitize_api_task_result({"response": ENVELOPE, "file_path": "/private/x.png"})
    assert safe["response"] == "🎨 Image generated for: a red circle"
    assert "file_path" not in safe
