# tests/test_wemm_client.py
"""The WeMM-Video client: availability, refusals and one parsed answer."""


import pytest

from modules import wemm

pytestmark = pytest.mark.unit


class _Response:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.content = b"{}" if payload is not None else b""
        self.text = str(payload)

    def json(self):
        return self._payload


@pytest.fixture
def clip(tmp_path):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"not really a clip")
    return path


def test_a_missing_url_is_not_configured(clip, monkeypatch):
    monkeypatch.setattr(wemm, "_url", lambda: "")
    with pytest.raises(wemm.WemmError) as excinfo:
        wemm.understand(str(clip), "what happens?")
    assert excinfo.value.code == "not_configured"


def test_a_missing_file_is_refused(clip, monkeypatch):
    monkeypatch.setattr(wemm, "_url", lambda: "http://wemm:8020")
    with pytest.raises(wemm.WemmError) as excinfo:
        wemm.understand("/nonexistent/clip.mp4", "what happens?")
    assert excinfo.value.code == "no_file"


def test_busy_and_model_missing_are_distinct(clip, monkeypatch):
    monkeypatch.setattr(wemm, "_url", lambda: "http://wemm:8020")
    monkeypatch.setattr(wemm.requests, "post", lambda *a, **k: _Response(503, {"error": "busy"}))
    with pytest.raises(wemm.WemmError) as excinfo:
        wemm.understand(str(clip), "what happens?")
    assert excinfo.value.code == "busy"

    monkeypatch.setattr(wemm.requests, "post", lambda *a, **k: _Response(503, {"error": "model_missing"}))
    with pytest.raises(wemm.WemmError) as excinfo:
        wemm.understand(str(clip), "what happens?")
    assert excinfo.value.code == "model_missing"


def test_an_empty_answer_is_an_error(clip, monkeypatch):
    monkeypatch.setattr(wemm, "_url", lambda: "http://wemm:8020")
    monkeypatch.setattr(wemm.requests, "post", lambda *a, **k: _Response(200, {"text": "  "}))
    with pytest.raises(wemm.WemmError) as excinfo:
        wemm.understand(str(clip), "what happens?")
    assert excinfo.value.code == "empty"


def test_a_successful_run_returns_the_text_and_timings(clip, monkeypatch):
    monkeypatch.setattr(wemm, "_url", lambda: "http://wemm:8020")
    payload = {"text": "A cat crosses the room.", "seconds": 12.5, "prefill_seconds": 11.3}
    monkeypatch.setattr(wemm.requests, "post", lambda *a, **k: _Response(200, payload))

    result = wemm.understand(str(clip), "what happens?")

    assert result["text"] == "A cat crosses the room."
    assert result["seconds"] == 12.5


def test_availability_is_cached_and_reset(monkeypatch):
    monkeypatch.setattr(wemm, "_url", lambda: "http://wemm:8020")
    calls = {"n": 0}

    def fake_get(*args, **kwargs):
        calls["n"] += 1
        return _Response(200, {"status": "ok"})

    monkeypatch.setattr(wemm.requests, "get", fake_get)
    wemm.reset_availability_cache()

    assert wemm.available() is True
    assert wemm.available() is True
    assert calls["n"] == 1

    wemm.reset_availability_cache()
    assert wemm.available() is True
    assert calls["n"] == 2


def test_adaptive_sampling_covers_a_long_clip():
    plan = wemm.remember_plan(120.0, fps=1.0, max_frames=32)
    assert plan["max_frames"] == 32
    assert plan["fps"] == pytest.approx(32 / 120, abs=1e-3)
    assert plan["covered_seconds"] == pytest.approx(120.0, abs=0.2)


def test_adaptive_sampling_keeps_short_clip_at_configured_rate():
    plan = wemm.remember_plan(10.0, fps=1.0, max_frames=32)
    assert plan["fps"] == 1.0
    assert plan["covered_seconds"] == pytest.approx(10.0, abs=0.1)


def test_understand_sends_the_planned_sampling(clip, monkeypatch):
    monkeypatch.setattr(wemm, "_url", lambda: "http://wemm:8020")
    captured = {}

    def fake_post(url, files=None, data=None, timeout=None):
        captured.update(data or {})
        return _Response(200, {"text": "ok", "seconds": 1.0})

    monkeypatch.setattr(wemm.requests, "post", fake_post)
    wemm.understand(str(clip), "what happens?", fps=0.2667, max_frames=32)
    assert captured["fps"] == "0.2667"
    assert captured["max_frames"] == "32"
