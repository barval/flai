"""Stem separation: the optional sidecar, the tool and the queue lane."""

from pathlib import Path

import pytest

from modules import stems

ROOT = Path(__file__).resolve().parents[1]


def test_without_a_url_the_sidecar_is_unavailable(monkeypatch):
    monkeypatch.setattr(stems, "_url", lambda: "")
    assert stems.available(force=True) is False
    stems.reset_availability_cache()


def test_a_disabled_sidecar_is_unavailable_even_with_a_url(monkeypatch):
    import app.config as config

    monkeypatch.setattr(stems, "_url", lambda: "http://stems:8003")
    monkeypatch.setattr(config, "setting", lambda key, default=None: False if key == "STEM_SEPARATION_ENABLED" else default)
    assert stems.available(force=True) is False
    stems.reset_availability_cache()


def test_a_request_without_a_url_names_the_configuration(monkeypatch):
    monkeypatch.setattr(stems, "_url", lambda: "")
    with pytest.raises(stems.StemError):
        stems.separate(b"RIFF", "audio/wav", "a.wav", max_minutes=5)


def test_vram_info_is_none_when_the_contract_is_missing(monkeypatch):
    monkeypatch.setattr(stems, "_url", lambda: "")
    assert stems.vram_info() is None
    assert stems.unload() is False


def test_the_tool_is_not_offered_without_the_sidecar(monkeypatch):
    from app import tools

    monkeypatch.setattr(stems, "available", lambda force=False: False)
    names = [item["function"]["name"] for item in tools.get_tool_definitions("ru")]
    assert "separate_stems" not in names


def test_the_tool_is_offered_when_the_sidecar_answers(monkeypatch):
    from app import tools

    monkeypatch.setattr(stems, "available", lambda force=False: True)
    names = [item["function"]["name"] for item in tools.get_tool_definitions("ru")]
    assert "separate_stems" in names


def test_the_task_runs_on_the_cpu_lane_and_is_dispatched():
    source = (ROOT / "app" / "queue.py").read_text(encoding="utf-8")
    classify = source.split("def _classify_task(", 1)[1].split("def ", 1)[0]
    assert 'if req_type == "stem_separate":' in classify
    assert '"crawl"' in classify.split('if req_type == "stem_separate":', 1)[1][:80]
    dispatch = source.split("def _process_request(", 1)[1].split("if task_type ==", 1)[0]
    assert "stem_separate" in source
    assert "self._process_stem_separate_task(task)" in source
    assert source.count("def _process_stem_separate_task(") == 1
    assert dispatch  # the dispatch chain is not empty


def test_the_stage_has_a_label_in_both_languages():
    events = (ROOT / "app" / "static" / "js" / "events.js").read_text(encoding="utf-8")
    template = (ROOT / "app" / "templates" / "chat.html").read_text(encoding="utf-8")
    assert "separating_stems: 'stage_separating_stems'" in events
    assert "'stage_separating_stems'" in template


def test_the_estimate_follows_the_measured_cpu_rate():
    # 2026-12-09: 180 s of audio took 83.5 s through the CPU sidecar.
    assert stems.estimate_seconds(180, "cpu") == 100


def test_the_estimate_uses_the_cuda_rate_when_the_sidecar_reports_a_card():
    assert stems.estimate_seconds(180, "cuda") == 37


def test_the_sidecar_answers_the_duration_probe_on_post():
    # The client posts the file; a GET-only route answered 405 and every tool
    # call failed before the separation started (measured 2026-12-09).
    source = (ROOT / "services" / "stem-separator" / "app.py").read_text(encoding="utf-8")
    assert '@app.route("/duration", methods=["GET", "POST"])' in source
