"""Tests for the smart-help check framework and its topic checks."""

from __future__ import annotations

import pytest

from app import help_checks, tavily_keys
from app.help_checks import (
    CACHE_TTL_S,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_UNKNOWN,
    STATUS_WARN,
    CheckContext,
    Finding,
    clear_cache,
)
from app.help_topics import TOPIC_GROUP_TITLES, load_reference, topic_ids

pytestmark = pytest.mark.unit


class _StubApp:
    def __init__(self, config: dict | None = None):
        self.config = dict(config or {})


@pytest.fixture(autouse=True)
def _clean_cache():
    clear_cache()
    yield
    clear_cache()


def test_run_check_aggregates_status_and_caches_findings(monkeypatch):
    calls = []

    def fake_check(ctx):
        calls.append(ctx.login)
        return [Finding(STATUS_WARN, "w", "a")]

    monkeypatch.setitem(help_checks.CHECKS, "web_search", fake_check)
    first = help_checks.run_check("web_search", login="alice", lang="en", app=_StubApp())
    second = help_checks.run_check("web_search", login="alice", lang="en", app=_StubApp())

    assert len(calls) == 1
    assert first.status == STATUS_WARN
    assert second.status == STATUS_WARN
    assert first.findings == (Finding(STATUS_WARN, "w", "a"),)
    assert first.topic == "web_search"
    assert first.title


def test_run_check_never_raises_on_a_broken_check(monkeypatch):
    def broken_check(_ctx):
        raise RuntimeError("boom")

    monkeypatch.setitem(help_checks.CHECKS, "web_search", broken_check)
    result = help_checks.run_check("web_search", login=None, lang="en", app=_StubApp())

    assert result.topic == "web_search"
    assert result.status == STATUS_UNKNOWN
    assert result.findings == ()


def test_diagnose_failure_returns_empty_when_everything_is_ok(monkeypatch):
    monkeypatch.setitem(help_checks.CHECKS, "web_search", lambda ctx: [Finding(STATUS_OK, "ok")])

    assert help_checks.diagnose_failure("web_search", app=_StubApp()) == ""


def test_diagnose_failure_renders_fail_findings_with_advice(monkeypatch):
    monkeypatch.setitem(
        help_checks.CHECKS,
        "web_search",
        lambda ctx: [Finding(STATUS_FAIL, "search is down", "add a key")],
    )

    block = help_checks.diagnose_failure("web_search", login="alice", lang="en", app=_StubApp())

    assert block.startswith("🩺 ")
    assert "search is down" in block
    assert "add a key" in block


def test_append_diagnosis_leaves_error_unchanged_without_findings(monkeypatch):
    monkeypatch.setitem(help_checks.CHECKS, "web_search", lambda ctx: [Finding(STATUS_OK, "ok")])
    error = "⚠️ original error"

    assert help_checks.append_diagnosis(error, "web_search", app=_StubApp()) == error
    assert help_checks.append_diagnosis(error, "", app=_StubApp()) == error
    assert help_checks.append_diagnosis(error, None, app=_StubApp()) == error


def test_self_check_puts_problems_first_and_lists_working_topics(monkeypatch):
    monkeypatch.setattr(
        help_checks,
        "CHECKS",
        {
            "web_search": lambda ctx: [Finding(STATUS_FAIL, "search is broken", "add a key")],
            "documents_upload": lambda ctx: [Finding(STATUS_OK, "fine")],
        },
    )
    text = help_checks.help_tool_text("all", lang="en", app=_StubApp())

    assert "search is broken" in text
    assert "add a key" in text
    assert "Works:" in text
    assert text.index("search is broken") < text.index("Works:")
    assert text.index("add a key") < text.index("Works:")
    assert "Uploading documents" in text
    section = load_reference("web_search", "en")
    assert section not in text
    assert "## web_search" not in text


def test_self_check_survives_all_ok_and_check_exceptions(monkeypatch):
    monkeypatch.setattr(
        help_checks,
        "CHECKS",
        {"web_search": lambda ctx: [Finding(STATUS_OK, "all good")]},
    )
    healthy = help_checks.help_tool_text("all", lang="en", app=_StubApp())
    assert healthy.strip()
    assert "Works:" in healthy
    assert "Web search" in healthy

    clear_cache()

    def exploding_check(_ctx):
        raise RuntimeError("boom")

    monkeypatch.setattr(
        help_checks,
        "CHECKS",
        {
            "web_search": exploding_check,
            "documents_upload": lambda ctx: [Finding(STATUS_OK, "fine")],
        },
    )
    report = help_checks.help_tool_text("all", lang="en", app=_StubApp())
    assert "Uploading documents" in report
    assert isinstance(help_checks.run_self_check(lang="en", app=_StubApp()), list)


