"""The music sidecar answers a lifecycle contract, and FLAI asks it first.

Upstream ACE-Step can load a model and unload a LoRA adapter, but releases neither
the DiT, the VAE, the text encoder nor the LM. FLAI's contract adds `/v1/unload`
and `/v1/vram_info` beside the upstream app (no patch of upstream files), and the
resource manager unloads the weights before it pays for a container restart.

Measured 2026-12-01: the weights are ~4.7 GB, the process keeps ~2.2 GB of CUDA
context after an unload, and a restart costs 9.2 s plus a full cold start for the
next song. That is why the decision is arithmetic over free VRAM, not a constant.
"""

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "services" / "music" / "flai_contract.py"
ENTRYPOINT = ROOT / "services" / "music" / "entrypoint.sh"
DOCKERFILE = ROOT / "services" / "music" / "Dockerfile"
DOCKERFILE_CPU = ROOT / "services" / "music" / "Dockerfile.cpu"
MUSIC_MODULE = ROOT / "modules" / "music.py"
RESOURCE = ROOT / "app" / "resource_manager.py"


def test_the_contract_adds_both_routes_to_the_upstream_app():
    source = CONTRACT.read_text(encoding="utf-8")

    assert '"/v1/unload"' in source
    assert '"/v1/vram_info"' in source
    # The upstream app object is imported, never rebuilt: import sorting may merge
    # this line with `_wrap_response`, so the test reads the line, not its shape.
    import_line = next(
        line for line in source.splitlines() if line.startswith("from acestep.api_server import")
    )
    assert " app" in import_line or import_line.endswith("app")
    assert "Depends(verify_api_key)" in source


def test_the_unload_uses_the_upstream_release_helpers():
    """Re-implementing the release would drift from upstream's own teardown."""
    source = CONTRACT.read_text(encoding="utf-8")

    assert "unload_models" in source
    assert 'llm.unload()' in source
    assert "empty_cache" in source
    for attribute in ("text_encoder", "vae", "model"):
        assert f'"{attribute}"' in source


def test_the_contract_reports_what_it_holds():
    source = CONTRACT.read_text(encoding="utf-8")

    assert '"models_loaded"' in source
    assert '"lm_loaded"' in source
    assert "cuda_allocated_mb" in source
    assert "cuda_reserved_mb" in source


def test_the_image_serves_the_contract_instead_of_the_bare_entrypoint():
    entry = ENTRYPOINT.read_text(encoding="utf-8")
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")

    assert "uvicorn flai_contract:app" in entry
    assert "--workers 1" in entry
    assert "COPY flai_contract.py" in dockerfile


def test_the_client_can_ask_and_release():
    source = MUSIC_MODULE.read_text(encoding="utf-8")

    assert "def vram_info(" in source
    assert "def unload(" in source
    assert "/v1/vram_info" in source
    assert "/v1/unload" in source
    # The next song must reload through /v1/init, not send a request to a body
    # whose weights are gone.
    assert "self._loaded = False" in source


def test_the_gate_unloads_before_it_restarts():
    source = RESOURCE.read_text(encoding="utf-8")
    body = source.split("def release_music_vram", 1)[1].split("\n    def ", 1)[0]

    assert "self.unload_music_model()" in body
    assert "self.restart_music_container()" in body
    assert body.index("self.unload_music_model()") < body.index("self.restart_music_container()")


def test_a_process_holding_memory_without_models_is_still_released():
    """Measured 2026-12-01: after a failed init the sidecar reported
    models_loaded=false while its process held 2.2 GB; flag-only logic skipped it."""
    source = RESOURCE.read_text(encoding="utf-8")
    body = source.split("def release_music_vram", 1)[1].split("\n    def ", 1)[0]

    assert "cuda_allocated_mb" in body
    assert "MUSIC_IDLE_CUDA_MB" in body


def test_the_sidecars_are_released_before_the_fit_decision():
    """Measured 2026-12-04: with a 14.5 GB default model the music sidecar's
    memory is the difference between a load and a failed CUDA allocation, so the
    release has to happen before the plan decides, not only in the full-unload
    branch. A bare restart must not come back: it made every 16 GB chat wait for
    the container even when an unload was enough."""
    source = RESOURCE.read_text(encoding="utf-8")
    release = source.index("self.release_music_vram(needed_mb)")
    decision = source.index("if not plan:", release)

    assert release < decision
    branch = source.split('logger.info(f"ensure_vram_for [{model_type}]: unloading all models', 1)[1]
    branch = branch.split("# 2. Unload video pipeline", 1)[0]
    assert "self.release_music_vram(needed_mb)" not in branch
    assert "self.restart_music_container()" not in branch

def test_both_music_images_copy_the_lifecycle_contract():
    """The CPU image must carry flai_contract.py beside the upstream app.

    Measured 2026-12-07 on lenovo-book: Dockerfile.cpu copied only the
    entrypoint, uvicorn failed with "Could not import module flai_contract" and
    the sidecar restart-looped while /health reported music=error.
    """
    for path in (DOCKERFILE, DOCKERFILE_CPU):
        text = path.read_text(encoding="utf-8")
        assert "COPY flai_contract.py /app/flai_contract.py" in text, path
