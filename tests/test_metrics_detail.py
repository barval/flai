"""Per-stage duration and GPU-lock wait Prometheus histograms."""

from __future__ import annotations

from pathlib import Path

import pytest

from app import metrics_store

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean_metrics():
    metrics_store.reset()
    yield
    metrics_store.reset()


@pytest.mark.unit
def test_histogram_render_has_cumulative_buckets_sum_and_count():
    metrics_store.observe_stage("routing", 0.2)
    metrics_store.observe_stage("routing", 0.4)
    metrics_store.observe_gpu_lock_wait("fast", 0.03)
    text = "\n".join(metrics_store.render_prometheus())

    assert "# TYPE flai_stage_duration_seconds histogram" in text
    assert 'flai_stage_duration_seconds_bucket{stage="routing",le="0.1"} 0' in text
    assert 'flai_stage_duration_seconds_bucket{stage="routing",le="0.25"} 1' in text
    assert 'flai_stage_duration_seconds_bucket{stage="routing",le="0.5"} 2' in text
    assert 'flai_stage_duration_seconds_bucket{stage="routing",le="+Inf"} 2' in text
    assert 'flai_stage_duration_seconds_count{stage="routing"} 2' in text
    assert 'flai_stage_duration_seconds_sum{stage="routing"} 0.600000' in text
    assert 'flai_gpu_lock_wait_seconds_bucket{worker="fast",le="0.05"} 1' in text
    assert 'flai_gpu_lock_wait_seconds_count{worker="fast"} 1' in text


@pytest.mark.unit
def test_histogram_families_are_declared_before_the_first_observation():
    text = "\n".join(metrics_store.render_prometheus())
    assert "# HELP flai_stage_duration_seconds" in text
    assert "# TYPE flai_gpu_lock_wait_seconds histogram" in text


@pytest.mark.unit
def test_stage_transition_closes_the_previous_stage(monkeypatch):
    clock = iter([100.0, 103.5, 108.0])
    monkeypatch.setattr(metrics_store.time, "monotonic", lambda: next(clock))

    metrics_store.stage_transition("task-1", "routing")
    metrics_store.stage_transition("task-1", "searching_web")
    metrics_store.stage_transition("task-1", "searching_web")
    metrics_store.stage_done("task-1")
    text = "\n".join(metrics_store.render_prometheus())

    assert 'flai_stage_duration_seconds_count{stage="routing"} 1' in text
    assert 'flai_stage_duration_seconds_sum{stage="routing"} 3.500000' in text
    assert 'flai_stage_duration_seconds_count{stage="searching_web"} 1' in text
    assert 'flai_stage_duration_seconds_sum{stage="searching_web"} 4.500000' in text


@pytest.mark.unit
def test_metrics_endpoint_serves_recorded_samples(client):
    metrics_store.observe_stage("routing", 0.25)
    metrics_store.observe_gpu_lock_wait("slow", 1.5)
    body = client.get("/metrics").get_data(as_text=True)
    assert 'flai_stage_duration_seconds_count{stage="routing"} 1' in body
    assert 'flai_gpu_lock_wait_seconds_count{worker="slow"} 1' in body


@pytest.mark.unit
def test_queue_and_endpoint_wire_the_new_metrics_and_pack_uses_them():
    queue = (ROOT / "app" / "queue.py").read_text(encoding="utf-8")
    for needle in ("metrics_store.stage_transition", "metrics_store.stage_done",
                   'observe_gpu_lock_wait("fast"', 'observe_gpu_lock_wait("slow"',
                   'observe_gpu_lock_wait("background"'):
        assert needle in queue
    app_init = (ROOT / "app" / "__init__.py").read_text(encoding="utf-8")
    assert "metrics_store.render_prometheus()" in app_init
    dashboard = (ROOT / "monitoring" / "grafana" / "flai-dashboard.json").read_text(encoding="utf-8")
    alerts = (ROOT / "monitoring" / "prometheus" / "flai-alerts.yml").read_text(encoding="utf-8")
    assert "flai_stage_duration_seconds_bucket" in dashboard
    assert "flai_gpu_lock_wait_seconds_bucket" in dashboard
    assert "FlaiGpuLockWaitHigh" in alerts
