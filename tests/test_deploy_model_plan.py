"""The deploy script downloads only the tier's defaults.

Measured 2026-12-12: the old script fetched the pair *and* the universal model on
every GPU host, 5–12 GB the tier would never use. This runs the real shell
function with a fake `nvidia-smi` and records which files it would request.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ["deploy.sh", "deploy-ru.sh"]


def _function_text(script: str) -> str:
    text = (ROOT / script).read_text(encoding="utf-8")
    start = text.index("download_qwen36_universal() {")
    markers = ["# ── Stable Diffusion models ──", "# ── Модели Stable Diffusion ──"]
    end = min(text.index(marker, start) for marker in markers if marker in text)
    return text[start:end]


def _plan(
    tmp_path: Path, script: str, vram: str, ram: str = "32768", two_models: bool = False
) -> list[str]:
    models = tmp_path / "services" / "llamacpp" / "models"
    models.mkdir(parents=True)
    (tmp_path / "fn.sh").write_text(_function_text(script), encoding="utf-8")
    gh_bin = tmp_path / "bin"
    gh_bin.mkdir()
    fake = gh_bin / "nvidia-smi"
    fake.write_text('#!/bin/sh\necho "$FAKE_VRAM"\n', encoding="utf-8")
    fake.chmod(fake.stat().st_mode | 0o111)
    # The Qwen4 branch reads MemTotal; the host's own RAM must not decide the test.
    fake_awk = gh_bin / "awk"
    fake_awk.write_text('#!/bin/sh\necho "$FAKE_RAM_MB"\n', encoding="utf-8")
    fake_awk.chmod(fake_awk.stat().st_mode | 0o111)
    runner = tmp_path / "run.sh"
    runner.write_text(
        "info() { :; }\n"
        "warn() { :; }\n"
        "error() { echo \"ERROR $*\" >&2; exit 1; }\n"
        "HF_DOWNLOAD() { echo \"GET $2\"; }\n"
        "source fn.sh\n"
        "download_llamacpp_models\n",
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "PATH": f"{gh_bin}:{os.environ['PATH']}",
        "FAKE_VRAM": vram,
        "FAKE_RAM_MB": ram,
        "COMPOSE_FILE": "docker-compose.gpu.yml",
        "TWO_MODELS": "true" if two_models else "false",
    }
    out = subprocess.run(
        ["bash", str(runner)], cwd=tmp_path, env=env, text=True, capture_output=True, check=True
    ).stdout
    return [line.removeprefix("GET ") for line in out.splitlines() if line.startswith("GET ")]


@pytest.mark.parametrize("script", SCRIPTS)
class TestGpuPlan:
    def test_24gb_with_32gb_ram_gets_qwen4(self, tmp_path, script):
        got = _plan(tmp_path, script, "24564")

        assert "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf" in got
        assert "mmproj-Qwen4-35B-A3B-BF16.gguf" in got
        assert any("00002-of-00002.gguf" in name for name in got)  # the n-gram table
        assert not any("Qwen3VL" in name or "gemma" in name or "gpt-oss" in name for name in got)

    def test_16gb_with_32gb_ram_gets_qwen4(self, tmp_path, script):
        got = _plan(tmp_path, script, "16311")

        assert "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf" in got
        assert "mmproj-Qwen4-35B-A3B-BF16.gguf" in got
        assert not any("Qwen3VL" in name or "gemma" in name for name in got)

    def test_16gb_with_24gb_ram_keeps_qwen36(self, tmp_path, script):
        got = _plan(tmp_path, script, "16311", ram="24000")

        assert "Qwen3.6-35B-A3B-UD-IQ3_XXS.gguf" in got
        assert not any("Qwen4" in name for name in got)

    def test_12gb_gets_q2_with_offload(self, tmp_path, script):
        got = _plan(tmp_path, script, "12288")


        assert "Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf" in got
        assert not any("Qwen3VL" in name or "gemma" in name for name in got)

    def test_8gb_gets_the_pair_and_no_spare(self, tmp_path, script):
        got = _plan(tmp_path, script, "8192")

        assert "Qwen3VL-4B-Instruct-Q4_K_M.gguf" in got
        assert "Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf" in got
        assert not any("Qwen3VL-8B" in name or "gpt-oss" in name or "gemma" in name for name in got)

    def test_two_models_skips_the_projector_so_universal_stays_off(self, tmp_path, script):
        got = _plan(tmp_path, script, "16311", two_models=True)

        assert "Qwen3VL-8B-Instruct-Q4_K_M.gguf" in got
        assert "Qwen3.6-35B-A3B-UD-IQ3_XXS.gguf" in got
        # The Qwen3.6 projector is the only "mmproj-F16.gguf" line; the VL one is named.
        assert "mmproj-F16.gguf" not in got


@pytest.mark.parametrize("script", SCRIPTS)
def test_the_scripts_offer_auto_and_none(script):
    text = (ROOT / script).read_text(encoding="utf-8")

    assert 'MODELS_MODE="ask"' in text
    assert "--models=auto" in text
    assert "--models=none" in text
    assert "resolve_models_mode" in text