def test_help_tool_text_lists_topics_and_rejects_unknown_topic():
    listing = help_checks.help_tool_text("", lang="en", app=_StubApp())
    for topic_id in topic_ids():
        assert topic_id in listing
    assert "performance" in listing
    for group_title in TOPIC_GROUP_TITLES.values():
        assert group_title in listing

    unknown = help_checks.help_tool_text("nope", lang="en", app=_StubApp())
    assert "⚠️" in unknown
    assert "web_search" in unknown


def test_help_tool_text_known_topic_contains_reference_and_findings(monkeypatch):
    monkeypatch.setitem(
        help_checks.CHECKS,
        "web_search",
        lambda ctx: [Finding(STATUS_WARN, "a finding text", "an advice text")],
    )
    output = help_checks.help_tool_text("web_search", lang="en", app=_StubApp())

    assert "a finding text" in output
    assert "an advice text" in output
    section = load_reference("web_search", "en")
    phrase = section.splitlines()[0][:40]
    assert phrase in output
    assert len(output) <= 4000


def test_every_topic_check_returns_findings_on_a_bare_stub(monkeypatch):
    monkeypatch.setattr(help_checks, "_probe_http", lambda *args, **kwargs: False)
    monkeypatch.setattr(help_checks, "_probe_internet", lambda ctx: False)
    stub = _StubApp()
    ctx = CheckContext(app=stub, login=None, lang="en")

    assert len(help_checks.CHECKS) >= 11
    for topic_id, check in help_checks.CHECKS.items():
        findings = check(ctx)
        assert isinstance(findings, list), topic_id
        assert findings, topic_id
        assert all(isinstance(finding, Finding) for finding in findings), topic_id


def test_outputs_never_contain_secrets_hosts_or_ports(monkeypatch):
    fake_key = "tvly-very-secret-value-1234"
    monkeypatch.setattr(tavily_keys, "get_tavily_key", lambda login: fake_key)
    monkeypatch.setattr(help_checks, "_probe_http", lambda *args, **kwargs: False)
    monkeypatch.setattr(help_checks, "_probe_internet", lambda ctx: False)
    stub = _StubApp(
        {
            "TAVILY_ENABLED": True,
            "SEARXNG_URL": "http://flai-searxng:8080",
            "CRAWLER_URL": "http://flai-crawler:11235",
            "QDRANT_URL": "http://qdrant:6333",
        }
    )

    output = help_checks.help_tool_text("web_search", login="alice", lang="en", app=stub)
    for needle in (fake_key, "flai-", ":8080", "http://"):
        assert needle not in output
    for lang in ("en", "ru"):
        section = load_reference("web_search", lang)
        assert "http://localhost" not in section
        assert ":8080" not in section


def test_deadline_skipped_findings_do_not_poison_cache(monkeypatch):
    calls = []

    def fake_check(ctx):
        calls.append(ctx.deadline)
        if ctx.deadline is not None:
            return [help_checks._skipped_finding()]
        return [Finding(STATUS_OK, "complete result")]

    monkeypatch.setitem(help_checks.CHECKS, "web_search", fake_check)

    assert help_checks.diagnose_failure("web_search", app=_StubApp()) == ""
    assert len(calls) == 1
    assert calls[0] is not None

    result = help_checks.run_check("web_search", app=_StubApp())
    assert len(calls) == 2
    assert calls[1] is None
    assert result.status == STATUS_OK
    assert result.findings == (Finding(STATUS_OK, "complete result"),)


def test_http_probe_uses_remaining_budget(monkeypatch):
    seen = {}

    class _Response:
        status_code = 200

    def fake_get(url, headers=None, timeout=None):
        seen["timeout"] = timeout
        return _Response()

    monkeypatch.setattr(help_checks.requests, "get", fake_get)
    monkeypatch.setattr(help_checks.time, "monotonic", lambda: 100.0)
    ctx = CheckContext(app=_StubApp(), login=None, lang="en", deadline=100.2)

    assert help_checks._probe_timeout(ctx) == pytest.approx(0.2)
    assert help_checks._probe_http("http://example.invalid/health", timeout=help_checks._probe_timeout(ctx))
    assert seen["timeout"] == pytest.approx(0.2)

    expired = CheckContext(app=_StubApp(), login=None, lang="en", deadline=99.0)
    assert help_checks._probe_timeout(expired) == 0.0
    seen.clear()
    assert help_checks._probe_http("http://example.invalid/health", timeout=help_checks._probe_timeout(expired)) is False
    assert seen == {}


