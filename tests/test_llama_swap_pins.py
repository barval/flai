"""All llama-swap pins describe one runtime build."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CUDA_IMAGE = "ghcr.io/mostlygeek/llama-swap:v283-cuda-b13360"
CUDA13_IMAGE = "ghcr.io/mostlygeek/llama-swap:v283-cuda13-b13360"
CPU_IMAGE = "ghcr.io/mostlygeek/llama-swap:v283-cpu-b13360"


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_gpu_and_cpu_compose_use_the_same_v283_build():
    gpu = _read("docker-compose.gpu.base.yml")
    cpu = _read("docker-compose.cpu.yml")
    assert f"llama-swap:v283-cuda-b13360" in gpu
    assert f"llama-swap:v283-cpu-b13360" in cpu
    assert "llama-swap:v279" not in gpu
    assert "llama-swap:v279" not in cpu


def test_deploy_scripts_match_the_compose_pins():
    for name in ("deploy.sh", "deploy-ru.sh"):
        text = _read(name)
        assert CUDA_IMAGE in text, name
        assert CUDA13_IMAGE in text, name
        assert "v273" not in text, name
        assert "b12407" not in text, name


def test_vulkan_image_uses_the_same_build():
    text = _read("services/llamacpp/Dockerfile.vulkan")
    assert "ARG LLAMA_SWAP_VERSION=v283" in text
    assert "ghcr.io/ggml-org/llama.cpp:server-vulkan-b13360" in text
    assert "b12407" not in text


def test_env_example_mentions_the_pinned_image():
    text = _read(".env.example")
    assert f"LLAMA_SWAP_IMAGE={CUDA_IMAGE}" in text
    assert "v279" not in text
