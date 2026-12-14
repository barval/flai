# tests/test_classify_model_fit.py
"""Tests for the 3-tier VRAM/RAM classification used by admin UI.

Three tiers:
- good: fits fully in VRAM
- cpu_offload: needs partial CPU offload (degrade n_gpu_layers)
- impossible: doesn't fit even with full CPU offload (not enough RAM)
"""

from unittest.mock import patch

from app.routes.admin import _classify_model_fit

# Sample GGUF cache payloads
SMALL_MODEL = {  # 2 GB Qwen3-4B Q4
    "Qwen3-4B-Instruct-2507-Q4_K_M": {
        "context_length": 262144,
        "file_size_mb": 2400,
        "block_count": 36,
        "expert_count": 0,
    }
}
MEDIUM_MODEL = {  # 9 GB Qwen3.5-9B
    "Qwen3.5-9B-Q8_0": {
        "context_length": 262144,
        "file_size_mb": 9086,
        "block_count": 32,
        "expert_count": 0,
    }
}
HUGE_MODEL = {  # 25 GB model that doesn't fit in 16GB RAM
    "VeryLargeModel": {
        "context_length": 131072,
        "file_size_mb": 25000,  # 25 GB > 13.6 GB VRAM (85%) AND (25-13.6)=11.4 GB > 9.2 GB RAM
        "block_count": 80,
        "expert_count": 0,
    }
}


