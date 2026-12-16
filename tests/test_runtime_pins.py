"""Runtime, image and dependency pins describe the shipped v14.1 stack."""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PY312 = "python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
PY311 = "python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34"


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


@pytest.mark.unit
def test_web_application_runtime_is_python_313():
    dockerfile = _read("Dockerfile")
    pyproject = _read("pyproject.toml")
    assert "FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7" in dockerfile
    assert 'requires-python = ">=3.13"' in pyproject
    assert 'target-version = "py313"' in pyproject
    assert 'python_version = "3.13"' in pyproject


@pytest.mark.unit
def test_ci_and_deploy_helpers_use_python_313():
    ci = _read(".github/workflows/ci.yml")
    metadata = _read(".github/workflows/dockerhub-metadata.yml")
    assert 'python-version: "3.11"' not in ci
    assert 'python-version: "3.11"' not in metadata
    assert ci.count('python-version: "3.13"') == 5
    assert 'python-version: "3.13"' in metadata
    for script in ("deploy.sh", "deploy-ru.sh"):
        text = _read(script)
        assert "        python:3.13-slim \\" in text, script
        assert "        python:3.11-slim \\" not in text, script


@pytest.mark.unit
def test_locked_dependency_set_matches_the_v141_updates():
    lock = _read("requirements.lock")
    for package in (
        "networkx==3.7",
        "numpy==2.5.5",
        "pydantic==2.14.4",
        "qdrant-client==1.20.1",
        "reportlab==5.1.3",
        "setuptools==84.2.1",
        "trafilatura==2.4.0",
        "urllib3==2.8.1",
    ):
        assert package in lock, package


@pytest.mark.unit
def test_ci_tests_against_the_lock_and_scans_the_new_images():
    ci = _read(".github/workflows/ci.yml")
    assert "pip install -r requirements.lock" in ci
    for image in (
        "postgres:18.7-alpine",
        "redis:8.12.0-alpine",
        "unclecode/crawl4ai:0.9.6",
        "qdrant/qdrant:v1.20.4",
    ):
        assert image in ci, image


@pytest.mark.unit
@pytest.mark.parametrize("compose", ("docker-compose.gpu.base.yml", "docker-compose.cpu.yml"))
def test_infrastructure_image_pins(compose: str):
    text = _read(compose)
    for image in (
        "postgres:18.7-alpine",
        "redis:8.12.0-alpine",
        "qdrant/qdrant:v1.20.4",
        "unclecode/crawl4ai:0.9.6",
        "searxng/searxng:2026.12.12-24d2ed53d@sha256:2c7656ab9a5f6d50783c9345174d126c070de859ac784045b603b90db7effcd0",
        "onerahmet/openai-whisper-asr-webservice:v1.11.0",
    ):
        assert image in text, image
    assert "onerahmet/openai-whisper-asr-webservice:v1.10.0" not in text


@pytest.mark.unit
def test_gpu_overlay_uses_the_whisper_gpu_v111_image():
    text = _read("docker-compose.gpu.nvidia.yml")
    assert "onerahmet/openai-whisper-asr-webservice:v1.11.0-gpu" in text


@pytest.mark.unit
def test_sidecar_python_versions_and_kokoro_cache():
    for path in ("services/memory-embed/Dockerfile", "services/kokoro/Dockerfile.kokoro"):
        assert f"FROM {PY312}" in _read(path), path
    for path in ("services/voice-isolator/Dockerfile", "services/stem-separator/Dockerfile"):
        assert f"FROM {PY312}" in _read(path), path
        assert '"torch==2.15.0" "torchaudio==2.11.1"' in _read(path), path
    assert f"FROM {PY311}" in _read("services/piper/Dockerfile.piper")
    kokoro = _read("services/kokoro/Dockerfile.kokoro")
    assert "'HF_HOME']='/app/hf-cache'" in kokoro
    ruaccent_line = next(line for line in kokoro.splitlines() if "ruaccent preloaded OK" in line)
    assert "rm -rf" not in ruaccent_line
    kokoro_reqs = _read("services/kokoro/requirements.txt")
    for line in ("flask==3.1.3", "kokoro==0.9.4", "torch==2.15.0", "ruaccent==1.6.0"):
        assert line in kokoro_reqs, line
    memory_reqs = _read("services/memory-embed/requirements.txt")
    assert "flask==3.1.3" in memory_reqs and "fastembed==0.10.0" in memory_reqs


@pytest.mark.unit
def test_dockerignore_keeps_local_backups_and_notes_out_of_the_web_image():
    text = _read(".dockerignore")
    for entry in ("backups/", ".superpowers/", "graphify-out/"):
        assert entry in text, entry
