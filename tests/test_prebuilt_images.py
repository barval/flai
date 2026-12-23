"""Prebuilt deployment images: compose defaults, registry workflow and deploy fallback."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from app.config import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILES = (
    "docker-compose.gpu.base.yml",
    "docker-compose.gpu.nvidia.yml",
    "docker-compose.cpu.yml",
    "docker-compose.gpu-amd.yml",
    "docker-compose.gpu-intel.yml",
)
IMAGE_RE = re.compile(
    r"\$\{FLAI_IMAGE_REGISTRY:-ghcr\.io/barval\}/(flai-[a-z0-9-]+):\$\{FLAI_IMAGE_TAG:-([^}]+)\}(-[a-z0-9]+)?"
)


def _compose_images() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for name in COMPOSE_FILES:
        text = (ROOT / name).read_text(encoding="utf-8")
        for match in IMAGE_RE.finditer(text):
            found.add((match.group(1), match.group(3) or ""))
    return found


@pytest.mark.unit
def test_every_buildable_service_has_a_prebuilt_image_and_version_tag():
    matches = []
    for name in COMPOSE_FILES:
        text = (ROOT / name).read_text(encoding="utf-8")
        matches.extend(IMAGE_RE.finditer(text))
        assert "FLAI_IMAGE_TAG:-14.3" in text or not re.search(r"image: \S*flai", text)

    assert matches
    assert {match.group(2) for match in matches} == {APP_VERSION}
    assert _compose_images() == {
        ("flai-web", ""),
        ("flai-sd-cpp", "-cuda"),
        ("flai-sd-cpp", "-cpu"),
        ("flai-sd-cpp", "-vulkan"),
        ("flai-ltxvideo", "-cuda"),
        ("flai-ltxvideo", "-cpu"),
        ("flai-music", "-cuda"),
        ("flai-music", "-cpu"),
        ("flai-wemm", "-cuda"),
        ("flai-wemm", "-cpu"),
        ("flai-voice-isolator", "-cuda"),
        ("flai-voice-isolator", "-cpu"),
        ("flai-stem-separator", ""),
        ("flai-kokoro", ""),
        ("flai-piper", ""),
        ("flai-memory-embed", ""),
        ("flai-netdiag", ""),
        ("flai-docling", ""),
        ("flai-code-interpreter", ""),
        ("flai-llamaswap", "-vulkan"),
    }


@pytest.mark.unit
def test_the_workflow_publishes_every_compose_image_to_both_registries():
    workflow = yaml.safe_load((ROOT / ".github/workflows/images.yml").read_text(encoding="utf-8"))
    triggers = workflow.get("on", workflow.get(True))
    assert triggers["push"]["tags"] == ["v*"]
    assert "workflow_dispatch" in triggers
    assert "branches" not in triggers["push"]

    build = workflow["jobs"]["build"]
    assert build["permissions"]["packages"] == "write"
    matrix = {
        (entry["name"], entry.get("suffix", "")) for entry in build["strategy"]["matrix"]["include"]
    }
    assert matrix == _compose_images()

    text = (ROOT / ".github/workflows/images.yml").read_text(encoding="utf-8")
    assert "ghcr.io/barval/${{ matrix.name }}" in text
    assert "docker.io/barval/${{ matrix.name }}" in text
    assert "secrets.DOCKERHUB_USERNAME" in text
    assert "secrets.DOCKERHUB_TOKEN" in text
    assert "password: ${{ github.token }}" in text


@pytest.mark.unit
@pytest.mark.parametrize("script", ("deploy.sh", "deploy-ru.sh"))
def test_deploy_pulls_by_default_and_builds_with_flag(script: str):
    text = (ROOT / script).read_text(encoding="utf-8")
    assert "--build)" in text and "FORCE_BUILD=true" in text
    assert 'IMAGE_REGISTRY="${FLAI_IMAGE_REGISTRY:-ghcr.io/barval}"' in text
    assert 'IMAGE_MIRROR="${FLAI_IMAGE_MIRROR:-docker.io/barval}"' in text
    assert "pull_prebuilt_images() {" in text
    assert "--build " in text

    launch = text[text.index("build_and_launch() {") :]
    ghcr = launch.index('pull_prebuilt_images "$IMAGE_REGISTRY"')
    mirror = launch.index('pull_prebuilt_images "$IMAGE_MIRROR"')
    build = launch.index('docker compose -f "$COMPOSE_FILE" $PROFILES build')
    assert ghcr < mirror < build
    assert '[[ "$FORCE_BUILD" != "true" ]]' in launch
    assert '[[ "$FORCE_BUILD" == "true" ]]' in launch
