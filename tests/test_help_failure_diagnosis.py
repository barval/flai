"""Failure-diagnosis wiring in the shared queue error responder."""

from __future__ import annotations

import contextlib
import time

import pytest

from app.queue import RedisRequestQueue

pytestmark = pytest.mark.unit


class _Logger:
    def info(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass

    def debug(self, *args, **kwargs):
        pass


class _Base:
    def _(self, msgid, lang="ru", **kwargs):
        text = str(msgid)
        return text.format(**kwargs) if kwargs else text


class _App:
    def __init__(self):
        self.logger = _Logger()
        self.modules = {"base": _Base()}
        self.config = {
            "UPLOAD_FOLDER": "/tmp/flai-help-test-uploads",
            "QUEUE_MAX_WAIT_TIME": 300,
            "REDIS_RESULT_TTL": 3600,
        }

    @staticmethod
    def app_context():
        return contextlib.nullcontext()


def _make_queue(monkeypatch):
    saved = []

    def fake_save_message(session_id, role, content, **kwargs):
        saved.append({"session_id": session_id, "role": role, "content": content, **kwargs})
        return len(saved)

    monkeypatch.setattr("app.db.save_message", fake_save_message)
    monkeypatch.setattr("app.tasks.store.get_task", lambda task_id: None)
    monkeypatch.setattr("app.queue.get_current_time_in_timezone_for_db", lambda app: "2026-12-18")

    queue = RedisRequestQueue.__new__(RedisRequestQueue)
    queue.app = _App()
    queue.logger = _Logger()
    return queue, saved


def test_error_response_appends_the_diagnostic_block(monkeypatch):
    queue, saved = _make_queue(monkeypatch)
    seen = {}

    def fake_append(error, topic, *, login=None, lang="en", app=None):
        seen.update(error=error, topic=topic, login=login, lang=lang, app=app)
        return "⚠️ Error\n\n🩺 diagnosis"

    monkeypatch.setattr("app.help_checks.append_diagnosis", fake_append)

    result = queue._build_error_response(
        "s1", "Error", 1.0, "ru", diagnostic_topic="web_search", user_id="u"
    )

    assert "🩺 diagnosis" in result["error"]
    assert "🩺 diagnosis" in result["response"]
    assert result["error"].startswith("⚠️ ")
    assert "🩺 diagnosis" in saved[0]["content"]
    assert seen == {
        "error": "Error",
        "topic": "web_search",
        "login": "u",
        "lang": "ru",
        "app": queue.app,
    }


def test_error_response_is_unchanged_when_no_finding(monkeypatch):
    queue, saved = _make_queue(monkeypatch)
    monkeypatch.setattr(
        "app.help_checks.append_diagnosis",
        lambda error, topic, *, login=None, lang="en", app=None: error,
    )

    result = queue._build_error_response(
        "s1", "original error", 1.0, "en", diagnostic_topic="web_search", user_id="u"
    )

    assert result["error"] == "⚠️ original error"
    assert result["response"] == "⚠️ original error"
    assert "🩺" not in result["error"]
    assert saved[0]["content"] == "⚠️ original error"


def test_error_response_survives_a_broken_diagnosis(monkeypatch):
    queue, saved = _make_queue(monkeypatch)

    def broken(*args, **kwargs):
        raise RuntimeError("diagnosis exploded")

    monkeypatch.setattr("app.help_checks.append_diagnosis", broken)

    result = queue._build_error_response(
        "s1", "original error", 1.0, "en", diagnostic_topic="web_search", user_id="u"
    )

    assert result["error"] == "⚠️ original error"
    assert result["response"] == "⚠️ original error"
    assert saved[0]["content"] == "⚠️ original error"


def test_api_request_is_skipped(monkeypatch):
    queue, saved = _make_queue(monkeypatch)
    calls = []
    monkeypatch.setattr(
        "app.help_checks.append_diagnosis",
        lambda *args, **kwargs: calls.append((args, kwargs)) or args[0],
    )
    task = {"user_id": "u", "data": {"api_request": True}}

    result = queue._build_error_response(
        "s1", "API failure", 1.0, "en", diagnostic_topic="web_search", task=task
    )

    assert calls == []
    assert result["error"] == "⚠️ API failure"
    assert "🩺" not in result["error"]
    assert "🩺" not in saved[0]["content"]


def test_task_session_is_skipped(monkeypatch):
    queue, saved = _make_queue(monkeypatch)
    calls = []
    monkeypatch.setattr("app.tasks.store.get_task", lambda task_id: {"id": task_id})
    monkeypatch.setattr(
        "app.help_checks.append_diagnosis",
        lambda *args, **kwargs: calls.append((args, kwargs)) or args[0],
    )

    result = queue._build_error_response(
        "task-id", "step failed", 1.0, "en", diagnostic_topic="web_search", user_id="u"
    )

    assert calls == []
    assert saved == []
    assert result["message_id"] is None
    assert result["error"] == "⚠️ step failed"


def test_cancelled_error_is_skipped(monkeypatch):
    queue, saved = _make_queue(monkeypatch)
    calls = []
    monkeypatch.setattr(
        "app.help_checks.append_diagnosis",
        lambda *args, **kwargs: calls.append((args, kwargs)) or args[0],
    )

    result = queue._build_error_response(
        "s1", "Task cancelled", 1.0, "en", diagnostic_topic="video", user_id="u"
    )

    assert calls == []
    assert result["error"] == "⚠️ Task cancelled"
    assert "🩺" not in saved[0]["content"]


def test_no_search_user_error_carries_web_search_topic(monkeypatch):
    queue, saved = _make_queue(monkeypatch)
    seen = {}

    def fake_append(error, topic, *, login=None, lang="en", app=None):
        seen.update(error=error, topic=topic, login=login, lang=lang, app=app)
        return f"{error}\n\n🩺 web search is not configured"

    monkeypatch.setattr("app.help_checks.append_diagnosis", fake_append)
    task = {
        "id": "t1",
        "user_id": "u1",
        "session_id": "s1",
        "lang": "en",
        "data": {"text": "question"},
    }

    result = queue._process_search_task("question", "s1", "u1", "en", "neutral", task=task)

    assert "🩺 web search is not configured" in result["error"]
    assert result["response"] == result["error"]
    assert result["http_status"] == 503
    assert seen["topic"] == "web_search"
    assert seen["login"] == "u1"
    assert "🩺 web search is not configured" in saved[-1]["content"]


def test_v1_error_envelope_keys_unchanged(monkeypatch):
    queue, _saved = _make_queue(monkeypatch)
    calls = []
    monkeypatch.setattr(
        "app.help_checks.append_diagnosis",
        lambda *args, **kwargs: calls.append((args, kwargs)) or args[0],
    )
    task = {"user_id": "u", "data": {"api_request": True}}

    result = queue._build_error_response(
        "s1", "API failure", 1.0, "en", diagnostic_topic="models", task=task
    )

    assert set(result) == {
        "error",
        "response",
        "session_id",
        "assistant_timestamp",
        "is_error",
        "message_id",
        "model_used",
        "model_type",
    }
    assert result["error"] == "⚠️ API failure"
    assert result["response"] == "⚠️ API failure"
    assert calls == []


class _FakePipeline:
    def __init__(self, redis):
        self.redis = redis
        self.ops = []

    def hdel(self, key, field):
        self.ops.append(("hdel", key, field))
        return self

    def srem(self, *args):
        return self

    def hincrby(self, *args):
        return self

    def execute(self):
        for op in self.ops:
            if op[0] == "hdel":
                self.redis.hashes.get(op[1], {}).pop(op[2], None)
        return []


class _FakeRedis:
    def __init__(self):
        self.hashes = {}
        self.expires = {}

    def hset(self, key, field, value):
        self.hashes.setdefault(key, {})[field] = value
        return 1

    def expire(self, key, ttl):
        self.expires[key] = ttl
        return True

    def pipeline(self):
        return _FakePipeline(self)


def _exception_task(task_type, **extra_data):
    return {
        "id": "task-1",
        "type": task_type,
        "session_id": "session-1",
        "user_id": "u1",
        "lang": "en",
        "data": {"type": task_type, **extra_data},
        "timestamp": time.time(),
    }


def _prepare_exception_queue(monkeypatch, task):
    queue, saved = _make_queue(monkeypatch)
    queue.hmac_key = b"test-hmac-key"
    queue.results_key = "request_results"
    queue.user_requests_key = "user_requests"
    queue.queue_key = "request_queue"
    queue._BACKGROUND_TASK_TYPES = frozenset()
    queue.redis = _FakeRedis()
    queue._drop_cancelled_task = lambda item: False
    queue._publish_result_event = lambda *args, **kwargs: None
    queue._charge_gpu_budget = lambda *args, **kwargs: None
    queue._record_queue_stats = lambda *args, **kwargs: None
    queue._get_model_for_task = lambda item: None
    queue._cleanup_vram_after_task = lambda item: None
    monkeypatch.setattr("app.queue.finish_usage_account", lambda: None)

    def boom(_task):
        raise RuntimeError("unexpected failure")

    queue._process_request = boom
    return queue, task, saved


@pytest.mark.parametrize(
    ("task_type", "topic"),
    [
        ("music_gen", "music"),
        ("video", "video"),
        ("image_gen", "images"),
        ("voice_isolate", "voice"),
        ("stem_separate", "voice"),
    ],
)
def test_unexpected_task_exception_carries_mapped_topic(monkeypatch, task_type, topic):
    queue, task, _saved = _prepare_exception_queue(monkeypatch, _exception_task(task_type))
    seen = {}

    def fake_append(error, topic_id, *, login=None, lang="en", app=None):
        seen.update(error=error, topic=topic_id, login=login, lang=lang)
        return f"{error}\n\n🩺 {topic_id} is not healthy"

    monkeypatch.setattr("app.help_checks.append_diagnosis", fake_append)

    queue._process_single_task(task, "processing_requests")

    payload = queue._deserialize(queue.redis.hashes[queue.results_key][task["id"]])
    assert payload["error"].startswith("⚠️ ")
    assert "🩺" in payload["error"]
    assert topic in payload["error"]
    assert seen["topic"] == topic
    assert seen["login"] == "u1"


def test_unexpected_task_exception_stays_unchanged_when_topic_is_healthy(monkeypatch):
    queue, task, _saved = _prepare_exception_queue(monkeypatch, _exception_task("image_gen"))
    seen = []

    def healthy_append(error, topic_id, *, login=None, lang="en", app=None):
        seen.append(topic_id)
        return error

    monkeypatch.setattr("app.help_checks.append_diagnosis", healthy_append)

    queue._process_single_task(task, "processing_requests")

    payload = queue._deserialize(queue.redis.hashes[queue.results_key][task["id"]])
    assert payload["error"] == "⚠️ Internal server error"
    assert "🩺" not in payload["error"]
    assert seen == ["images"]


def test_unexpected_task_exception_for_api_request_is_skipped(monkeypatch):
    task = _exception_task("image_gen", api_request=True)
    queue, task, _saved = _prepare_exception_queue(monkeypatch, task)
    calls = []
    monkeypatch.setattr(
        "app.help_checks.append_diagnosis",
        lambda error, topic, **kwargs: calls.append(topic) or f"{error}\n\n🩺 block",
    )

    queue._process_single_task(task, "processing_requests")

    payload = queue._deserialize(queue.redis.hashes[queue.results_key][task["id"]])
    assert payload["error"] == "⚠️ Internal server error"
    assert calls == []


def test_validation_error_never_carries_diagnosis_even_when_topic_is_unhealthy(monkeypatch):
    from app import help_checks
    from app.help_checks import STATUS_WARN, Finding, clear_cache

    monkeypatch.setitem(
        help_checks.CHECKS,
        "voice",
        lambda ctx: [Finding(STATUS_WARN, "voice warning", "voice advice")],
    )
    clear_cache()
    calls = []
    monkeypatch.setattr(
        "app.help_checks.append_diagnosis",
        lambda error, topic, **kwargs: calls.append(topic) or f"{error}\n\n🩺 voice warning",
    )
    queue, _saved = _make_queue(monkeypatch)
    queue._publish_stream_event = lambda *args, **kwargs: None
    queue._is_task_cancelled = lambda *args, **kwargs: False
    task = {
        "id": "task-1",
        "session_id": "s1",
        "user_id": "u1",
        "lang": "en",
        "data": {"type": "voice_isolate"},
    }

    result = queue._process_voice_isolate_task(task)

    assert result["error"] == (
        "⚠️ There is no audio attached to this message. Attach the recording and ask again."
    )
    assert "🩺" not in result["error"]
    assert calls == []
    clear_cache()


def test_error_mentioning_cancel_is_not_treated_as_cancellation(monkeypatch):
    queue, _saved = _make_queue(monkeypatch)
    calls = []
    monkeypatch.setattr(
        "app.help_checks.append_diagnosis",
        lambda error, topic, **kwargs: calls.append(topic) or f"{error}\n\n🩺 block",
    )

    result = queue._build_error_response(
        "s1",
        "Could not cancel the render because the sidecar was busy",
        1.0,
        "en",
        diagnostic_topic="video",
        user_id="u",
    )

    assert "🩺 block" in result["error"]
    assert calls == ["video"]
