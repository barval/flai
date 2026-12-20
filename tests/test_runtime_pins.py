"""Runtime, image and dependency pins describe the shipped v14.2 stack."""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PY312 = "python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14"
PY311 = "python:3.11-slim@sha256:d53230baf257e695b3d3096b8bfe47bb24ebde171eb74b9d3c5164cf017849cf"
DEBIAN = "debian:trixie-slim@sha256:353279db7fe205451ab3aaf24621c31ce51c344b72fc8a1e9e8003dc03833747"


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


@pytest.mark.unit
def test_web_application_runtime_is_python_313():
    dockerfile = _read("Dockerfile")
    pyproject = _read("pyproject.toml")
    assert "FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534" in dockerfile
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
def test_locked_dependency_set_matches_the_current_updates():
    lock = _read("requirements.lock")
    for package in (
        "gunicorn==27.0.1",
        "networkx==3.7",
        "numpy==2.5.5",
        "protobuf==7.37.1",
        "pydantic==2.14.4",
        "qdrant-client==1.20.1",
        "regex==2026.12.19",
        "reportlab==5.1.3",
        "setuptools==84.2.1",
        "trafilatura==2.4.0",
        "tree-sitter==0.27.0",
        "urllib3==2.8.1",
        "xlsxwriter==3.3.7",
    ):
        assert package in lock, package


@pytest.mark.unit
def test_ci_tests_against_the_lock_and_scans_the_new_images():
    ci = _read(".github/workflows/ci.yml")
    assert "pip install -r requirements.lock" in ci
    for image in (
        "postgres:19.0-alpine",
        "redis:8.12.2-alpine",
        "unclecode/crawl4ai:0.9.6",
        "qdrant/qdrant:v1.20.4",
    ):
        assert image in ci, image


@pytest.mark.unit
@pytest.mark.parametrize("compose", ("docker-compose.gpu.base.yml", "docker-compose.cpu.yml"))
def test_infrastructure_image_pins(compose: str):
    text = _read(compose)
    for image in (
        "postgres:19.0-alpine",
        "redis:8.12.2-alpine",
        "qdrant/qdrant:v1.20.4",
        "unclecode/crawl4ai:0.9.6",
        "searxng/searxng:2026.12.19-d32e8c0b9@sha256:fef6fc765bbf465797b1aa22373b0f034ed2b92943f39ded6d91ab6a7704b84d",
        "onerahmet/openai-whisper-asr-webservice:v2.0.1",
    ):
        assert image in text, image
    assert "onerahmet/openai-whisper-asr-webservice:v1.11.0" not in text


@pytest.mark.unit
def test_gpu_overlay_uses_the_whisper_gpu_v201_image():
    text = _read("docker-compose.gpu.nvidia.yml")
    assert "onerahmet/openai-whisper-asr-webservice:v2.0.1-gpu" in text


@pytest.mark.unit
def test_sidecar_python_versions_and_kokoro_cache():
    for path in ("services/memory-embed/Dockerfile", "services/kokoro/Dockerfile.kokoro"):
        assert f"FROM {PY312}" in _read(path), path
    for path in ("services/voice-isolator/Dockerfile", "services/stem-separator/Dockerfile"):
        assert f"FROM {PY312}" in _read(path), path
        assert '"torch==2.16.0" "torchaudio==2.11.1"' in _read(path), path
    assert f"FROM {PY311}" in _read("services/piper/Dockerfile.piper")
    assert f"FROM {DEBIAN}" in _read("services/netdiag/Dockerfile")
    kokoro = _read("services/kokoro/Dockerfile.kokoro")
    assert "'HF_HOME']='/app/hf-cache'" in kokoro
    ruaccent_line = next(line for line in kokoro.splitlines() if "ruaccent preloaded OK" in line)
    assert "rm -rf" not in ruaccent_line
    kokoro_reqs = _read("services/kokoro/requirements.txt")
    for line in ("flask==3.1.3", "kokoro==0.9.4", "torch==2.16.0", "soundfile==0.14.0", "ruaccent==1.6.0"):
        assert line in kokoro_reqs, line
    memory_reqs = _read("services/memory-embed/requirements.txt")
    assert "flask==3.1.3" in memory_reqs and "fastembed==0.10.0" in memory_reqs


@pytest.mark.unit
def test_ltx_cpu_torch_versions_are_pinned():
    text = _read("services/ltx_video/Dockerfile.ltx_video")
    assert '"torch==2.16.0" --index-url https://download.pytorch.org/whl/cpu' in text
    assert '"torchvision==0.29.1" --index-url https://download.pytorch.org/whl/cpu' in text


@pytest.mark.unit
def test_frontend_vendor_versions():
    assert "DOMPurify 3.5.1" in _read("app/static/js/purify.min.js")
    assert "marked v18.4.2" in _read("app/static/js/marked.min.js")
    assert "Version 1.81.2 3d-force-graph" in _read("app/static/vendor/3d-force-graph.min.js")
    assert "Version 1.52.1 force-graph" in _read("app/static/vendor/force-graph.min.js")
    notices = _read("app/static/vendor/NOTICES.md")
    assert "| `3d-force-graph.min.js` | 1.81.2 |" in notices
    assert "| `force-graph.min.js` | 1.52.1 |" in notices


@pytest.mark.unit
def test_sidecar_and_wrapper_runtime_pins():
    assert "gunicorn==27.0.1" in _read("services/netdiag/requirements.txt")
    assert "gunicorn==27.0.1" in _read("services/wemm/requirements.txt")
    assert "flask==3.1.3" in _read("services/piper/requirements.txt")
    stem = _read("services/stem-separator/Dockerfile")
    for pin in ("demucs==4.1.0", "soundfile==0.14.0", "sphn==0.2.1", "safetensors==0.8.0", "huggingface-hub==2.8.0"):
        assert pin in stem, pin
    ltx = _read("services/ltx_video/Dockerfile.ltx_video")
    for pin in (
        "flask==3.1.3",
        "gunicorn==27.0.1",
        "pyyaml==6.0.2",
        "imageio==2.38.2",
        "imageio-ffmpeg==0.8.2",
        "av==18.1.1",
        "redis==8.2.1",
    ):
        assert pin in ltx, pin
    sd_commit = "da36a8e152bca4e6fcf10a9c11af5445082b1067"
    assert f"ARG SD_CPP_COMMIT={sd_commit}" in _read("services/sd_cpp/Dockerfile.sd_cpp")
    assert '"--backend", "te=cpu"' in _read("services/sd_cpp/sd_wrapper.py")
    ace = "2e59c9d00d62c86ddb3d3b779203a20663f001f7"
    for path in ("services/music/Dockerfile", "services/music/Dockerfile.cpu", "services/music/docker-compose.yml"):
        assert ace in _read(path), path


@pytest.mark.unit
def test_dockerignore_keeps_local_backups_and_notes_out_of_the_web_image():
    text = _read(".dockerignore")
    for entry in ("backups/", ".superpowers/", "graphify-out/"):
        assert entry in text, entry
