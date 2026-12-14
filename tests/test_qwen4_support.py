"""Qwen4-specific support: architecture detection, the n-gram table, RAM math."""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from app.vram_estimate import is_qwen4_model, ple_table_mb_for_path, split_siblings


def test_qwen4_is_detected_from_the_cached_architecture():
    cache = {"Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002": {"architecture": "qwen4exp"}}
    assert is_qwen4_model("Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002", cache) is True
    assert is_qwen4_model("Qwen3.6-35B-A3B-UD-Q2_K_XL", cache) is False
    assert is_qwen4_model("missing-model", cache) is False


def test_split_siblings_lists_the_whole_set_in_order(tmp_path):
    names = [
        "model-00002-of-00002.gguf",
        "model-00001-of-00002.gguf",
    ]
    for name in names:
        (tmp_path / name).write_bytes(b"x")
    siblings = split_siblings(str(tmp_path / "model-00001-of-00002.gguf"))
    assert [os.path.basename(s) for s in siblings] == [
        "model-00001-of-00002.gguf",
        "model-00002-of-00002.gguf",
    ]


def test_single_file_model_has_no_siblings(tmp_path):
    path = tmp_path / "plain.gguf"
    path.write_bytes(b"x")
    assert split_siblings(str(path)) == [str(path)]
    assert ple_table_mb_for_path(str(path)) == 0


def test_the_table_size_is_the_last_shard(tmp_path):
    main = tmp_path / "m-00001-of-00002.gguf"
    table = tmp_path / "m-00002-of-00002.gguf"
    main.write_bytes(b"x" * 1024)
    table.write_bytes(b"x" * (5 * 1024 * 1024))
    assert ple_table_mb_for_path(str(main)) == 5


def test_cpu_ram_estimate_counts_the_table_when_every_layer_is_on_the_gpu():
    from app.resource_manager import ResourceManager

    rm = ResourceManager.__new__(ResourceManager)
    config = {"model_name": "Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002"}
    with (
        patch("app.model_config.get_model_config", return_value=config),
        patch("app.utils.get_gguf_models_cached", return_value={
            "Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002": {"file_size_mb": 12374, "block_count": 40}
        }),
        patch("app.vram_estimate.is_qwen4_model", return_value=True),
        patch("app.vram_estimate.ple_table_mb", return_value=10986),
        patch.object(rm, "compute_llamacpp_config", return_value={"n_gpu_layers": -1}),
    ):
        assert rm.estimate_cpu_ram_mb("universal") == 10986


def test_cpu_ram_estimate_ignores_the_table_for_other_architectures():
    from app.resource_manager import ResourceManager

    rm = ResourceManager.__new__(ResourceManager)
    config = {"model_name": "Qwen3.6-35B-A3B-UD-Q2_K_XL"}
    with (
        patch("app.model_config.get_model_config", return_value=config),
        patch("app.utils.get_gguf_models_cached", return_value={
            "Qwen3.6-35B-A3B-UD-Q2_K_XL": {"file_size_mb": 11700, "block_count": 40}
        }),
        patch("app.vram_estimate.is_qwen4_model", return_value=False),
        patch.object(rm, "compute_llamacpp_config", return_value={"n_gpu_layers": -1}),
    ):
        assert rm.estimate_cpu_ram_mb("universal") == 0


def test_estimate_returns_zero_for_a_module_that_is_not_a_llm():
    from app.resource_manager import ResourceManager

    rm = ResourceManager.__new__(ResourceManager)
    assert rm.estimate_cpu_ram_mb("sd") == 0