def test_tavily_status_cache_reports_exhausted_and_invalid(monkeypatch):
    fake_key = "tvly-test-key-0000-0000"
    monkeypatch.setattr(tavily_keys, "get_tavily_key", lambda login: fake_key)
    monkeypatch.setattr(help_checks, "_probe_http", lambda *args, **kwargs: True)
    monkeypatch.setattr(help_checks, "_probe_internet", lambda ctx: True)
    stub = _StubApp({"TAVILY_ENABLED": True, "SEARXNG_URL": "http://flai-searxng:8080"})
    stub.modules = {"search": object()}

    for status, expected_status, marker in (
        (tavily_keys.STATUS_EXHAUSTED, STATUS_WARN, "no credits left"),
        (tavily_keys.STATUS_INVALID, STATUS_FAIL, "was rejected"),
    ):
        clear_cache()
        monkeypatch.setattr(
            help_checks,
            "_tavily_cached_status",
            lambda ctx, login, key, status=status: status,
        )
        result = help_checks.run_check("web_search", login="alice", lang="en", app=stub)
        assert result.status == expected_status
        combined = " ".join(f"{finding.text} {finding.advice}" for finding in result.findings)
        assert marker in combined
        assert fake_key not in combined


def test_cache_can_be_cleared_and_expires(monkeypatch):
    calls = []

    def fake_check(ctx):
        calls.append(1)
        return [Finding(STATUS_OK, "ok")]

    monkeypatch.setitem(help_checks.CHECKS, "web_search", fake_check)
    clock = [1000.0]
    monkeypatch.setattr(help_checks.time, "monotonic", lambda: clock[0])

    help_checks.run_check("web_search", app=_StubApp())
    help_checks.run_check("web_search", app=_StubApp())
    assert len(calls) == 1

    clock[0] += CACHE_TTL_S + 1.0
    help_checks.run_check("web_search", app=_StubApp())
    assert len(calls) == 2

    clear_cache()
    help_checks.run_check("web_search", app=_StubApp())
    assert len(calls) == 3


class _LocaleStubApp(_StubApp):
    """Stub with a real Flask app context only for Flask-Babel translations."""

    def __init__(self, flask_app, config: dict | None = None):
        super().__init__(config)
        self._flask_app = flask_app

    def app_context(self):
        return self._flask_app.app_context()


def _locale_stub_app(config: dict | None = None) -> _LocaleStubApp:
    from pathlib import Path

    from flask import Flask
    from flask_babel import Babel

    root = Path(help_checks.__file__).resolve().parents[1]
    flask_app = Flask(__name__)
    flask_app.config["BABEL_DEFAULT_LOCALE"] = "en"
    flask_app.config["BABEL_TRANSLATION_DIRECTORIES"] = str(root / "translations")
    Babel(flask_app)
    return _LocaleStubApp(flask_app, config)


MEDIA_AND_ADMIN_TOPICS = (
    "video",
    "images",
    "music",
    "voice",
    "camera",
    "models",
    "model_hub",
    "settings_monitoring",
    "installation",
    "performance",
)


def test_the_registry_and_check_table_cover_exactly_the_same_ids():
    assert set(help_checks.CHECKS) == set(topic_ids())
    assert len(help_checks.CHECKS) == 31


@pytest.mark.parametrize("topic_id", topic_ids())
def test_each_topic_check_reports_findings_without_raising(topic_id, monkeypatch):
    monkeypatch.setattr(help_checks, "_probe_http", lambda *args, **kwargs: False)
    monkeypatch.setattr(help_checks, "_probe_internet", lambda ctx: False)
    clear_cache()

    result = help_checks.run_check(topic_id, lang="en", app=_StubApp())

    assert result.topic == topic_id
    assert result.findings
    valid = {STATUS_OK, STATUS_WARN, STATUS_FAIL, STATUS_UNKNOWN}
    for finding in result.findings:
        assert isinstance(finding, Finding), topic_id
        assert finding.status in valid, topic_id
        assert finding.text


@pytest.mark.parametrize("topic_id", MEDIA_AND_ADMIN_TOPICS)
@pytest.mark.parametrize("lang", ["en", "ru"])
def test_media_and_administration_topics_explain_missing_services(topic_id, lang, monkeypatch):
    monkeypatch.setattr(help_checks, "_probe_http", lambda *args, **kwargs: False)
    monkeypatch.setattr(help_checks, "_probe_internet", lambda ctx: False)
    monkeypatch.setattr(help_checks, "_can_query_db", lambda ctx: False)
    clear_cache()
    stub = _locale_stub_app()

    result = help_checks.run_check(topic_id, lang=lang, app=stub)

    assert result.findings
    combined = " ".join(f"{finding.text} {finding.advice}" for finding in result.findings).strip()
    assert combined
    assert any(
        finding.status in (STATUS_FAIL, STATUS_WARN, STATUS_UNKNOWN) or finding.advice
        for finding in result.findings
    )
    if lang == "ru":
        assert any("\u0430" <= char.lower() <= "\u044f" or char.lower() == "\u0451" for char in combined)
    else:
        assert any(char.isascii() and char.isalpha() for char in combined)


