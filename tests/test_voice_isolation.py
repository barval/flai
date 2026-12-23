"""Client for the optional voice-isolator sidecar.

Every test drives the real module: only the two HTTP helpers and the settings
lookup are replaced, so the gating, the cache and the request shape are the
ones that ship.
"""

from __future__ import annotations

import pytest

from modules import voice_isolation as v


class _Resp:
    def __init__(self, status_code: int, payload=None):
        self.status_code = status_code
        self._payload = payload
        self.content = payload if isinstance(payload, bytes) else b""

    def json(self):
        return self._payload


def _settings(monkeypatch, **values):
    monkeypatch.setattr(v, "setting", lambda key, default=None: values.get(key, default))
    v.reset_availability_cache()


def test_available_false_without_url(monkeypatch):
    _settings(monkeypatch, VOICE_ISOLATION_URL="")

    def explode(*args, **kwargs):
        raise AssertionError("no request may be made without a configured URL")

    monkeypatch.setattr(v, "_get", explode)
    assert v.available(force=True) is False


def test_available_false_when_disabled(monkeypatch):
    _settings(monkeypatch, VOICE_ISOLATION_URL="http://iso:8002", VOICE_ISOLATION_ENABLED=False)
    monkeypatch.setattr(v, "_get", lambda *a, **k: _Resp(200, {"ok": True}))
    assert v.available(force=True) is False


def test_available_true_on_ok_health(monkeypatch):
    _settings(monkeypatch, VOICE_ISOLATION_URL="http://iso:8002", VOICE_ISOLATION_ENABLED=True)
    seen = {}

    def fake_get(url, **kwargs):
        seen["url"] = url
        return _Resp(200, {"ok": True})

    monkeypatch.setattr(v, "_get", fake_get)
    assert v.available(force=True) is True
    assert seen["url"] == "http://iso:8002/health"


def test_available_false_on_error_status(monkeypatch):
    _settings(monkeypatch, VOICE_ISOLATION_URL="http://iso:8002", VOICE_ISOLATION_ENABLED=True)
    monkeypatch.setattr(v, "_get", lambda *a, **k: _Resp(500, {}))
    assert v.available(force=True) is False


