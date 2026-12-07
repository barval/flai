"""A transcription never waits on the card it does not use.

Measured 2026-12-02: a message with a clip and a song sat at "waiting for GPU"
forever. The transcription task carries `file_type: audio/mpeg`, and the model
mapping had a rule that sends anything with an audio file type to the
multimodal model — so the fast worker took `_gpu_lock` before the task ran. The
task then asked for the same non-reentrant lock for its router call and blocked
on itself.

Two things are pinned here: transcription never resolves to a chat model, and a
task that may already be under the worker's lock does not take it again.
"""

from __future__ import annotations

import inspect
from unittest.mock import Mock

import pytest

from app.queue import RedisRequestQueue

pytestmark = pytest.mark.unit


def _queue(config=None):
    queue = RedisRequestQueue.__new__(RedisRequestQueue)
    queue.app = Mock()
    queue.app.config = config or {}
    return queue


def test_a_transcription_task_never_resolves_to_a_chat_model():
    queue = _queue()

    model = queue._get_model_for_task({"data": {"type": "transcribe_audio", "file_type": "audio/mpeg"}})

    assert model == "none"


def test_a_transcription_task_with_a_task_type_does_the_same():
    queue = _queue()

    model = queue._get_model_for_task(
        {"type": "transcribe_audio", "data": {"type": "transcribe_audio", "file_type": "audio/wav"}}
    )

    assert model == "none"


def test_a_gpu_transcription_asks_for_whisper_not_the_chat_model():
    queue = _queue({"WHISPER_GPU": True})

    model = queue._get_model_for_task({"data": {"type": "transcribe_audio", "file_type": "audio/mpeg"}})

    assert model == "whisper"


def test_the_pre_transcription_router_call_does_not_take_the_lock_twice():
    source = inspect.getsource(RedisRequestQueue._process_transcribe_task)
    start = source.index("if typed_text and not has_voice_item")
    block = source[start : source.index("file_is_soundtrack = bool(asks_for_media)")]

    assert "if self._get_model_for_task(task) in _GPU_LOCK_MODELS:" in block
    # Exactly one acquisition, and only on the branch where the worker did not
    # already take it for this task.
    assert block.count("with self._gpu_lock:") == 1
    assert block.index("else:") < block.index("with self._gpu_lock:")
