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
    assert seen["params"] == {"max_minutes": 10}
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


# --- Task 2: the seam inside AudioModule.transcribe() -------------------------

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


def test_transcribe_sends_cleaned_bytes(monkeypatch, audio_module):
    monkeypatch.setattr(v, "available", lambda force=False: True)
    monkeypatch.setattr(v, "isolate", lambda data, mime, name, **kw: b"CLEAN")
    sent = _capture_asr(monkeypatch)

    audio_module.transcribe(base64.b64encode(b"RAW").decode(), "audio/webm", "v.webm")

    assert sent["files"]["audio_file"][1] == b"CLEAN"


def test_transcribe_keeps_raw_bytes_when_isolation_fails(monkeypatch, audio_module):
    def boom(*args, **kwargs):
        raise v.IsolationError("sidecar down")

    monkeypatch.setattr(v, "available", lambda force=False: True)
    monkeypatch.setattr(v, "isolate", boom)
    sent = _capture_asr(monkeypatch)

    audio_module.transcribe(base64.b64encode(b"RAW").decode(), "audio/webm", "v.webm")

    assert sent["files"]["audio_file"][1] == b"RAW"


def test_transcribe_keeps_raw_bytes_when_too_long(monkeypatch, audio_module):
    def too_long(*args, **kwargs):
        raise v.IsolationTooLongError("too long")

    monkeypatch.setattr(v, "available", lambda force=False: True)
    monkeypatch.setattr(v, "isolate", too_long)
    sent = _capture_asr(monkeypatch)

    audio_module.transcribe(base64.b64encode(b"RAW").decode(), "audio/webm", "v.webm")

    assert sent["files"]["audio_file"][1] == b"RAW"


def test_transcribe_skips_isolation_when_unavailable(monkeypatch, audio_module):
    called = []
    monkeypatch.setattr(v, "available", lambda force=False: False)
    monkeypatch.setattr(v, "isolate", lambda *a, **k: called.append(1))
    sent = _capture_asr(monkeypatch)

    audio_module.transcribe(base64.b64encode(b"RAW").decode(), "audio/webm", "v.webm")

    assert called == []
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
        "VOICE_ISOLATION_TRANSCRIBE_MAX_MINUTES",
        "VOICE_ISOLATION_HEALTH_TTL_S",
    } <= set(keys)
    with app.app_context():
        assert setting("VOICE_ISOLATION_TRANSCRIBE_MAX_MINUTES") == 10
        assert setting("VOICE_ISOLATION_MAX_MINUTES") == 30


# --- Task 7: the tool, the lane and the task ---------------------------------

import contextlib
import json as _json

from app import tools as tools_module
from app.queue import RedisRequestQueue


class _FakeRequestQueue:
    def __init__(self):
        self.calls = []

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


def test_task_writes_one_wav_and_one_message(tmp_path, monkeypatch):
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "note.webm").write_bytes(b"RAW")
    queue = _task_queue(tmp_path, monkeypatch)

    result = queue._process_voice_isolate_task(_task())

    assert result["file_type"] == "audio/wav"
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
