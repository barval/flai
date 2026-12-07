"""Every service the CPU stack can run must exist in the CPU compose file.

Measured 2026-12-07: the Crawl4AI sidecar was added in v12.4 only to the GPU
compose file, so `--with-crawler` started nothing on a CPU host although the
image is Playwright + Chromium with no GPU requirement. The release-preparation
script now compares the two service sets; this test holds the product itself to
the same rule.
"""

from pathlib import Path

import pytest
import yaml

from tests._compose import gpu_nvidia_services

ROOT = Path(__file__).resolve().parents[1]
CPU_COMPOSE = ROOT / "docker-compose.cpu.yml"

#: Services that genuinely cannot run on the CPU stack. Every entry needs a
#: reason; an omission is not an entry.
GPU_ONLY_SERVICES: set[str] = {
    # Opt-in GPU Whisper container from the NVIDIA overlay (`--with-whisper-gpu`);
    # the CPU stack runs the CPU ASR server instead.
    "whisper-gpu",
}


def _cpu_services() -> dict:
    return yaml.safe_load(CPU_COMPOSE.read_text(encoding="utf-8"))["services"]


@pytest.mark.unit
def test_every_gpu_service_has_a_cpu_twin() -> None:
    missing = set(gpu_nvidia_services()) - set(_cpu_services()) - GPU_ONLY_SERVICES

    assert missing == set(), f"services absent from docker-compose.cpu.yml: {sorted(missing)}"


@pytest.mark.unit
def test_the_crawler_runs_on_cpu_with_the_same_contract() -> None:
    gpu = gpu_nvidia_services()["crawler"]
    cpu = _cpu_services()["crawler"]

    assert cpu["profiles"] == ["with-crawler"]
    assert cpu["image"] == gpu["image"]
    assert cpu["mem_limit"] == gpu["mem_limit"]
    assert cpu["networks"] == gpu["networks"]
    assert cpu["environment"] == gpu["environment"]
    assert cpu["healthcheck"] == gpu["healthcheck"]


@pytest.mark.unit
def test_the_cpu_web_receives_the_crawler_token() -> None:
    environment = _cpu_services()["web"]["environment"]

    assert "CRAWL_API_TOKEN=${CRAWL4AI_API_TOKEN:-flai-crawler-token}" in environment