def test_self_check_covers_all_topics_and_respects_the_budget(monkeypatch):
    clear_cache()
    visited = []
    checks = {}
    for topic_id in topic_ids():

        def check(ctx, topic_id=topic_id):
            visited.append(topic_id)
            return [Finding(STATUS_OK, f"ok {topic_id}")]

        checks[topic_id] = check
    monkeypatch.setattr(help_checks, "CHECKS", checks)

    findings = help_checks.run_self_check(lang="en", app=_StubApp())

    assert set(visited) == set(topic_ids())
    assert len(visited) == 31
    assert all(isinstance(finding, Finding) for finding in findings)
    assert any(finding.status == STATUS_OK for finding in findings)

    clear_cache()
    clock = [100.0]
    monkeypatch.setattr(help_checks.time, "monotonic", lambda: clock[0])
    calls = []
    first_id = topic_ids()[0]
    budget_checks = {}
    for topic_id in topic_ids():
        if topic_id == first_id:

            def first_check(ctx):
                calls.append(first_id)
                clock[0] += help_checks.SELF_CHECK_BUDGET_S + 1.0
                return [Finding(STATUS_OK, "first ok")]

            budget_checks[topic_id] = first_check
        else:

            def later_check(ctx, topic_id=topic_id):
                calls.append(topic_id)
                return [Finding(STATUS_OK, f"ok {topic_id}")]

            budget_checks[topic_id] = later_check
    monkeypatch.setattr(help_checks, "CHECKS", budget_checks)

    partial = help_checks.run_self_check(lang="en", app=_StubApp())

    assert calls == [first_id]
    assert any("partial" in finding.text.lower() for finding in partial)


def test_optional_knowledge_graph_is_not_a_problem(monkeypatch):
    monkeypatch.setattr(help_checks, "_probe_http", lambda *a, **k: False)
    clear_cache()
    result = help_checks.run_check("knowledge_graph", lang="en", app=_StubApp())
    assert all(f.status == STATUS_OK for f in result.findings if "graph" in f.text.lower())


def test_loaded_model_uses_vram_without_a_warning(monkeypatch):
    monkeypatch.setattr(
        help_checks,
        "_platform_snapshot",
        lambda ctx: {
            "known": True,
            "platform": "nvidia",
            "accelerator": "cuda",
            "total_vram_mb": 16311,
            "available_vram_mb": 850,
        },
    )
    monkeypatch.setattr(
        help_checks,
        "_llama_swap_running",
        lambda ctx: [{"model": "universal", "state": "ready"}],
    )
    monkeypatch.setattr(help_checks, "_ram_snapshot", lambda: (31693, 20000))
    monkeypatch.setattr(help_checks, "_model_config", lambda ctx, module: None)
    monkeypatch.setattr(help_checks, "_probe_http", lambda *a, **k: False)
    monkeypatch.setattr(help_checks, "_probe_internet", lambda ctx: False)
    clear_cache()
    result = help_checks.run_check("performance", lang="en", app=_StubApp({"FLAI_PLATFORM": "nvidia"}))
    assert not any(
        f.status == STATUS_WARN and "Graphics memory is almost full" in f.text for f in result.findings
    )
    assert any(f.status == STATUS_OK and "Graphics memory:" in f.text for f in result.findings)


def test_performance_check_reads_model_settings_and_offload_state(monkeypatch):
    configs = {
        "universal": {
            "model_name": "Small-Chat-Model",
            "context_length": 2048,
            "n_gpu_layers": 12,
            "n_cpu_moe": 8,
        }
    }
    monkeypatch.setattr(help_checks, "_model_config", lambda ctx, module: configs.get(module))
    monkeypatch.setattr(help_checks, "_probe_http", lambda *args, **kwargs: False)
    monkeypatch.setattr(help_checks, "_probe_internet", lambda ctx: False)
    stub = _StubApp({"FLAI_PLATFORM": "nvidia"})

    result = help_checks.run_check("performance", lang="en", app=stub)
    combined = " ".join(f"{finding.text} {finding.advice}" for finding in result.findings).lower()

    assert "context window" in combined
    assert "2048" in combined
    assert "offload" in combined
    assert "placement" in combined

    block = help_checks.diagnose_failure("performance", app=stub)
    assert block.startswith("🩺 ")
    assert "Start a new chat" in block
    for forbidden in ("http://", "https://", "Admin →", "flai-", ":8080", "/models"):
        assert forbidden not in block


