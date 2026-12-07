"""The voice isolator answers the media-sidecar lifecycle contract.

Measured 2026-12-04 (v13.8 roadmap review): the music sidecar reports what it
holds and accepts an unload, while the isolator answered only `/health`,
`/duration`, `/isolate` and `/cancel` — so the resource manager could not ask it
anything and treated it as a container type instead of a service.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from flask import Flask

pytestmark = pytest.mark.unit

SIDECAR = Path(__file__).resolve().parents[1] / "services" / "voice-isolator"
sys.path.insert(0, str(SIDECAR))

from lifecycle import register_lifecycle  # noqa: E402


def _client(busy: bool, cancelled: bool = False):
    app = Flask("isolator-test")
    state = {"busy": busy, "cancelled": cancelled}
    register_lifecycle(
        app,
        is_busy=lambda: state["busy"],
        cancel_active=lambda: state["cancelled"],
    )
    return app.test_client(), state


def test_an_idle_isolator_holds_nothing():
    client, _ = _client(busy=False)

    payload = client.get("/v1/vram_info").get_json()

    assert payload["code"] == 200
    assert payload["data"]["models_loaded"] is False
    assert payload["data"]["busy"] is False


def test_a_running_isolation_is_reported_as_loaded():
    client, _ = _client(busy=True)

    data = client.get("/v1/vram_info").get_json()["data"]

    assert data["models_loaded"] is True
    assert data["busy"] is True


def test_unload_cancels_the_running_child():
    client, state = _client(busy=True, cancelled=True)

    payload = client.post("/v1/unload").get_json()

    assert payload["code"] == 200
    assert payload["data"]["cancelled"] is True


def test_unload_on_an_idle_sidecar_is_a_no_op():
    client, _ = _client(busy=False, cancelled=False)

    payload = client.post("/v1/unload").get_json()

    assert payload["code"] == 200
    assert payload["data"]["unloaded"] is True
    assert payload["data"]["cancelled"] is False


def test_the_sidecar_registers_the_contract_in_its_app():
    """The routes must be wired into the real sidecar, not only into the test."""
    source = (SIDECAR / "app.py").read_text(encoding="utf-8")

    assert "register_lifecycle(app" in source


class _FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = ""

    def json(self):
        return self._payload


class TestTheClient:
    """modules.voice_isolation speaks the two routes, and degrades to None."""

    @pytest.fixture(autouse=True)
    def _isolator_url(self, monkeypatch):
        """Give the client a URL: the CI has no .env to supply one.

        Without it `_url()` is empty, `vram_info()` returns None and `unload()`
        returns False before the monkeypatched `_get`/`_post` is ever called —
        the tests passed locally only because .env sets VOICE_ISOLATION_URL.
        """
        from modules import voice_isolation

        monkeypatch.setattr(voice_isolation, "_url", lambda: "http://iso:8001")

    def test_vram_info_reads_the_data_block(self, monkeypatch):
        from modules import voice_isolation

        monkeypatch.setattr(
            voice_isolation, "_get", lambda url, **kw: _FakeResponse(
                200, {"data": {"models_loaded": True, "busy": True, "cuda_allocated_mb": 1700}}
            )
        )

        info = voice_isolation.vram_info()

        assert info["models_loaded"] is True
        assert info["cuda_allocated_mb"] == 1700

    def test_vram_info_is_none_without_the_contract(self, monkeypatch):
        from modules import voice_isolation

        monkeypatch.setattr(voice_isolation, "_get", lambda url, **kw: _FakeResponse(404))
        assert voice_isolation.vram_info() is None

        def _boom(url, **kw):
            raise RuntimeError("connection refused")

        monkeypatch.setattr(voice_isolation, "_get", _boom)
        assert voice_isolation.vram_info() is None

    def test_unload_posts_to_the_lifecycle_route(self, monkeypatch):
        from modules import voice_isolation

        seen = {}

        def _post(url, **kw):
            seen["url"] = url
            return _FakeResponse(200, {"data": {"unloaded": True, "cancelled": True}})

        monkeypatch.setattr(voice_isolation, "_post", _post)

        assert voice_isolation.unload() is True
        assert seen["url"].endswith("/v1/unload")


class TestTheResourceManager:
    """release_voice_isolation_vram decides by what the sidecar reports."""

    def test_an_idle_isolator_is_left_alone(self, monkeypatch):
        from app import resource_manager

        manager = resource_manager.ResourceManager()
        monkeypatch.setattr(resource_manager, "setting", lambda key, default=None: "http://iso:8001")
        monkeypatch.setattr(
            manager, "voice_isolation_vram_info",
            lambda: {"models_loaded": False, "busy": False, "cuda_allocated_mb": 0},
        )
        called = {"unload": False}
        monkeypatch.setattr(manager, "unload_voice_isolation", lambda: called.update(unload=True) or True)

        manager.release_voice_isolation_vram(1700)

        assert called["unload"] is False

    def test_a_busy_isolator_is_unloaded(self, monkeypatch):
        from app import resource_manager

        manager = resource_manager.ResourceManager()
        monkeypatch.setattr(resource_manager, "setting", lambda key, default=None: "http://iso:8001")
        monkeypatch.setattr(
            manager, "voice_isolation_vram_info",
            lambda: {"models_loaded": True, "busy": True, "cuda_allocated_mb": 1700},
        )
        calls = {"unload": 0}
        monkeypatch.setattr(
            manager, "unload_voice_isolation", lambda: calls.update(unload=calls["unload"] + 1) or True
        )
        monkeypatch.setattr(manager, "_poll_vram", lambda: None)
        manager.hardware.available_vram_mb = 20000

        manager.release_voice_isolation_vram(1700)

        assert calls["unload"] == 1


def test_the_vram_gate_asks_the_isolator_before_evicting():
    """The CUDA path releases a running isolation before it demands the card.

    Measured 2026-12-04: the isolator's child process was invisible to the gate,
    which could evict the chat model while an isolation was still running.
    """
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    body = source.split("if voice_isolation.device() == \"cuda\":", 1)[1].split("else:", 1)[0]

    assert "release_voice_isolation_vram" in body
    assert body.index("release_voice_isolation_vram") < body.index("ensure_vram_for(")


def test_whisper_reports_a_restart_not_an_unload():
    """The ASR image is third-party; only a restart frees its CUDA context.

    Measured 2026-12-04 (roadmap review): the whisper branch called itself an
    unload and returned True, so the caller could not tell a freed card from a
    restarted container.
    """
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "resource_manager.py").read_text(encoding="utf-8")
    body = source.split('if model_id == "whisper":', 1)[1].split("backend_type =", 1)[0]

    assert "restart" in body.lower()
    assert "return restarted" in body
    assert "def _restart_whisper_container(self) -> bool:" in source


class TestMusicSeed:
    """A take is reproducible: the seed is sent in and returned to the person."""

    def test_a_requested_seed_turns_off_the_random_one(self):
        from modules.music import generation_body

        body = generation_body("pop", "[verse]\nline", 30, "ru", "ace-step", "lm", "mp3", seed=4242)

        assert body["use_random_seed"] is False
        assert body["seed"] == 4242

    def test_without_a_seed_the_take_stays_random(self):
        from modules.music import generation_body

        body = generation_body("pop", "", 30, "ru", "ace-step", "lm", "mp3")

        assert body["use_random_seed"] is True
        assert "seed" not in body


def test_the_music_tool_carries_the_seed_to_the_queue(monkeypatch):
    """The number the person pastes from a previous answer reaches the render."""
    from app import tools

    queued = {}

    class _Queue:
        def add_request(self, *args, **kwargs):
            queued["data"] = args[2]

    class _Music:
        max_duration_s = 600
        default_duration_s = 30

    class _App:
        modules = {"music": _Music()}
        request_queue = _Queue()

    monkeypatch.setattr(tools, "current_flai_app", lambda: _App())
    tools._exec_generate_music(
        {"app": _App(), "user_id": "u", "current_session_id": "s", "lang": "en", "user_class": 2},
        prompt="pop",
        seed=4242,
    )

    assert queued["data"]["seed"] == 4242


class _FakeRedis:
    def __init__(self):
        self.store = {}
        self.expires = {}

    def get(self, key):
        return self.store.get(key)

    def incrby(self, key, amount):
        self.store[key] = int(self.store.get(key, 0)) + int(amount)
        return self.store[key]

    def expire(self, key, ttl):
        self.expires[key] = ttl


class TestDailyAllowance:
    """Five minutes of audio costs 75-100 minutes on the CPU; a day has a limit."""

    def test_a_first_recording_is_allowed_and_counted(self):
        from app.tools import voice_isolation_allowance

        redis = _FakeRedis()
        allowed, remaining = voice_isolation_allowance(redis, "alice", 300, 60)

        assert allowed is True
        assert remaining == 3600 - 300
        assert redis.store["voice_iso:seconds:alice"] == 300

    def test_a_recording_over_the_remaining_allowance_is_refused(self):
        from app.tools import voice_isolation_allowance

        redis = _FakeRedis()
        redis.store["voice_iso:seconds:bob"] = 3500

        allowed, remaining = voice_isolation_allowance(redis, "bob", 300, 60)

        assert allowed is False
        assert remaining == 100
        assert redis.store["voice_iso:seconds:bob"] == 3500

    def test_zero_disables_the_allowance(self):
        from app.tools import voice_isolation_allowance

        redis = _FakeRedis()

        allowed, remaining = voice_isolation_allowance(redis, "carol", 10**6, 0)

        assert allowed is True
        assert remaining is None


def test_the_isolation_tool_charges_the_allowance_and_reports_the_position():
    """Measured 2026-12-04: the tool queued every recording and said nothing."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "tools.py").read_text(encoding="utf-8")
    body = source.split("def _exec_isolate_voice(", 1)[1].split("\ndef ", 1)[0]

    assert "voice_isolation_allowance(" in body
    assert "VOICE_ISOLATION_DAILY_MINUTES" in body
    assert body.index("voice_isolation_allowance(") < body.index("add_request(")
    assert "position" in body and "ahead" in body