def test_hub_vram_size_excludes_the_ngram_table():
    from app import model_hub

    parts = [
        {"path": "UD-IQ2_XS/model-00001-of-00002.gguf", "size_mb": 12374.0},
        {"path": "UD-IQ2_XS/model-00002-of-00002.gguf", "size_mb": 10986.0},
    ]
    with (
        patch("app.model_hub._runtime_size_mb", return_value=23360.0),
        patch("app.model_hub._repo_files", return_value=parts),
    ):
        qwen4 = model_hub._vram_size_mb("repo", "UD-IQ2_XS/model-00001-of-00002.gguf", {"arch": ["Qwen4MoeForConditionalGeneration"]})
        other = model_hub._vram_size_mb("repo", "UD-IQ2_XS/model-00001-of-00002.gguf", {"arch": ["Qwen3_5MoeForConditionalGeneration"]})
    assert qwen4 == pytest.approx(12374.0)
    assert other == pytest.approx(23360.0)


def test_the_16gb_universal_seed_is_qwen4_gsq():
    """The reference 16 GB / 32 GB host runs Qwen4 GSQ-RCO at 128K.

    Measured 2026-12-12: 12 expert layers in RAM, 15 392 MiB, 102.5 t/s. The
    Qwen3.6 tier stays for a GPU host that does not bring 32 GB of RAM.
    """
    from app.database import _UNIVERSAL_SEED, _UNIVERSAL_SEED_QWEN36

    assert _UNIVERSAL_SEED[15000] == "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS"
    assert _UNIVERSAL_SEED[24000] == "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS"
    assert _UNIVERSAL_SEED_QWEN36[15000] == "Qwen3.6-35B-A3B-UD-IQ3_XXS"
    assert _UNIVERSAL_SEED_QWEN36[11000] == "Qwen3.6-35B-A3B-UD-Q2_K_XL"


def test_ensure_vram_releases_sidecars_before_the_fit_decision():
    """A 5 GB music sidecar must not survive into the "it fits" fast path.

    Measured 2026-12-05: Qwen4 needs ~14.5 GB, the music sidecar held 5 GB, and
    llama.cpp failed to allocate while the gate reported that the model fits.
    """
    from app.resource_manager import ResourceManager

    rm = ResourceManager.__new__(ResourceManager)
    rm.hardware = type("H", (), {"available_vram_mb": 16000, "total_vram_mb": 16311, "platform": "cuda", "cuda_detected": True})()
    rm._model_last_used = {}
    with (
        patch.object(rm, "_resident_modules", return_value=[]),
        patch.object(rm, "_eviction_plan", return_value=[]),
        patch.object(rm, "_poll_vram"),
        patch.object(rm, "release_music_vram") as music,
        patch.object(rm, "release_voice_isolation_vram") as isolation,
    ):
        assert rm.ensure_vram_for("universal", 14500) is True
    music.assert_called_once_with(14500)
    isolation.assert_called_once_with(14500)


def test_qwen4_tier_charges_the_ngram_table_to_ram():
    """11 GB of RAM is not optional: without it the tier called a 12 GB host fit."""
    from app.vram_estimate import _classify_model_fit

    meta = {
        "Qwen4-x": {
            "file_size_mb": 12354,
            "block_count": 41,
            "expert_count": 256,
            "supports_mtp": True,
            "architecture": "qwen4exp",
        }
    }
    with (
        patch("app.utils.get_gguf_models_cached", return_value=meta),
        patch("app.utils.get_mmproj_size_mb", return_value=858),
        patch("app.vram_estimate._get_actual_vram_mb", return_value=(1000, 16311)),
        patch("app.vram_estimate._platform_has_gpu", return_value=True),
        patch("app.vram_estimate._get_total_ram_mb", return_value=31693),
        patch("app.vram_estimate._get_free_ram_mb", return_value=12000),
        patch("app.vram_estimate._get_llama_swap_running_ram_mb", return_value=0),
        patch("app.vram_estimate.ple_table_mb", return_value=10986),
        patch("app.database.get_vram_estimate", return_value={}),
    ):
        info = _classify_model_fit("Qwen4-x", 32786, module="universal")

    assert info["tier"] == "impossible"
    assert "10986" in info["message"]
