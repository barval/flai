"""MoE partial offload: `--n-cpu-moe` is a layer count, not an expert count."""

import logging
import types
from unittest.mock import patch

from app.resource_manager import ResourceManager, _moe_cpu_layers

GSQ = "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002"


def _rm():
    rm = object.__new__(ResourceManager)
    rm.hardware = types.SimpleNamespace(
        total_vram_mb=16311, accelerator="cuda", cuda_detected=True, available_ram_mb=20000
    )
    rm.logger = logging.getLogger("test")
    rm.kv_per_token_for = types.MethodType(lambda self, module: 0.0049, rm)
    return rm


def _meta(name, **overrides):
    row = {
        "file_size_mb": 14818,
        "block_count": 41,
        "expert_count": 256,
        "architecture": "qwen4exp",
        "supports_mtp": True,
    }
    row.update(overrides)
    return {name: row}


def _config(rm, name, ctx, meta):
    with (
        patch("app.utils.get_gguf_models_cached", return_value=meta),
        patch("app.model_config.get_model_config", return_value={"model_name": name, "context_length": ctx}),
        patch("app.utils.get_mmproj_size_mb", return_value=861),
        patch("app.vram_estimate.vram_fit_ratio", return_value=0.95),
    ):
        return rm.compute_llamacpp_config("universal")


def test_qwen4_offloads_expert_layers_and_keeps_layers_on_gpu():
    cfg = _config(_rm(), GSQ, 131072, _meta(GSQ))
    assert cfg["n_gpu_layers"] == -1
    assert cfg["n_cpu_moe"] == 12
    assert cfg["flash_attn"] is True
    assert cfg["offload_kqv"] is False


def test_qwen36_that_fits_keeps_everything_on_gpu():
    name = "Qwen3.6-35B-A3B-UD-IQ3_XXS"
    cfg = _config(_rm(), name, 131072, _meta(name, file_size_mb=12599, block_count=40,
                                            architecture="qwen3next", supports_mtp=False))
    assert cfg["n_cpu_moe"] == 0
    assert cfg["n_gpu_layers"] == -1


def test_moe_cpu_layers_is_bounded_by_layers():
    assert _moe_cpu_layers(3357, 14077, 41) == 11
    assert _moe_cpu_layers(0, 14077, 41) == 0
    assert _moe_cpu_layers(10**9, 14077, 41) == 41