class TestDocumentVersions:
    """Ten versions are kept; the person can see what changed and the quota sees them."""

    def test_a_unified_diff_names_the_changed_line(self):
        from app.documents_diff import text_diff

        out = text_diff("alpha\nbeta\ngamma", "alpha\nBETA\ngamma")

        assert "-beta" in out
        assert "+BETA" in out

    def test_a_container_format_has_no_text_diff(self):
        from app.documents_diff import text_diff

        assert text_diff("", "", fmt="docx") == ""

    def test_versions_are_charged_to_storage(self, test_app):
        with test_app.app_context():
            import uuid

            from app import db

            doc_id = str(uuid.uuid4())
            db.save_document(
                "alice", doc_id, "note.md", 10, "md", "alice/note.md", source="generated"
            )
            before = db.get_user_storage_usage("alice")
            db.add_document_version(doc_id, 1, "md", content="x" * 500)
            db.add_document_version(doc_id, 2, "md", content="y" * 500)

            assert db.get_user_storage_usage("alice") - before >= 1000


def test_the_library_offers_versions_and_a_diff():
    """Measured 2026-12-04: ten versions existed with no route to read them."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "routes" / "documents.py").read_text(encoding="utf-8")

    assert '@bp.route("/documents/<doc_id>/versions", methods=["GET"])' in source
    assert '@bp.route("/documents/<doc_id>/versions/<int:version>", methods=["GET"])' in source
    assert '@bp.route("/documents/<doc_id>/versions/<int:old_version>/diff/<int:new_version>", methods=["GET"])' in source
    assert "text_diff(" in source


def test_the_document_card_opens_the_version_history():
    """The dialog lists versions and shows a diff, from the routes added above."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    js = (root / "app" / "static" / "js" / "chat-documents.js").read_text(encoding="utf-8")
    css = (root / "app" / "static" / "css" / "chat.css").read_text(encoding="utf-8")
    tpl = (root / "app" / "templates" / "chat.html").read_text(encoding="utf-8")

    assert 'class="versions-document-button"' in js
    assert "function openDocumentVersions(" in js
    assert "/versions/" in js and "/diff/" in js
    assert ".doc-versions-overlay" in css and ".doc-diff" in css
    assert "'documents_versions'" in tpl


