"""Kokoro torch worker is released after an idle period."""

from __future__ import annotations

import importlib.util
import time
from pathlib import Path

import pytest


def _kokoro_module():
    path = Path(__file__).resolve().parents[1] / "services" / "kokoro" / "app.py"
    spec = importlib.util.spec_from_file_location("kokoro_service_app_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class _FakeProc:
    def __init__(self, alive: bool = True):
        self._alive = alive
        self.terminated = False
        self.joined = False

    def is_alive(self):
        return self._alive and not self.terminated

    def terminate(self):
        self.terminated = True

    def join(self, timeout=None):
        self.joined = True


@pytest.mark.unit
def test_idle_worker_is_terminated(monkeypatch):
    module = _kokoro_module()
    proc = _FakeProc()
    monkeypatch.setattr(module, "WORKER_IDLE_TIMEOUT", 10)
    monkeypatch.setattr(module, "_worker_proc", proc)
    monkeypatch.setattr(module, "_last_worker_use", time.time() - 11)
    monkeypatch.setattr(module, "_active_worker_requests", 0)
    monkeypatch.setattr(module, "_request_queue", None)

    assert module._terminate_worker_if_idle() is True
    assert proc.terminated and proc.joined
    assert module._worker_proc is None


@pytest.mark.unit
def test_worker_is_kept_while_a_request_is_active_or_recent(monkeypatch):
    module = _kokoro_module()
    proc = _FakeProc()
    monkeypatch.setattr(module, "WORKER_IDLE_TIMEOUT", 10)
    monkeypatch.setattr(module, "_worker_proc", proc)
    monkeypatch.setattr(module, "_request_queue", None)

    monkeypatch.setattr(module, "_active_worker_requests", 1)
    monkeypatch.setattr(module, "_last_worker_use", time.time() - 100)
    assert module._terminate_worker_if_idle() is False

    monkeypatch.setattr(module, "_active_worker_requests", 0)
    monkeypatch.setattr(module, "_last_worker_use", time.time())
    assert module._terminate_worker_if_idle() is False
    assert not proc.terminated
    assert module._worker_proc is proc


@pytest.mark.unit
def test_zero_timeout_disables_worker_unload(monkeypatch):
    module = _kokoro_module()
    proc = _FakeProc()
    monkeypatch.setattr(module, "WORKER_IDLE_TIMEOUT", 0)
    monkeypatch.setattr(module, "_worker_proc", proc)
    monkeypatch.setattr(module, "_last_worker_use", time.time() - 10_000)
    monkeypatch.setattr(module, "_active_worker_requests", 0)

    assert module._terminate_worker_if_idle() is False
    assert not proc.terminated
