# tests/test_wemm_service.py
"""The WeMM sidecar contract: health, validation, one request at a time."""

import importlib.util
import io
import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SERVICE = Path(__file__).resolve().parents[1] / "services" / "wemm" / "app.py"


def _load():
    spec = importlib.util.spec_from_file_location("wemm_service", SERVICE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def service(tmp_path, monkeypatch):
    module = _load()
    for name in ("BIN", "MODEL", "MMPROJ", "AUDIO"):
        path = tmp_path / name.lower()
        path.write_bytes(b"x")
        monkeypatch.setattr(module, name, str(path))
    module.app.config["TESTING"] = True
    return module


@pytest.fixture
def client(service):
    return service.app.test_client()


def test_health_reports_a_missing_model(service, client, monkeypatch):
    monkeypatch.setattr(service, "MODEL", "/nonexistent/language.gguf")
    response = client.get("/health")
    assert response.status_code == 503
    assert response.get_json()["status"] == "model_missing"


def test_health_is_ok_when_the_bundle_is_present(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.get_json()["status"] == "ok"


def test_a_request_without_a_file_is_refused(client):
    response = client.post("/v1/understand", data={})
    assert response.status_code == 400
    assert response.get_json()["error"] == "no_file"


def test_an_oversized_clip_is_refused_before_it_reaches_the_model(service, client, monkeypatch):
    monkeypatch.setattr(service, "MAX_BYTES", 8)
    monkeypatch.setitem(service.app.config, "MAX_CONTENT_LENGTH", 8)
    response = client.post(
        "/v1/understand",
        data={"file": (io.BytesIO(b"0123456789"), "clip.mp4")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 413


def test_a_second_request_while_one_runs_is_busy(service, client):
    service._lock.acquire()
    try:
        response = client.post(
            "/v1/understand",
            data={"file": (io.BytesIO(b"clip"), "clip.mp4")},
            content_type="multipart/form-data",
        )
    finally:
        service._lock.release()
    assert response.status_code == 503
    assert response.get_json()["error"] == "busy"


def test_a_run_returns_the_native_result(service, client, monkeypatch):
    class FakeProcess:
        returncode = 0

        def __init__(self, command, **kwargs):
            self.command = command

        def communicate(self, timeout=None):
            output = self.command[self.command.index("--output") + 1]
            Path(output).write_text(
                json.dumps({"text": "A cat crosses the room.", "seconds": 1.2, "prefill_seconds": 0.4}),
                encoding="utf-8",
            )
            return "", ""

    monkeypatch.setattr(service.subprocess, "Popen", FakeProcess)

    response = client.post(
        "/v1/understand",
        data={"file": (io.BytesIO(b"clip"), "clip.mp4"), "prompt": "What happens?"},
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["text"] == "A cat crosses the room."
    assert payload["seconds"] == 1.2


def test_a_fractional_fps_reaches_the_native_command(service, client, monkeypatch):
    captured = {}

    class FakeProcess:
        returncode = 0

        def __init__(self, command, **kwargs):
            captured["command"] = command

        def communicate(self, timeout=None):
            output = captured["command"][captured["command"].index("--output") + 1]
            Path(output).write_text(json.dumps({"text": "ok"}), encoding="utf-8")
            return "", ""

    monkeypatch.setattr(service.subprocess, "Popen", FakeProcess)
    response = client.post(
        "/v1/understand",
        data={"file": (io.BytesIO(b"clip"), "clip.mp4"), "fps": "0.2667", "max_frames": "32"},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    command = captured["command"]
    assert command[command.index("--fps") + 1] == "0.2667"
    assert command[command.index("--max-frames") + 1] == "32"
