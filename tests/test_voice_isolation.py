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
    with pytest.raises(v.IsolationTooLong):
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
        raise v.IsolationTooLong("too long")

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