def test_the_versions_route_answers_and_diffs_two_bodies(test_app):
    """The route reads what the DB stores, for the owner only."""
    import uuid

    with test_app.app_context():
        from app import db

        doc_id = str(uuid.uuid4())
        db.save_document("alice", doc_id, "note.md", 10, "md", "alice/note.md", source="generated")
        db.add_document_version(doc_id, 1, "md", content="alpha\nbeta")
        db.add_document_version(doc_id, 2, "md", content="alpha\nBETA")

    client = test_app.test_client()
    with client.session_transaction() as sess:
        sess["login"] = "alice"

    listed = client.get(f"/api/documents/{doc_id}/versions")
    assert listed.status_code == 200
    assert [v["version"] for v in listed.get_json()["versions"]] == [2, 1]

    diff = client.get(f"/api/documents/{doc_id}/versions/1/diff/2")
    assert diff.status_code == 200
    assert "+BETA" in diff.get_json()["diff"]


class TestSchedulerWebhook:
    """A reminder can reach a person who is not looking at FLAI."""

    def test_the_signature_is_hmac_sha256_of_the_body(self):
        import hashlib
        import hmac

        from app.scheduler_webhook import sign

        body = b'{"kind": "reminder"}'
        expected = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()

        assert sign("s3cret", body) == expected

    def test_the_payload_names_the_person_and_the_item(self):
        from app.scheduler_webhook import build_payload

        payload = build_payload(
            {"id": "sched-1", "user_id": "alice", "kind": "reminder", "title": "Report"},
            "Check the report",
            42,
        )

        assert payload["user"] == "alice"
        assert payload["item_id"] == "sched-1"
        assert payload["kind"] == "reminder"
        assert payload["text"] == "Check the report"
        assert payload["message_id"] == 42

    def test_no_url_sends_nothing(self, monkeypatch):
        from app import scheduler_webhook

        calls = []
        monkeypatch.setattr(scheduler_webhook.requests, "post", lambda *a, **k: calls.append(a))
        monkeypatch.setattr(scheduler_webhook, "_setting", lambda key, default=None: "")

        scheduler_webhook.notify_now({}, "text", 1)

        assert calls == []

    def test_a_failing_webhook_never_raises(self, monkeypatch):
        from app import scheduler_webhook

        def _boom(*a, **k):
            raise RuntimeError("no route to host")

        monkeypatch.setattr(scheduler_webhook.requests, "post", _boom)
        monkeypatch.setattr(scheduler_webhook, "_setting", lambda key, default=None: "http://hook")

        assert scheduler_webhook.notify_now({"user_id": "alice"}, "text", 1) is False

    def test_delivery_hands_the_item_to_the_webhook(self):
        from pathlib import Path

        source = (Path(__file__).resolve().parents[1] / "app" / "scheduler.py").read_text(encoding="utf-8")
        body = source.split("def deliver_message(", 1)[1].split("\n# The user's service class", 1)[0]

        assert "scheduler_webhook" in body
