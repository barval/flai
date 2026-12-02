"""An unexpected failure must not show the exception to the person.

Measured 2026-12-02: a task died on a FileNotFoundError and the chat received
"⚠️ Ошибка: [Errno 2] No such file or directory: '<session>/…_music.mp4'" — a raw
exception with an internal path. The person now gets a localized sentence and the
trace stays in the log.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.queue import RedisRequestQueue

pytestmark = pytest.mark.unit


def _text(app, task):
    return RedisRequestQueue._task_failure_text(SimpleNamespace(app=app), task)


def test_an_unexpected_failure_is_a_localized_sentence(app):
    text = _text(app, {"lang": "en", "data": {"type": "video"}})

    assert text.startswith("⚠️ ")
    assert "Errno" not in text
    assert "No such file" not in text


def test_a_transcription_failure_keeps_its_own_sentence(app):
    text = _text(app, {"lang": "en", "data": {"type": "api_transcribe"}})

    assert text.startswith("⚠️ ")
    assert "recognize" in text.lower()


def test_the_russian_sentence_is_russian(app):
    text = _text(app, {"lang": "ru", "data": {"type": "video"}})

    assert "Внутренняя ошибка" in text