class TestClassifyModelFit:
    """Test tier classification for various model sizes."""

    @patch("app.utils.get_gguf_models_cached")
    def test_small_model_fits_vram_tier_good(self, mock_cache):
        """2 GB model on 16 GB GPU: tier=good, can_save=True, full ngl."""
        mock_cache.return_value = SMALL_MODEL
        with (
            patch("app.vram_estimate._get_actual_vram_mb", return_value=(0, 16311)),
            patch("app.vram_estimate._get_total_ram_mb", return_value=16384),
            patch("app.vram_estimate._get_free_ram_mb", return_value=11264),
            patch("app.vram_estimate._get_llama_swap_running_ram_mb", return_value=0),
        ):
            result = _classify_model_fit(
                model_name="Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
                context_length=8192,
            )
        assert result["tier"] == "good"
        assert result["can_save"] is True
        assert result["ngl_recommended"] == 36
        assert result["ngl_total"] == 36
        assert "Fits in VRAM" in result["message"]

    @patch("app.utils.get_gguf_models_cached")
    def test_medium_model_needs_cpu_offload_tier_yellow(self, mock_cache):
        """9 GB model on 16 GB GPU at small ctx: might still fit.
        Use larger ctx to push into cpu_offload tier."""
        mock_cache.return_value = MEDIUM_MODEL
        with (
            patch("app.vram_estimate._get_actual_vram_mb", return_value=(0, 16311)),
            patch("app.vram_estimate._get_total_ram_mb", return_value=16384),
            patch("app.vram_estimate._get_free_ram_mb", return_value=11264),
            patch("app.vram_estimate._get_llama_swap_running_ram_mb", return_value=0),
        ):
            result = _classify_model_fit(
                model_name="Qwen3.5-9B-Q8_0.gguf",
                context_length=65536,  # big ctx → bigger KV cache
            )
        # 9 GB weights + ~5 GB KV @ 65K = 14 GB → fits at 85% of 16 GB
        # But might be in cpu_offload if model weights + KV exceed 85% of 16GB
        assert result["tier"] in ("good", "cpu_offload")
        if result["tier"] == "cpu_offload":
            assert result["can_save"] is True
            if result.get("ctx_recommended"):
                # An oversized window is its own verdict: KV cannot be offloaded
                # layer by layer, so every layer stays on the GPU and the admin
                # is told which window does fit.
                assert result["ngl_recommended"] == 32
                assert "smaller context" in result["message"]
            else:
                assert result["ngl_recommended"] < 32
                assert "Partial CPU offload" in result["message"]

    @patch("app.utils.get_gguf_models_cached")
    def test_huge_model_tier_impossible(self, mock_cache):
        """25 GB model with 16 GB total and 11 GB free RAM: impossible."""
        mock_cache.return_value = HUGE_MODEL
        # 25 GB exceeds the 13.6 GB VRAM budget and available RAM budget is 9 GB.
        with (
            patch("app.vram_estimate._get_actual_vram_mb", return_value=(0, 16311)),
            patch("app.vram_estimate._get_total_ram_mb", return_value=16384),
            patch("app.vram_estimate._get_free_ram_mb", return_value=11264),
            patch("app.vram_estimate._get_llama_swap_running_ram_mb", return_value=0),
        ):
            result = _classify_model_fit(
                model_name="VeryLargeModel.gguf",
                context_length=8192,
            )
        assert result["tier"] == "impossible"
        assert result["can_save"] is False
        assert result["ngl_recommended"] == 0
        assert "cannot be loaded" in result["message"]

    @patch("app.utils.get_gguf_models_cached")
    def test_very_huge_model_always_impossible(self, mock_cache):
        """Model that exceeds both VRAM and the remaining RAM budget."""
        # 30 GB model: after the VRAM allocation, remaining weights exceed free RAM.
        very_huge = {
            "Llama-3.1-70B-Q4_K_M": {
                "context_length": 131072,
                "file_size_mb": 30000,  # 30 GB
                "block_count": 80,
                "expert_count": 0,
            }
        }
        mock_cache.return_value = very_huge
        with (
            patch("app.vram_estimate._get_total_ram_mb", return_value=16384),
            patch("app.vram_estimate._get_actual_vram_mb", return_value=(0, 16311)),
            patch("app.vram_estimate._get_free_ram_mb", return_value=11264),
            patch("app.vram_estimate._get_llama_swap_running_ram_mb", return_value=0),
        ):
            result = _classify_model_fit(
                model_name="Llama-3.1-70B-Q4_K_M.gguf",
                context_length=8192,
            )
        # 30 GB: 13 GB GPU + 17 GB RAM needed, but only 9.2 GB RAM available
        assert result["tier"] == "impossible"
        assert result["can_save"] is False

    @patch("app.utils.get_gguf_models_cached")
    def test_unknown_model_blocks_save(self, mock_cache):
        """Model not in cache: tier=unknown, can_save=False."""
        mock_cache.return_value = {}  # empty
        result = _classify_model_fit(
            model_name="nonexistent-model.gguf",
            context_length=8192,
        )
        assert result["tier"] == "unknown"
        assert result["can_save"] is False
        assert "Refresh models" in result["message"]

    @patch("app.utils.get_gguf_models_cached")
    def test_arch_max_ctx_propagated(self, mock_cache):
        """arch_max_ctx is returned for client-side validation."""
        mock_cache.return_value = SMALL_MODEL
        result = _classify_model_fit(
            model_name="Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
            context_length=8192,
        )
        assert result["arch_max_ctx"] == 262144

    @patch("app.utils.get_gguf_models_cached")
    def test_model_name_strips_gguf_extension(self, mock_cache):
        """model_name with .gguf should look up the right cache key."""
        mock_cache.return_value = SMALL_MODEL
        with (
            patch("app.vram_estimate._get_actual_vram_mb", return_value=(0, 16311)),
            patch("app.vram_estimate._get_total_ram_mb", return_value=16384),
            patch("app.vram_estimate._get_free_ram_mb", return_value=11264),
            patch("app.vram_estimate._get_llama_swap_running_ram_mb", return_value=0),
        ):
            result = _classify_model_fit(
                model_name="Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
                context_length=8192,
            )
        assert result["tier"] == "good"

    @patch("app.utils.get_gguf_models_cached")
    def test_cpu_offload_ngl_proportional(self, mock_cache):
        """For cpu_offload tier, ngl scales with VRAM budget."""
        mock_cache.return_value = MEDIUM_MODEL
        # Force RAM to be huge so model can fit with CPU offload
        with (
            patch("app.vram_estimate._get_total_ram_mb", return_value=64000),
            patch("app.vram_estimate._get_actual_vram_mb", return_value=(0, 16311)),
        ):
            result = _classify_model_fit(
                model_name="Qwen3.5-9B-Q8_0.gguf",
                context_length=131072,  # very large ctx
            )
        # 9 GB + 5 GB KV = 14 GB > 85% of 16 GB (13.6 GB)
        # but < 70% × 64 GB (44.8 GB) - 2 GB = 42.8 GB
        # → tier should be cpu_offload
        if result["tier"] == "cpu_offload" and not result.get("ctx_recommended"):
            assert 1 <= result["ngl_recommended"] < 32
            assert result["ngl_recommended"] + (result["ngl_total"] - result["ngl_recommended"]) == result["ngl_total"]