def test_available_false_on_connection_error(monkeypatch):
    _settings(monkeypatch, VOICE_ISOLATION_URL="http://iso:8002", VOICE_ISOLATION_ENABLED=True)

    def fake_get(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(v, "_get", fake_get)
    assert v.available(force=True) is False


def test_available_is_cached(monkeypatch):
    _settings(monkeypatch, VOICE_ISOLATION_URL="http://iso:8002", VOICE_ISOLATION_ENABLED=True)
    calls = []

    def fake_get(*args, **kwargs):
        calls.append(1)
        return _Resp(200, {"ok": True})

    monkeypatch.setattr(v, "_get", fake_get)
    assert v.available(force=True) is True
    assert v.available() is True
    assert len(calls) == 1


def test_isolate_posts_the_file_and_returns_wav(monkeypatch):
    _settings(monkeypatch, VOICE_ISOLATION_URL="http://iso:8002", VOICE_ISOLATION_ENABLED=True)
    seen = {}

    def fake_post(url, files=None, params=None, timeout=None):
        seen.update(url=url, files=files, params=params, timeout=timeout)
        return _Resp(200, b"RIFF-clean")

    monkeypatch.setattr(v, "_post", fake_post)
    out = v.isolate(b"raw-bytes", "audio/webm", "voice.webm", max_minutes=10)

    assert out == b"RIFF-clean"
    assert seen["url"] == "http://iso:8002/isolate"
    assert seen["params"] == {"max_minutes": 10, "format": "wav"}
    name, payload, mime = seen["files"]["file"]
    assert (name, payload, mime) == ("voice.webm", b"raw-bytes", "audio/webm")


def test_isolate_raises_too_long_on_413(monkeypatch):
    _settings(monkeypatch, VOICE_ISOLATION_URL="http://iso:8002", VOICE_ISOLATION_ENABLED=True)
    monkeypatch.setattr(v, "_post", lambda *a, **k: _Resp(413, {"reason": "too_long"}))
    with pytest.raises(v.IsolationTooLongError):
        v.isolate(b"raw", "audio/webm", "voice.webm", max_minutes=10)


def test_isolate_raises_on_server_error(monkeypatch):
    _settings(monkeypatch, VOICE_ISOLATION_URL="http://iso:8002", VOICE_ISOLATION_ENABLED=True)
    monkeypatch.setattr(v, "_post", lambda *a, **k: _Resp(500, {}))
    with pytest.raises(v.IsolationError):
        v.isolate(b"raw", "audio/webm", "voice.webm", max_minutes=10)


def test_isolate_raises_on_timeout(monkeypatch):
    _settings(monkeypatch, VOICE_ISOLATION_URL="http://iso:8002", VOICE_ISOLATION_ENABLED=True)

    def fake_post(*args, **kwargs):
        raise OSError("timed out")

    monkeypatch.setattr(v, "_post", fake_post)
    with pytest.raises(v.IsolationError):
        v.isolate(b"raw", "audio/webm", "voice.webm", max_minutes=10)


def test_status_reports_the_last_outcome(monkeypatch):
    _settings(monkeypatch, VOICE_ISOLATION_URL="http://iso:8002", VOICE_ISOLATION_ENABLED=True)
    monkeypatch.setattr(v, "_get", lambda *a, **k: _Resp(500, {}))
    v.available(force=True)
    state = v.status()
    assert state["available"] is False
    assert state["last_error"]


# --- Task 9: recognition is measured, and the seam is gone --------------------
#
# Measured on the reference CPU host with Whisper large-v3-turbo: cleaning a
# recording before recognition did not improve the transcript and made it worse
# in every case (a noisy sample lost "street" -> "streets" and "alive" ->
# "allied"; a heavy pink-noise mix degraded further). The automatic path was
# removed, so this test guards against it coming back unnoticed.

import base64
import logging

from modules.audio import AudioModule


class _AsrResp:
    status_code = 200
    headers = {"content-type": "application/json"}
    text = '{"text": "ok"}'

    def json(self):
        return {"text": "ok"}


@pytest.fixture
def audio_module(monkeypatch):
    module = AudioModule.__new__(AudioModule)
    module.logger = logging.getLogger("test.audio")
    module.available = True
    module.whisper_api_url = "http://whisper/asr"
    module.timeout = 5
    module.check_availability = lambda: None
    return module


def _capture_asr(monkeypatch):
    sent = {}

    def fake_post(url, files=None, params=None, timeout=None):
        sent.update(url=url, files=files, params=params)
        return _AsrResp()

    monkeypatch.setattr("modules.audio.requests.post", fake_post)
    return sent


def test_transcribe_sends_the_audio_as_it_arrived(monkeypatch, audio_module):
    monkeypatch.setattr(v, "available", lambda force=False: True)

    def refuse(*args, **kwargs):
        raise AssertionError("transcription must not wait for the isolator")

    monkeypatch.setattr(v, "isolate", refuse)
    sent = _capture_asr(monkeypatch)

    audio_module.transcribe(base64.b64encode(b"RAW").decode(), "audio/webm", "v.webm")

    assert sent["files"]["audio_file"][1] == b"RAW"


# --- Task 4: settings group and defaults -------------------------------------

from app import settings_registry
from app.config import setting


def test_voice_settings_group(app):
    title, keys = settings_registry.GROUPS["voice"]
    assert title
    assert {
        "VOICE_ISOLATION_URL",
        "VOICE_ISOLATION_ENABLED",
        "VOICE_ISOLATION_TIMEOUT_S",
        "VOICE_ISOLATION_MAX_MB",
        "VOICE_ISOLATION_MAX_MINUTES",
        "VOICE_ISOLATION_ACTION_MAX_SECONDS",
        "VOICE_ISOLATION_VRAM_MB",
        "VOICE_ISOLATION_HEALTH_TTL_S",
    } <= set(keys)
    with app.app_context():
        assert setting("VOICE_ISOLATION_ACTION_MAX_SECONDS") == 300
        assert setting("VOICE_ISOLATION_MAX_MINUTES") == 30
        assert setting("VOICE_ISOLATION_TIMEOUT_S") == 7200
        # 0 means "derive from the chunk": the measured table answers 8500 for
        # the checkpoint's own 8 s chunk.
        assert setting("VOICE_ISOLATION_VRAM_MB") == 0
        from app.vram_estimate import voice_isolation_vram_mb

        assert voice_isolation_vram_mb(0) == 8500
        # Shipped chunk: 2 s. 0.5 s and 1 s were audibly worse on real
        # recordings (2026-12-05), so the reserve is the 2 s row.
        assert setting("VOICE_ISOLATION_CHUNK_SECONDS") == 2
        assert voice_isolation_vram_mb(setting("VOICE_ISOLATION_CHUNK_SECONDS")) == 3200


# --- Task 7: the tool, the lane and the task ---------------------------------

import contextlib
import json as _json

from app import tools as tools_module
from app.queue import RedisRequestQueue


class _FakeRedis:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def incrby(self, key, amount):
        self.store[key] = int(self.store.get(key, 0)) + int(amount)
        return self.store[key]

    def expire(self, key, ttl):
        return True


class _FakeRequestQueue:
    def __init__(self):
        self.calls = []
        self.redis = _FakeRedis()

    def add_request(self, user_id, session_id, data, user_class, lang="ru", task_type=None):
        self.calls.append(
            {
                "user_id": user_id,
                "session_id": session_id,
                "data": data,
                "user_class": user_class,
                "lang": lang,
                "task_type": task_type,
            }
        )
        return "req-1", {"position": 0}


class _FakeApp:
    def __init__(self):
        self.request_queue = _FakeRequestQueue()


class _BaseModule:
    def _(self, text, lang="ru"):
        return text


def _ctx(**overrides):
    context = {
        "app": _FakeApp(),
        "user_id": "alice",
        "lang": "en",
        "user_class": 2,
        "current_session_id": "session-1",
        "current_message_id": 41,
        "message_text": "isolate the voice",
        # The typed text of the message, distinct from the transcript: the tool
        # refuses a message that carries no typed request (a dictation).
        "display_text": "isolate the voice",
    }
    context.update(overrides)
    return context


def _plain_locale(monkeypatch):
    """Keep the tool's sentences readable without a Flask app context."""
    monkeypatch.setattr(tools_module, "force_locale", lambda lang: contextlib.nullcontext())
    monkeypatch.setattr(tools_module, "_", lambda text: text)


def test_isolate_voice_is_advertised():
    names = {item["function"]["name"] for item in tools_module.TOOL_DEFINITIONS}

    assert "isolate_voice" in names
    assert "isolate_voice" in tools_module._EXECUTOR_MAP


def test_tool_refuses_without_audio(monkeypatch):
    _plain_locale(monkeypatch)
    monkeypatch.setattr(v, "available", lambda force=False: True)
    monkeypatch.setattr(tools_module, "_message_audio_attachment", lambda *args: None)

    result = tools_module._exec_isolate_voice(_ctx())

    assert result.startswith("⚠️ ")


def test_tool_refuses_without_a_message_id(monkeypatch):
    _plain_locale(monkeypatch)
    monkeypatch.setattr(v, "available", lambda force=False: True)

    result = tools_module._exec_isolate_voice(_ctx(current_message_id=None))

    assert result.startswith("⚠️ ")


def test_tool_refuses_when_the_sidecar_is_down(monkeypatch):
    _plain_locale(monkeypatch)
    monkeypatch.setattr(v, "available", lambda force=False: False)
    context = _ctx()

    result = tools_module._exec_isolate_voice(context)

    assert result.startswith("⚠️ ")
    assert context["app"].request_queue.calls == []


def test_tool_enqueues_voice_isolate(monkeypatch):
    _plain_locale(monkeypatch)
    monkeypatch.setattr(v, "available", lambda force=False: True)
    monkeypatch.setattr(
        tools_module,
        "_message_audio_attachment",
        lambda *args: {
            "file_path": "session-1/a.webm",
            "file_data": None,
            "file_name": "note.webm",
            "file_type": "audio/webm",
        },
    )
    context = _ctx()

    result = tools_module._exec_isolate_voice(context)

    assert result and not result.startswith("⚠️ ")
    call = context["app"].request_queue.calls[0]
    assert call["task_type"] == "voice_isolate"
    assert call["data"]["type"] == "voice_isolate"
    assert call["data"]["file_path"] == "session-1/a.webm"
    assert call["data"]["file_name"] == "note.webm"


def test_voice_isolate_rides_the_cpu_lane():
    queue = RedisRequestQueue.__new__(RedisRequestQueue)

    assert queue._classify_task({"type": "voice_isolate", "data": {"type": "voice_isolate"}}) == "crawl"
    assert queue._classify_task({"data": {"type": "voice_isolate"}}) == "crawl"


def _task_queue(tmp_path, monkeypatch, cleaned=b"RIFF-clean"):
    queue = RedisRequestQueue.__new__(RedisRequestQueue)
    queue.logger = logging.getLogger("test.queue")
    queue.app = type("App", (), {})()
    queue.app.config = {"UPLOAD_FOLDER": str(tmp_path)}
    queue.app.modules = {"base": _BaseModule()}
    queue._is_task_cancelled = lambda task_id: False
    queue.captured = {}
    queue._build_error_response = lambda *args, **kwargs: {"status": "error"}

    def _save_and_respond(session_id, text, model_name, process_time, **kwargs):
        queue.captured.update(
            session_id=session_id, text=text, model_name=model_name, process_time=process_time, **kwargs
        )
        return {"status": "completed", **kwargs}

    queue._save_and_respond = _save_and_respond
    monkeypatch.setattr(v, "isolate", lambda *args, **kwargs: cleaned)
    return queue


def _task(path="raw/note.webm"):
    return {
        "id": "task-1",
        "session_id": "session-1",
        "lang": "en",
        "data": {
            "type": "voice_isolate",
            "text": "isolate the voice",
            "file_path": path,
            "file_name": "note.webm",
            "file_type": "audio/webm",
        },
    }


def test_task_writes_one_file_and_one_message(tmp_path, monkeypatch):
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "note.webm").write_bytes(b"RAW")
    queue = _task_queue(tmp_path, monkeypatch)

    result = queue._process_voice_isolate_task(_task())

    assert result["file_type"] == "audio/mpeg"
    written = tmp_path / "session-1" / result["file_name"]
    assert written.read_bytes() == b"RIFF-clean"
    payload = _json.loads(queue.captured["text"])
    assert payload["text"] == "isolate the voice"
    assert payload["prefix"].startswith("🎧")
    assert queue.captured["file_path"] == f"session-1/{result['file_name']}"


