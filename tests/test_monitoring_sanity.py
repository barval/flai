"""Telemetry must not report a zero that reads like a healthy idle card."""

import logging

import pytest

from app.monitoring import system

pytestmark = pytest.mark.unit

MEMINFO = "MemTotal:       32000000 kB\nMemAvailable:   16000000 kB\n"
CPU = "cpu  100 0 100 800 0 0 0\n"


def _sample(monkeypatch, gpu):
    monkeypatch.setattr(system, "_gpu_reading", lambda: gpu)
    monkeypatch.setattr(
        system, "_read", lambda path: CPU if path == "/proc/stat" else MEMINFO
    )
    return system.sample()


def test_a_card_reading_keeps_the_usage_it_reports(monkeypatch):
    reading = _sample(monkeypatch, (12.0, 7694, 16311))

    assert reading["vram_used_mb"] == 7694
    assert reading["vram_total_mb"] == 16311
    assert reading["ram_used_mb"] == 15625
    assert reading["ram_total_mb"] == 31250


def test_a_host_without_a_card_reports_none_not_zero(monkeypatch):
    reading = _sample(monkeypatch, None)

    assert reading["vram_used_mb"] is None
    assert reading["vram_total_mb"] is None
    assert reading["gpu_pct"] is None


def test_zero_usage_with_a_card_present_is_logged(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=system.logger.name):
        reading = _sample(monkeypatch, (0.0, 0, 16311))

    assert reading["vram_total_mb"] == 16311
    assert "0 MB used" in caplog.text
