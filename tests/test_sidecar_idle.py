"""Idle sidecar unloading: watcher decisions, on-demand wake and module hooks."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import sidecar_idle


class _FakePipe:
    def __init__(self, redis):
        self.redis = redis
        self.ops = []

    def set(self, key, value, ex=None):
        self.ops.append(("set", key, value, ex))
        return self

    def delete(self, key):
        self.ops.append(("delete", key))
        return self

    def execute(self):
        for op in self.ops:
            if op[0] == "set":
                self.redis.set(op[1], op[2], ex=op[3])
            else:
                self.redis.delete(op[1])
        return self.ops


class _FakeRedis:
    def __init__(self):
        self.data = {}

    def set(self, key, value, ex=None):
        self.data[key] = value
        return True

    def get(self, key):
        return self.data.get(key)

    def exists(self, key):
        return 1 if key in self.data else 0

    def delete(self, key):
        return 1 if self.data.pop(key, None) is not None else 0

    def pipeline(self):
        return _FakePipe(self)


def _app(config=None):
    redis = _FakeRedis()
    config = config or {
        "SVG_TRACE_IDLE_TIMEOUT_S": 60,
        "SVG_TRACE_URL": "http://trace:8010",
        "WHISPER_IDLE_TIMEOUT_S": 0,
        "WHISPER_API_URL": "",
        "CRAWLER_IDLE_TIMEOUT_S": 0,
        "CRAWLER_URL": "",
    }
    return SimpleNamespace(
        config=config,
        request_queue=SimpleNamespace(redis=redis),
    ), redis


@pytest.mark.unit
def test_check_once_stops_an_idle_running_sidecar(monkeypatch):
    app, redis = _app()
    redis.set(sidecar_idle._KEY_LAST_USED.format("svg-trace"), str(time.time() - 120))
    monkeypatch.setattr(sidecar_idle, "_container_state", lambda name: "running")
    calls = []
    monkeypatch.setattr(
        sidecar_idle,
        "_docker_control",
        lambda action, container, timeout=30.0: calls.append((action, container)) or True,
    )

    sidecar_idle._check_once(app)

    assert calls == [("stop", "flai-svg-trace")]
    assert sidecar_idle._KEY_IDLE.format("svg-trace") in redis.data


@pytest.mark.unit
def test_check_once_skips_busy_and_recent_sidecars(monkeypatch):
    app, redis = _app()
    last_key = sidecar_idle._KEY_LAST_USED.format("svg-trace")
    busy_key = sidecar_idle._KEY_BUSY.format("svg-trace")
    redis.set(last_key, str(time.time() - 120))
    redis.set(busy_key, "1")
    monkeypatch.setattr(sidecar_idle, "_container_state", lambda name: "running")
    calls = []
    monkeypatch.setattr(
        sidecar_idle,
        "_docker_control",
        lambda action, container, timeout=30.0: calls.append((action, container)) or True,
    )

    sidecar_idle._check_once(app)
    assert calls == []

    redis.delete(busy_key)
    redis.set(last_key, str(time.time()))
    sidecar_idle._check_once(app)
    assert calls == []


@pytest.mark.unit
def test_check_once_initializes_a_missing_timestamp(monkeypatch):
    app, redis = _app()
    monkeypatch.setattr(sidecar_idle, "_container_state", lambda name: "running")
    calls = []
    monkeypatch.setattr(
        sidecar_idle,
        "_docker_control",
        lambda action, container, timeout=30.0: calls.append((action, container)) or True,
    )

    sidecar_idle._check_once(app)

    assert calls == []
    assert sidecar_idle._KEY_LAST_USED.format("svg-trace") in redis.data


@pytest.mark.unit
def test_check_once_respects_zero_timeout(monkeypatch):
    app, redis = _app(config={"SVG_TRACE_IDLE_TIMEOUT_S": 0, "SVG_TRACE_URL": "http://trace:8010"})
    redis.set(sidecar_idle._KEY_LAST_USED.format("svg-trace"), "0")
    monkeypatch.setattr(sidecar_idle, "_container_state", lambda name: "running")
    calls = []
    monkeypatch.setattr(
        sidecar_idle,
        "_docker_control",
        lambda action, container, timeout=30.0: calls.append((action, container)) or True,
    )

    sidecar_idle._check_once(app)
    assert calls == []


@pytest.mark.unit
def test_ensure_starts_a_stopped_container_and_waits_for_health(monkeypatch):
    app, redis = _app()
    redis.set(sidecar_idle._KEY_IDLE.format("svg-trace"), "1")
    health = iter([False, False, True])
    monkeypatch.setattr(sidecar_idle, "_http_ok", lambda url: next(health))
    monkeypatch.setattr(sidecar_idle, "_container_state", lambda name: "stopped")
    calls = []
    monkeypatch.setattr(
        sidecar_idle,
        "_docker_control",
        lambda action, container, timeout=30.0: calls.append((action, container)) or True,
    )
    monkeypatch.setattr(sidecar_idle.time, "sleep", lambda _s: None)

    assert sidecar_idle.ensure_sidecar_running("svg-trace", app=app) is True
    assert calls == [("start", "flai-svg-trace")]
    assert sidecar_idle._KEY_IDLE.format("svg-trace") not in redis.data


@pytest.mark.unit
def test_ensure_rejects_a_missing_container(monkeypatch):
    app, _redis = _app()
    monkeypatch.setattr(sidecar_idle, "_http_ok", lambda url: False)
    monkeypatch.setattr(sidecar_idle, "_container_state", lambda name: "missing")
    monkeypatch.setattr(sidecar_idle, "_docker_control", lambda *a, **k: pytest.fail("must not start"))

    assert sidecar_idle.ensure_sidecar_running("svg-trace", app=app) is False


@pytest.mark.unit
def test_is_sidecar_idled_requires_a_real_boolean(monkeypatch):
    app, redis = _app()
    redis.set(sidecar_idle._KEY_IDLE.format("svg-trace"), "1")
    assert sidecar_idle.is_sidecar_idled("svg-trace", app=app) is True
    redis.data[sidecar_idle._KEY_IDLE.format("svg-trace")] = object()
    # A Mock-like exists() value must not be read as truthy.
    redis.exists = Mock(return_value=Mock())  # type: ignore[method-assign]
    assert sidecar_idle.is_sidecar_idled("svg-trace", app=app) is False


@pytest.mark.unit
def test_activity_marks_busy_and_clears_it():
    from flask import Flask

    flask_app = Flask("sidecar-activity-test")
    redis = _FakeRedis()
    flask_app.request_queue = SimpleNamespace(redis=redis)  # type: ignore[attr-defined]

    with flask_app.app_context():
        with sidecar_idle.sidecar_activity("crawler"):
            assert sidecar_idle._KEY_BUSY.format("crawler") in redis.data
        assert sidecar_idle._KEY_BUSY.format("crawler") not in redis.data
        assert sidecar_idle._KEY_LAST_USED.format("crawler") in redis.data


@pytest.mark.unit
def test_svg_trace_available_accepts_an_idled_sidecar(monkeypatch):
    from modules import svg_trace

    monkeypatch.setattr(svg_trace, "_url", lambda: "http://trace:8010")
    monkeypatch.setattr(svg_trace.requests, "get", Mock(side_effect=OSError("connection refused")))
    monkeypatch.setattr(sidecar_idle, "is_sidecar_idled", lambda name, app=None: name == "svg-trace")
    svg_trace.reset_availability_cache()
    try:
        assert svg_trace.available(force=True) is True
    finally:
        svg_trace.reset_availability_cache()


@pytest.mark.unit
def test_audio_init_skips_wait_when_whisper_is_idle_stopped(monkeypatch):
    from modules.audio import AudioModule

    mock_app = Mock()
    mock_app.config = {"WHISPER_API_URL": "http://test-whisper:9000/asr", "WHISPER_API_TIMEOUT": 120}
    mock_app.logger = Mock()
    monkeypatch.setattr(sidecar_idle, "is_sidecar_idled", lambda name, app=None: name == "whisper")
    monkeypatch.setattr("modules.audio.requests.get", Mock(side_effect=AssertionError("should not probe")))

    module = AudioModule(mock_app)

    assert module.available is True


@pytest.mark.unit
def test_crawler_available_accepts_an_idled_sidecar(monkeypatch):
    from modules.crawler import CrawlerModule

    app = SimpleNamespace(config={"CRAWL_ENABLED": True, "CRAWLER_URL": "http://crawler:11235"})
    module = CrawlerModule(app)
    monkeypatch.setattr("modules.crawler.requests.get", Mock(side_effect=OSError("down")))
    monkeypatch.setattr(sidecar_idle, "is_sidecar_idled", lambda name, app=None: name == "crawler")

    assert module.available is True