def test_task_answers_too_long_without_writing(tmp_path, monkeypatch):
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "note.webm").write_bytes(b"RAW")
    queue = _task_queue(tmp_path, monkeypatch)

    def too_long(*args, **kwargs):
        raise v.IsolationTooLongError("too long")

    monkeypatch.setattr(v, "isolate", too_long)

    assert queue._process_voice_isolate_task(_task()) == {"status": "error"}
    assert list(tmp_path.glob("session-1/*")) == []


def test_task_reports_a_missing_attachment(tmp_path, monkeypatch):
    queue = _task_queue(tmp_path, monkeypatch)

    assert queue._process_voice_isolate_task(_task("raw/gone.webm")) == {"status": "error"}
    assert queue.captured == {}


# --- The sidecar's own contract (services/voice-isolator/app.py) --------------
#
# The HTTP answer used to carry the decoded frames without a RIFF header: the
# task then stored a file every player calls corrupt. Measured on the reference
# host, the 200 response began with PCM samples, not "RIFF".

import importlib.util
import io as _io
import wave as _wave
from pathlib import Path as _Path


def _sidecar_module():
    path = _Path(__file__).resolve().parent.parent / "services" / "voice-isolator" / "app.py"
    spec = importlib.util.spec_from_file_location("voice_isolator_sidecar", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_silence(target, seconds=0.1):
    with _wave.open(target, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(48000)
        handle.writeframes(b"\x00\x00" * int(48000 * seconds))


def test_sidecar_answers_a_playable_wav(monkeypatch):
    module = _sidecar_module()
    monkeypatch.setattr(module, "_duration_s", lambda path: 10.0)
    monkeypatch.setattr(module, "_to_wav", lambda source, target: _write_silence(target))
    monkeypatch.setattr(module, "_isolate", lambda source, target, **kwargs: _write_silence(target))

    response = module.app.test_client().post(
        "/isolate?max_minutes=1",
        data={"file": (_io.BytesIO(b"raw-bytes"), "note.webm")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    assert response.mimetype == "audio/wav"
    assert response.data[:4] == b"RIFF"
    with _wave.open(_io.BytesIO(response.data), "rb") as handle:
        assert (handle.getframerate(), handle.getnchannels(), handle.getsampwidth()) == (48000, 1, 2)


def test_sidecar_refuses_a_recording_over_the_limit(monkeypatch):
    module = _sidecar_module()
    monkeypatch.setattr(module, "_duration_s", lambda path: 120.0)

    response = module.app.test_client().post(
        "/isolate?max_minutes=1",
        data={"file": (_io.BytesIO(b"raw-bytes"), "note.webm")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 413
    assert response.get_json()["reason"] == "too_long"


# --- The attachment is visible to the chat model ------------------------------

def test_isolate_voice_survives_a_narrowed_catalogue():
    """The kernel may pick another tool; losing this one loses the whole action."""
    from app import tools as tools_module

    names = {item["function"]["name"] for item in tools_module.select_tool_definitions(("calculator",))}

    assert "isolate_voice" in names


def test_the_attachment_helper_takes_a_video(monkeypatch):
    import app.database as database
    from app import tools as tools_module

    row = {
        "content": '[{"type": "text", "text": "выдели голос"}, '
        '{"type": "video", "file_type": "video/mp4", "file_name": "clip.mp4", "file_path": "s/clip.mp4"}]',
        "file_type": "video/mp4",
        "file_name": "clip.mp4",
        "file_path": "s/clip.mp4",
        "file_data": None,
    }

    class _Cursor:
        def execute(self, *args, **kwargs):
            return None

        def fetchone(self):
            return row

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def cursor(self):
            return _Cursor()

    monkeypatch.setattr(database, "get_db", lambda: _Conn())

    found = tools_module._message_audio_attachment("session-1", 7)

    assert found["file_path"] == "s/clip.mp4"
    assert found["file_type"] == "video/mp4"


def test_tool_refuses_before_promising_when_the_recording_is_too_long(tmp_path, monkeypatch):
    """The chat promised "cleaning has started" and the task then failed on the limit."""
    _plain_locale(monkeypatch)
    monkeypatch.setattr(v, "available", lambda force=False: True)
    monkeypatch.setattr(tools_module, "_message_audio_attachment", lambda *args: {
        "file_path": "session-1/a.mp3", "file_data": None, "file_name": "a.mp3", "file_type": "audio/mpeg",
    })
    monkeypatch.setattr(tools_module, "_attachment_bytes", lambda *args: b"bytes")
    monkeypatch.setattr(v, "duration", lambda *args, **kwargs: 400.0)
    context = _ctx()
    context["app"].config = {"UPLOAD_FOLDER": str(tmp_path)}

    result = tools_module._exec_isolate_voice(context)

    assert result.startswith("⚠️ ")
    assert "400" in result
    assert context["app"].request_queue.calls == []


def test_tool_promises_the_measured_wait(tmp_path, monkeypatch):
    _plain_locale(monkeypatch)
    monkeypatch.setattr(v, "available", lambda force=False: True)
    monkeypatch.setattr(tools_module, "_message_audio_attachment", lambda *args: {
        "file_path": "session-1/a.mp3", "file_data": None, "file_name": "a.mp3", "file_type": "audio/mpeg",
    })
    monkeypatch.setattr(tools_module, "_attachment_bytes", lambda *args: b"bytes")
    monkeypatch.setattr(v, "duration", lambda *args, **kwargs: 30.0)
    context = _ctx()
    context["app"].config = {"UPLOAD_FOLDER": str(tmp_path)}

    result = tools_module._exec_isolate_voice(context)

    assert not result.startswith("⚠️ ")
    assert "8" in result
    assert context["app"].request_queue.calls


# --- Cancellation: the flag ends the sidecar's process -----------------------

def test_sidecar_cancel_terminates_the_running_child(monkeypatch):
    module = _sidecar_module()

    class _Proc:
        def __init__(self):
            self.terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.terminated = True

    proc = _Proc()
    monkeypatch.setattr(module, "_active", proc)
    module._cancelled.clear()

    response = module.app.test_client().post("/cancel")

    assert response.status_code == 200
    assert response.get_json()["cancelled"] is True
    assert proc.terminated is True


def test_sidecar_answers_cancelled_when_the_child_was_killed(monkeypatch):
    module = _sidecar_module()
    monkeypatch.setattr(module, "_duration_s", lambda path: 10.0)
    monkeypatch.setattr(module, "_to_wav", lambda source, target: None)

    def killed(source, target, **kwargs):
        module._cancelled.set()
        raise RuntimeError("voice-isolate failed")

    monkeypatch.setattr(module, "_isolate", killed)

    response = module.app.test_client().post(
        "/isolate?max_minutes=5",
        data={"file": (_io.BytesIO(b"raw-bytes"), "note.webm")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 499
    assert response.get_json()["reason"] == "cancelled"


def test_client_cancel_reports_a_killed_process(monkeypatch):
    _settings(monkeypatch, VOICE_ISOLATION_URL="http://iso:8002", VOICE_ISOLATION_ENABLED=True)
    monkeypatch.setattr(v, "_post", lambda *args, **kwargs: _Resp(200, {"ok": True, "cancelled": True}))

    assert v.cancel() is True


def test_cancelling_the_task_ends_the_sidecar_run(tmp_path, monkeypatch):
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "note.webm").write_bytes(b"RAW")
    queue = _task_queue(tmp_path, monkeypatch)
    flags = iter([False, True])
    queue._is_task_cancelled = lambda task_id: next(flags, True)
    stopped = []
    monkeypatch.setattr(v, "cancel", lambda: stopped.append(1) or True)

    def slow(*args, **kwargs):
        import time as _time

        _time.sleep(2)
        return b"RIFF-clean"

    monkeypatch.setattr(v, "isolate", slow)

    assert queue._process_voice_isolate_task(_task()) == {"status": "error"}
    assert stopped == [1]


def test_tool_states_seconds_for_a_short_recording(tmp_path, monkeypatch):
    """A 10 s file took seconds; the reply used to round it up to a minute."""
    _plain_locale(monkeypatch)
    monkeypatch.setattr(v, "available", lambda force=False: True)
    monkeypatch.setattr(v, "device", lambda: "cuda")
    monkeypatch.setattr(tools_module, "_message_audio_attachment", lambda *args: {
        "file_path": "session-1/a.mp3", "file_data": None, "file_name": "a.mp3", "file_type": "audio/mpeg",
    })
    monkeypatch.setattr(tools_module, "_attachment_bytes", lambda *args: b"bytes")
    monkeypatch.setattr(v, "duration", lambda *args, **kwargs: 10.0)
    context = _ctx()
    context["app"].config = {"UPLOAD_FOLDER": str(tmp_path)}

    result = tools_module._exec_isolate_voice(context)

    assert "seconds" in result
    assert "13" in result


def test_tool_refuses_a_dictated_message(monkeypatch):
    """A dictation carries a transcript, not a request to clean it.

    The kernel still names isolate_voice for such a message, and the model once
    called it on "how do you hear me"; the executor answers instead of queueing.
    """
    _plain_locale(monkeypatch)
    monkeypatch.setattr(v, "available", lambda force=False: True)
    monkeypatch.setattr(tools_module, "_message_audio_attachment", lambda *args: {
        "file_path": "session-1/a.webm", "file_data": None, "file_name": "a.webm", "file_type": "audio/webm",
    })
    context = _ctx(display_text="")

    result = tools_module._exec_isolate_voice(context)

    assert result == "⚠️ No cleaning was requested for this message."
    assert context["app"].request_queue.calls == []


def test_a_dictated_turn_is_offered_the_whole_catalogue_without_cleaning(monkeypatch):
    """Removing the tool from the kernel's selection left only the document tools.

    A dictated message has no typed text; the catalogue is rebuilt from the full
    list minus isolate_voice so the model neither cleans nor saves the transcript.
    """
    from app.queue import _chat_tools_for_turn

    fake = [
        {"function": {"name": "view_image"}},
        {"function": {"name": "generate_music"}},
        {"function": {"name": "isolate_voice"}},
    ]
    monkeypatch.setattr(
        "app.queue.select_tool_definitions",
        lambda selected, lang="ru": list(fake)
        if selected is None
        else [item for item in fake if item["function"]["name"] in selected],
    )
    tools = _chat_tools_for_turn({"data": {"display_text": ""}}, ("view_image",), "ru")
    names = {item["function"]["name"] for item in tools}
    assert "isolate_voice" not in names
    assert {"view_image", "generate_music"} <= names


class TestChunkBudget:
    """The isolation peak is the render chunk, measured on a 20 s clip."""

    def test_the_table_follows_the_chunk(self):
        from app.vram_estimate import voice_isolation_vram_mb

        assert [voice_isolation_vram_mb(chunk) for chunk in (0, 0.5, 1, 2, 4, 8)] == [
            8500,
            1200,
            2200,
            3200,
            4800,
            8500,
        ]

    def test_an_unmeasured_chunk_is_charged_at_the_next_larger_one(self):
        from app.vram_estimate import voice_isolation_vram_mb

        assert voice_isolation_vram_mb(3) == 4800
        assert voice_isolation_vram_mb(20) == 8500

    def test_the_sidecar_receives_the_chunk_only_when_one_is_set(self):
        from modules.voice_isolation import _isolate_params

        assert _isolate_params(5, "mp3") == {"max_minutes": 5, "format": "mp3"}
        params = _isolate_params(5, "mp3", 1.0, 0.5)
        assert params["chunk_seconds"] == 1.0
        assert params["overlap_seconds"] == 0.5
        assert "chunk_seconds" not in _isolate_params(5, "mp3", 0, 0)