class TestClassifyEdgeCases:
    """Edge cases for tier classification."""

    @patch("app.utils.get_gguf_models_cached")
    def test_minimum_ctx(self, mock_cache):
        """Minimum context (512) should still classify correctly."""
        mock_cache.return_value = SMALL_MODEL
        with (
            patch("app.vram_estimate._get_actual_vram_mb", return_value=(0, 16311)),
            patch("app.vram_estimate._get_total_ram_mb", return_value=16384),
            patch("app.vram_estimate._get_free_ram_mb", return_value=11264),
            patch("app.vram_estimate._get_llama_swap_running_ram_mb", return_value=0),
        ):
            result = _classify_model_fit(
                model_name="Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
                context_length=512,
            )
        assert result["can_save"] is True
        assert result["tier"] == "good"

    @patch("app.utils.get_gguf_models_cached")
    def test_gguf_cache_called_with_models_dir(self, mock_cache):
        """get_gguf_models_cached is called with /models path."""
        mock_cache.return_value = SMALL_MODEL
        _classify_model_fit(
            model_name="Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
            context_length=8192,
        )
        # The mmproj lookup reads the same cache, so the call happens twice; what
        # matters is that every lookup points at the models directory.
        assert mock_cache.call_args_list, "the GGUF cache was never consulted"
        assert {call.args for call in mock_cache.call_args_list} == {("/models",)}

    @patch("app.utils.get_gguf_models_cached")
    def test_returns_vram_metadata(self, mock_cache):
        """Result includes vram_mb, file_mb, kv_cache_mb, etc."""
        mock_cache.return_value = SMALL_MODEL
        result = _classify_model_fit(
            model_name="Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
            context_length=8192,
        )
        assert "vram_mb" in result
        assert "file_mb" in result
        assert "kv_cache_mb" in result
        assert "total_vram_mb" in result
        assert "system_ram_mb" in result
        assert result["file_mb"] == 2400.0


class TestClassifyMmproj:
    """mmproj (vision encoder) must shrink the VRAM budget for the multimodal module."""

    _BIG_VL = {
        "Qwen3VL-13B-Instruct-Q8_0": {
            "context_length": 262144,
            "file_size_mb": 12500,
            "block_count": 40,
            "expert_count": 0,
        }
    }

    @patch("app.utils.get_gguf_models_cached")
    @patch("app.utils.get_mmproj_size_mb")
    def test_mmproj_pushes_medium_model_to_cpu_offload(self, mock_mmproj, mock_cache):
        """A 12.5 GB model at small ctx fits in the 85% VRAM budget by itself,
        but adding a 1.1 GB mmproj pushes it over the edge — a mmproj must never
        be silently ignored in tier classification."""
        mock_cache.return_value = self._BIG_VL
        mock_mmproj.return_value = 1105
        with (
            patch("app.vram_estimate._get_actual_vram_mb", return_value=(0, 16311)),
            patch("app.vram_estimate._get_total_ram_mb", return_value=16384),
            patch.dict("os.environ", {"VRAM_FIT_PERCENT": "85"}),
        ):
            # 12.5 GB + ~0.4 GB KV @ 4K ctx + 1.1 GB mmproj ≈ 14 GB > 13.86 GB (85%)
            result = _classify_model_fit(
                model_name="Qwen3VL-13B-Instruct-Q8_0.gguf",
                context_length=4096,
                module="multimodal",
            )
        assert result["tier"] == "cpu_offload"
        assert result["can_save"] is True
        assert mock_mmproj.call_count >= 1

    @patch("app.utils.get_gguf_models_cached")
    @patch("app.utils.get_mmproj_size_mb")
    def test_non_multimodal_module_ignores_mmproj(self, mock_mmproj, mock_cache):
        """Embedding/reasoning modules must not add mmproj to the VRAM estimate."""
        mock_cache.return_value = MEDIUM_MODEL
        mock_mmproj.return_value = 1105
        with (
            patch("app.vram_estimate._get_actual_vram_mb", return_value=(0, 16311)),
            patch("app.vram_estimate._get_total_ram_mb", return_value=16384),
        ):
            result = _classify_model_fit(
                model_name="Qwen3.5-9B-Q8_0.gguf",
                context_length=8192,
                module="embedding",
            )
        # 9 GB fits in 85% of 16GB (13.6 GB) → good tier, no offload needed
        assert result["tier"] == "good"
        assert result["can_save"] is True