def test_internet_probe_only_runs_for_internet_topics(monkeypatch):
    calls = []

    def fake_probe_internet(ctx):
        calls.append("probe")
        return True

    monkeypatch.setattr(help_checks, "_probe_internet", fake_probe_internet)
    monkeypatch.setattr(help_checks, "_probe_http", lambda *args, **kwargs: False)
    stub = _StubApp()

    for topic_id in ("web_search", "page_reading", "model_hub"):
        clear_cache()
        calls.clear()
        help_checks.run_check(topic_id, lang="en", app=stub)
        assert calls == ["probe"], topic_id

    for topic_id in ("video", "scheduler", "images", "performance"):
        clear_cache()
        calls.clear()
        help_checks.run_check(topic_id, lang="en", app=stub)
        assert calls == [], topic_id


def test_internet_probe_uses_only_fixed_example_com_endpoint(monkeypatch):
    seen = {}

    class _Response:
        status_code = 200

    def fake_getaddrinfo(host, port, *args, **kwargs):
        seen["dns"] = host
        return [(2, 1, 6, "", (host, port))]

    def fake_head(url, **kwargs):
        seen["url"] = url
        return _Response()

    monkeypatch.setattr(help_checks.socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(help_checks.requests, "head", fake_head)
    ctx = CheckContext(app=_StubApp(), login=None, lang="en")

    assert help_checks._probe_internet(ctx) is True
    assert seen["dns"] == "example.com"
    assert seen["url"].split("/")[2] == "example.com"


class _RealishStub(_StubApp):
    """Stub that looks like a running app without touching DB or subprocesses."""

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        self.modules: dict = {}

    @staticmethod
    def app_context():
        import contextlib

        return contextlib.nullcontext()


def test_idle_stopped_sidecars_read_as_available(monkeypatch):
    """A sidecar stopped by the idle watcher wakes on demand, not unavailable."""
    monkeypatch.setattr(
        help_checks,
        "_sidecar_is_idled",
        lambda ctx, name: name in {"crawler", "svg-trace", "whisper"},
    )
    monkeypatch.setattr(help_checks, "_probe_http", lambda *a, **k: False)
    monkeypatch.setattr(help_checks, "_probe_internet", lambda ctx: True)
    stub = _StubApp(
        {
            "CRAWL_ENABLED": True,
            "CRAWLER_URL": "http://flai-crawler:11235",
            "SVG_TRACE_ENABLED": True,
            "SVG_TRACE_URL": "http://flai-svg-trace:8010",
            "WHISPER_API_URL": "http://flai-whisper:9000/asr",
        }
    )
    for topic in ("page_reading", "svg_trace", "voice"):
        clear_cache()
        result = help_checks.run_check(topic, lang="en", app=stub)
        assert any(f.status == STATUS_OK and "reachable" in f.text for f in result.findings), topic
        assert not any(f.status == STATUS_FAIL for f in result.findings), topic


def test_camera_check_trusts_the_loaded_module(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(help_checks, "_probe_http", lambda *a, **k: False)
    stub = _StubApp({"CAMERA_ENABLED": True, "CAMERA_API_URL": "http://flai-room-snapshot-api:5000"})
    stub.modules = {"cam": SimpleNamespace(available=True)}
    clear_cache()
    result = help_checks.run_check("camera", lang="en", app=stub)
    assert any(f.status == STATUS_OK and "Camera service is reachable." in f.text for f in result.findings)
    assert not any(f.status == STATUS_FAIL for f in result.findings)


def test_runtime_snapshot_excludes_the_self_check_task(monkeypatch):
    class _Redis:
        def zcard(self, key):
            return 0

        def hlen(self, key):
            return 1 if key == "slow_processing_requests" else 0

        def hexists(self, key, field):
            return key == "slow_processing_requests" and field == "self-task"

    class _Queue:
        queue_key = "request_queue"
        slow_queue_key = "slow_request_queue"
        crawl_queue_key = "request_queue:crawl"
        processing_key = "processing_requests"
        slow_processing_key = "slow_processing_requests"
        crawl_processing_key = "request_queue:crawl:processing"

        def __init__(self):
            self.redis = _Redis()

        def is_gpu_task_active(self):
            return True

    stub = _StubApp()
    stub.request_queue = _Queue()
    clear_cache()
    ctx = CheckContext(app=stub, login="alice", lang="en", exclude_task_id="self-task")
    snapshot = help_checks._runtime_snapshot(ctx)
    assert snapshot["queue_total"] == 0
    assert snapshot["gpu_lock"] is False


def test_expected_expert_offload_is_not_a_problem(monkeypatch):
    configs = {"universal": {"model_name": "Qwen4-35B", "context_length": 131072, "n_gpu_layers": -1, "n_cpu_moe": 12}}
    monkeypatch.setattr(help_checks, "_model_config", lambda ctx, module: configs.get(module))
    monkeypatch.setattr(help_checks, "_probe_http", lambda *a, **k: False)
    monkeypatch.setattr(help_checks, "_probe_internet", lambda ctx: False)
    clear_cache()
    result = help_checks.run_check("performance", lang="en", app=_StubApp({"FLAI_PLATFORM": "nvidia"}))
    matches = [f for f in result.findings if "expert layers" in f.text]
    assert matches and all(f.status == STATUS_OK and not f.advice for f in matches)
    assert not any(f.status == STATUS_WARN and "part of the model is kept" in f.text for f in result.findings)


def test_runtime_snapshot_reads_queue_keys_without_writing_redis():
    write_methods = {"hset", "zadd", "delete", "set", "hincrby", "expire", "lpush", "rpush", "lpop"}

    class _ReadOnlyRedis:
        def __init__(self):
            self.calls = []

        def zcard(self, key):
            self.calls.append(("zcard", key))
            return 2

        def hlen(self, key):
            self.calls.append(("hlen", key))
            return 1

        def __getattr__(self, name):
            if name in write_methods:
                raise AssertionError(f"queue check attempted Redis write: {name}")
            raise AttributeError(name)

    class _FakeQueue:
        queue_key = "request_queue"
        slow_queue_key = "slow_request_queue"
        crawl_queue_key = "request_queue:crawl"
        processing_key = "processing_requests"
        slow_processing_key = "slow_processing_requests"
        crawl_processing_key = "request_queue:crawl:processing"

        def __init__(self):
            self.redis = _ReadOnlyRedis()

        def get_user_queue_counts(self, user_id):
            raise AssertionError("get_user_queue_counts writes Redis and must not be used")

    queue = _FakeQueue()
    stub = _StubApp()
    stub.request_queue = queue
    ctx = CheckContext(app=stub, login="alice", lang="en")

    snapshot = help_checks._runtime_snapshot(ctx)
    assert snapshot["queue_total"] == 9
    assert all(name in ("zcard", "hlen") for name, _key in queue.redis.calls)

    anonymous = CheckContext(app=stub, login=None, lang="en")
    assert help_checks._runtime_snapshot(anonymous)["queue_total"] == 9


def test_platform_snapshot_prefers_collected_hardware_and_respects_budget(monkeypatch):
    from app import platform_detect

    hardware = {
        "known": True,
        "platform": "nvidia",
        "accelerator": "cuda",
        "total_vram_mb": 16384,
        "available_vram_mb": 12000,
    }
    monkeypatch.setattr(help_checks, "_resource_hardware_snapshot", lambda ctx: dict(hardware))

    def forbidden_probe():
        raise AssertionError("platform probe must not run when ResourceManager hardware exists")

    monkeypatch.setattr(platform_detect, "get_platform_info", forbidden_probe)
    ctx = CheckContext(app=_RealishStub(), login=None, lang="en")
    assert help_checks._platform_snapshot(ctx) == hardware

    import threading
    import time

    monkeypatch.setattr(help_checks, "_resource_hardware_snapshot", lambda ctx: None)
    started = threading.Event()
    release = threading.Event()

    def blocking_probe():
        started.set()
        release.wait(1.0)
        return None

    monkeypatch.setattr(platform_detect, "get_platform_info", blocking_probe)
    budget_ctx = CheckContext(
        app=_RealishStub(),
        login=None,
        lang="en",
        deadline=time.monotonic() + 0.08,
    )
    begin = time.monotonic()
    snapshot = help_checks._platform_snapshot(budget_ctx)
    elapsed = time.monotonic() - begin
    release.set()

    assert started.is_set()
    assert elapsed < 0.5
    assert snapshot["known"] is False


def test_performance_pair_mode_names_the_selected_role_and_model(monkeypatch):
    configs = {
        "multimodal": {
            "model_name": "chat-model.gguf",
            "context_length": 8192,
            "n_gpu_layers": -1,
            "n_cpu_moe": 0,
        },
        "reasoning": {
            "model_name": "reason-model.gguf",
            "context_length": 4096,
            "n_gpu_layers": 10,
            "n_cpu_moe": 2,
        },
    }
    monkeypatch.setattr(help_checks, "_model_config", lambda ctx, module: configs.get(module))
    monkeypatch.setattr(help_checks, "_probe_http", lambda *args, **kwargs: False)
    monkeypatch.setattr(help_checks, "_probe_internet", lambda ctx: False)
    clear_cache()
    stub = _StubApp({"FLAI_PLATFORM": "nvidia"})

    result = help_checks.run_check("performance", lang="en", app=stub)
    combined = " ".join(f"{finding.text} {finding.advice}" for finding in result.findings)

    assert "Chat/vision model: chat-model.gguf." in combined
    assert "Reasoning model: reason-model.gguf." in combined
    assert "Selected model for the reasoning role: reason-model.gguf." in combined
    assert "The context window of the reasoning model is small (4096 tokens)" in combined
    assert "Model offload (reasoning): 10 layers are on the graphics card" in combined
    assert "Model placement (reasoning)" in combined


def test_performance_reports_current_session_context_tokens(monkeypatch):
    configs = {
        "universal": {
            "model_name": "Model-One.gguf",
            "context_length": 4096,
            "n_gpu_layers": -1,
            "n_cpu_moe": 0,
        }
    }
    monkeypatch.setattr(help_checks, "_model_config", lambda ctx, module: configs.get(module))
    monkeypatch.setattr(
        help_checks,
        "_last_answer_snapshot",
        lambda ctx: {
            "response_time": 2.0,
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "context_tokens": 3500,
            "messages": 6,
        },
    )
    monkeypatch.setattr(help_checks, "_probe_http", lambda *args, **kwargs: False)
    monkeypatch.setattr(help_checks, "_probe_internet", lambda ctx: False)
    clear_cache()
    stub = _StubApp({"FLAI_PLATFORM": "nvidia"})

    result = help_checks.run_check("performance", lang="en", app=stub)
    matching = [
        finding
        for finding in result.findings
        if "current session context" in finding.text.lower()
    ]

    assert matching
    assert any("3500" in finding.text and "4096" in finding.text for finding in matching)
    assert any(
        finding.status == STATUS_WARN and "free context" in finding.advice.lower()
        for finding in matching
    )


def test_users_limits_uses_personal_upload_quota(monkeypatch):
    from app import db as app_db

    megabyte = 1024 * 1024
    monkeypatch.setattr(app_db, "get_user_storage_limit", lambda login: 200 * megabyte)
    monkeypatch.setattr(app_db, "get_user_storage_usage", lambda login: 50 * megabyte)
    monkeypatch.setattr(help_checks, "_can_query_db", lambda ctx: False)
    clear_cache()
    stub = _StubApp({"MAX_UPLOAD_STORAGE_MB": 500})

    result = help_checks.run_check("users_limits", login="alice", lang="en", app=stub)
    combined = " ".join(finding.text for finding in result.findings)

    assert "Upload storage: 50 of 200 MB used." in combined
    assert "500 MB" not in combined

    def broken_usage(login):
        raise RuntimeError("database down")

    monkeypatch.setattr(app_db, "get_user_storage_usage", broken_usage)
    clear_cache()
    failed = help_checks.run_check("users_limits", login="alice", lang="en", app=stub)
    assert any(
        finding.status == STATUS_UNKNOWN
        and "upload storage usage could not be checked" in finding.text.lower()
        for finding in failed.findings
    )


def test_http_probe_is_bounded_when_requests_get_blocks(monkeypatch):
    import threading
    import time

    started = threading.Event()
    release = threading.Event()

    def blocking_get(*args, **kwargs):
        started.set()
        release.wait(5.0)
        raise RuntimeError("timed out")

    monkeypatch.setattr(help_checks.requests, "get", blocking_get)
    begin = time.monotonic()
    result = help_checks._probe_http("http://example.invalid/health", timeout=0.25)
    elapsed = time.monotonic() - begin
    release.set()

    assert result is False
    assert started.is_set()
    assert elapsed < 0.8


def test_diagnose_failure_returns_within_budget_when_a_probe_blocks(monkeypatch):
    import threading
    import time

    release = threading.Event()
    started = threading.Event()

    def blocking_probe(*args, **kwargs):
        started.set()
        release.wait(5.0)
        return False

    monkeypatch.setattr(help_checks, "DEADLINE_S", 0.3)
    monkeypatch.setattr(help_checks, "_probe_http", blocking_probe)
    monkeypatch.setitem(
        help_checks.CHECKS,
        "web_search",
        lambda ctx: [Finding(STATUS_WARN, "blocked")] if help_checks._probe_http("http://x") else [],
    )
    clear_cache()
    begin = time.monotonic()
    block = help_checks.diagnose_failure("web_search", lang="en", app=_StubApp())
    elapsed = time.monotonic() - begin
    release.set()

    assert started.is_set()
    assert block == ""
    assert elapsed < 0.9


def test_self_check_returns_within_budget_when_a_check_blocks(monkeypatch):
    import threading
    import time

    release = threading.Event()
    started = threading.Event()

    def blocking_check(ctx):
        started.set()
        release.wait(5.0)
        return [Finding(STATUS_OK, "late")]

    monkeypatch.setattr(help_checks, "SELF_CHECK_BUDGET_S", 0.4)
    monkeypatch.setattr(
        help_checks,
        "CHECKS",
        {"web_search": blocking_check, "documents_upload": lambda ctx: [Finding(STATUS_OK, "ok")]},
    )
    clear_cache()
    begin = time.monotonic()
    findings = help_checks.run_self_check(lang="en", app=_StubApp())
    elapsed = time.monotonic() - begin
    release.set()

    assert started.is_set()
    assert elapsed < 1.0
    assert any("partial" in finding.text.lower() for finding in findings)


def test_video_check_reports_cpu_path_on_vulkan_hosts(monkeypatch):
    monkeypatch.setattr(help_checks, "_probe_http", lambda *args, **kwargs: False)
    monkeypatch.setattr(help_checks, "_probe_internet", lambda ctx: False)
    clear_cache()
    stub = _StubApp({"FLAI_PLATFORM": "amd", "VIDEO_BACKEND": "ltx"})

    result = help_checks.run_check("video", lang="en", app=stub)
    combined = " ".join(finding.text for finding in result.findings)

    assert "Video generation on the CPU uses a smaller format and takes longer." in combined
    assert "Graphics memory for video generation" not in combined


def test_api_check_treats_no_keys_as_informational(monkeypatch):
    import app.api_tokens as api_tokens

    monkeypatch.setattr(api_tokens, "list_api_tokens", lambda login: [])
    monkeypatch.setattr(help_checks, "_can_query_db", lambda ctx: True)
    clear_cache()
    stub = _StubApp({"API_ENABLED": True})

    result = help_checks.run_check("api", login="alice", lang="en", app=stub)

    no_keys = [finding for finding in result.findings if "no active api keys" in finding.text.lower()]
    assert no_keys
    assert all(finding.status == STATUS_OK for finding in no_keys)
    assert result.status == STATUS_OK


def test_models_check_reads_llama_swap_url_from_settings(monkeypatch):
    seen = []
    monkeypatch.setattr(
        help_checks,
        "_service_probe",
        lambda ctx, service, url, **kwargs: seen.append(url) or Finding(STATUS_OK, "ok"),
    )
    monkeypatch.setattr(help_checks, "_model_config", lambda ctx, module: None)
    clear_cache()
    custom = _StubApp({"LLAMA_SWAP_URL": "http://swap.local:9999"})
    help_checks.run_check("models", lang="en", app=custom)
    clear_cache()
    fallback = _StubApp()
    help_checks.run_check("models", lang="en", app=fallback)

    assert seen == ["http://swap.local:9999", "http://flai-llamaswap:8080"]


@pytest.mark.parametrize("lang", ["en", "ru"])
def test_all_topics_never_render_secrets_hosts_ports_or_admin_paths(monkeypatch, lang):
    from app import db as app_db

    fake_key = "tvly-very-secret-value-1234"
    monkeypatch.setattr(tavily_keys, "get_tavily_key", lambda login: fake_key)
    monkeypatch.setattr(help_checks, "_tavily_cached_status", lambda *args, **kwargs: None)
    monkeypatch.setattr(app_db, "get_user_storage_limit", lambda login: None)
    monkeypatch.setattr(app_db, "get_user_storage_usage", lambda login: 0)
    monkeypatch.setattr(help_checks, "_probe_http", lambda *args, **kwargs: False)
    monkeypatch.setattr(help_checks, "_probe_internet", lambda ctx: False)
    monkeypatch.setattr(help_checks, "_can_query_db", lambda ctx: False)
    stub = _locale_stub_app(
        {
            "TAVILY_ENABLED": True,
            "SEARXNG_URL": "http://flai-searxng:8080",
            "CRAWLER_URL": "http://flai-crawler:11235",
            "QDRANT_URL": "http://qdrant:6333",
            "SD_WRAPPER_URL": "http://flai-sd:8081",
            "SVG_TRACE_URL": "http://flai-svg-trace:8090",
            "LTX_VIDEO_WRAPPER_URL": "http://flai-ltxvideo:8000",
            "WEMM_VIDEO_URL": "http://flai-wemm:8020",
            "MUSIC_URL": "http://flai-music:8030",
            "NETDIAG_URL": "http://flai-netdiag:8060",
            "STYLE": "neutral",
        }
    )
    forbidden = (fake_key, "flai-", ":8080", ":11235", ":6333", "http://", "https://", "Admin →", "Admin panel")

    for topic_id in topic_ids():
        clear_cache()
        result = help_checks.run_check(topic_id, login="alice", lang=lang, app=stub)
        rendered = " ".join(f"{finding.text} {finding.advice}" for finding in result.findings)
        rendered = f"{rendered} {result.reference}"
        for needle in forbidden:
            assert needle.lower() not in rendered.lower(), (topic_id, lang, needle)
