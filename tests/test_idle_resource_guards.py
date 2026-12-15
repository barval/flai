"""Idle-resource guards: hidden-tab polling, sidecar torch imports and Redis clients."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS_DIR = ROOT / "app" / "static" / "js"


def _load_module(monkeypatch, name: str, path: Path):
    monkeypatch.syspath_prepend(str(path.parent))
    monkeypatch.delitem(sys.modules, "lifecycle", raising=False)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.mark.unit
def test_queue_status_feeds_the_counter_and_reconcile_is_slower():
    events = (JS_DIR / "events.js").read_text(encoding="utf-8")
    queue = (JS_DIR / "chat-queue.js").read_text(encoding="utf-8")

    assert "const SSE_RECONCILE_INTERVAL_MS = 15000;" in events
    assert "updateUIFromQueueStatus(data.counts)" in queue
    assert "if (!isTask && counts)" in queue
    status_route = (ROOT / "app" / "routes" / "queue.py").read_text(encoding="utf-8")
    assert 'status["counts"]' in status_route


@pytest.mark.unit
def test_hidden_tabs_do_not_poll_queue_status():
    source = (JS_DIR / "events.js").read_text(encoding="utf-8")

    reconcile = source[source.index("function startSseReconcile") : source.index("function _showHeaderCancelButton")]
    assert "document.hidden" in reconcile
    assert reconcile.index("document.hidden") < reconcile.index("fetchQueueStatus")

    fallback = source[source.index("// Fallback polling") :]
    assert "document.hidden" in fallback
    assert fallback.index("document.hidden") < fallback.index("fetchQueueStatus")

    visibility = source[
        source.index("document.addEventListener('visibilitychange'") : source.index("// Make functions globally accessible")
    ]
    assert "fetchQueueStatus" in visibility
    assert "verifyPendingRequests" in visibility


@pytest.mark.unit
def test_voice_isolator_device_probe_does_not_import_torch(monkeypatch):
    app_path = ROOT / "services" / "voice-isolator" / "app.py"
    lifecycle_path = ROOT / "services" / "voice-isolator" / "lifecycle.py"
    assert not re.search(r"^\s*import torch\b", app_path.read_text(encoding="utf-8"), re.M)
    assert not re.search(r"^\s*import torch\b", lifecycle_path.read_text(encoding="utf-8"), re.M)

    module = _load_module(monkeypatch, "voice_isolator_app_idle_test", app_path)
    monkeypatch.setenv("VOICE_ISOLATOR_DEVICE", "")
    monkeypatch.setattr(module.os.path, "exists", lambda path: path == "/dev/nvidia0")
    assert module._device() == "cuda"
    monkeypatch.setattr(module.os.path, "exists", lambda path: False)
    assert module._device() == "cpu"
    monkeypatch.setenv("VOICE_ISOLATOR_DEVICE", "cpu")
    monkeypatch.setattr(module.os.path, "exists", lambda path: True)
    assert module._device() == "cpu"

    lifecycle = _load_module(monkeypatch, "voice_isolator_lifecycle_idle_test", lifecycle_path)
    assert lifecycle._cuda_usage_mb() == (0, 0, 0)
    monkeypatch.delitem(sys.modules, "lifecycle", raising=False)


@pytest.mark.unit
def test_stem_separator_device_probe_does_not_import_torch(monkeypatch):
    app_path = ROOT / "services" / "stem-separator" / "app.py"
    lifecycle_path = ROOT / "services" / "stem-separator" / "lifecycle.py"
    assert not re.search(r"^\s*import torch\b", app_path.read_text(encoding="utf-8"), re.M)
    assert not re.search(r"^\s*import torch\b", lifecycle_path.read_text(encoding="utf-8"), re.M)

    module = _load_module(monkeypatch, "stem_separator_app_idle_test", app_path)
    monkeypatch.setenv("STEM_DEVICE", "")
    monkeypatch.setattr(module.os.path, "exists", lambda path: path == "/dev/nvidia0")
    assert module._device() == "cuda"
    monkeypatch.setattr(module.os.path, "exists", lambda path: False)
    assert module._device() == "cpu"

    lifecycle = _load_module(monkeypatch, "stem_separator_lifecycle_idle_test", lifecycle_path)
    assert lifecycle._cuda_usage_mb() == (0, 0, 0)
    monkeypatch.delitem(sys.modules, "lifecycle", raising=False)


@pytest.mark.unit
def test_queue_progress_routes_close_their_redis_clients():
    source = (ROOT / "app" / "routes" / "queue.py").read_text(encoding="utf-8")
    assert source.count("redis_lib.from_url") == 2
    assert source.count("r.close()") >= 2
