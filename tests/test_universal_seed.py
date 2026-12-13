"""The default model and window per hardware tier.

Measured 2026-12-12: IQ3_XXS holds 15 005 MiB of a 16 311 MiB card at 131 072
tokens, Q2_K_XL holds 24 576 on 12 GB with a small CPU offload, and the 32 GB
CPU laptop reports 31 455 MB of usable RAM (so the "32 GB" line is 30 000).
"""

from __future__ import annotations

import pytest

from app import database
from app.database import _legacy_universal_ctx, _universal_ctx_goal, _universal_seed_model

pytestmark = pytest.mark.unit


def _seed_for(vram_mb: int, monkeypatch, ram_mb: int = 32768) -> str | None:
    monkeypatch.setattr(database, "_gpu_total_vram_mb", lambda: vram_mb)
    monkeypatch.setattr(database, "_total_ram_mb", lambda: ram_mb)
    monkeypatch.setattr(
        database, "_find_gguf_file", lambda name: name if name else None
    )
    monkeypatch.setattr(
        "app.universal_mode.find_mmproj", lambda path, name=None: "/models/mmproj.gguf"
    )
    return _universal_seed_model(False)


def _cpu_seed_for(ram_mb: int, monkeypatch) -> str | None:
    monkeypatch.setattr(database, "_total_ram_mb", lambda: ram_mb)
    monkeypatch.setattr(
        database, "_find_gguf_file", lambda name: name if name else None
    )
    monkeypatch.setattr(
        "app.universal_mode.find_mmproj", lambda path, name=None: "/models/mmproj.gguf"
    )
    return _universal_seed_model(True)


class TestSeedModel:
    def test_24gb_with_32gb_ram_gets_qwen4(self, monkeypatch):
        """Qwen4 at 256K fits a 24 GB card with every layer on the GPU."""
        assert _seed_for(24564, monkeypatch) == "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS"

    def test_16gb_with_32gb_ram_gets_qwen4(self, monkeypatch):
        """The live reference: 12 expert layers in RAM, 102.5 t/s at 128K."""
        assert _seed_for(16311, monkeypatch) == "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS"

    def test_a_gpu_host_with_24gb_ram_keeps_qwen36(self, monkeypatch):
        """Qwen4 needs its 10.7 GiB table resident; below 32 GB the tier holds."""
        assert _seed_for(16311, monkeypatch, ram_mb=24000) == "Qwen3.6-35B-A3B-UD-IQ3_XXS"
        assert _seed_for(24564, monkeypatch, ram_mb=24000) == "Qwen3.6-35B-A3B-UD-Q4_K_M"

    def test_12gb_gets_q2_with_offload(self, monkeypatch):
        assert _seed_for(12288, monkeypatch) == "Qwen3.6-35B-A3B-UD-Q2_K_XL"

    def test_8gb_keeps_the_pair(self, monkeypatch):
        assert _seed_for(8192, monkeypatch) is None

    def test_cpu_above_15gb_gets_q2(self, monkeypatch):
        assert _cpu_seed_for(31455, monkeypatch) == "Qwen3.6-35B-A3B-UD-Q2_K_XL"
        assert _cpu_seed_for(15500, monkeypatch) == "Qwen3.6-35B-A3B-UD-Q2_K_XL"

    def test_cpu_below_15gb_keeps_the_pair(self, monkeypatch):
        assert _cpu_seed_for(8192, monkeypatch) is None

    def test_a_missing_projector_falls_back_to_the_pair(self, monkeypatch):
        monkeypatch.setattr(database, "_gpu_total_vram_mb", lambda: 16311)
        monkeypatch.setattr(database, "_find_gguf_file", lambda name: name)
        monkeypatch.setattr(
            "app.universal_mode.find_mmproj", lambda path, name=None: None
        )
        assert _universal_seed_model(False) is None


class TestContextGoal:
    def test_qwen4_gets_256k_on_24gb_and_128k_on_16gb(self):
        assert _universal_ctx_goal(False, 24564, 32768, "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS") == 262144
        assert _universal_ctx_goal(False, 16311, 32768, "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS") == 131072

    def test_qwen36_keeps_128k_on_both(self):
        assert _universal_ctx_goal(False, 16311, 32768, "Qwen3.6-35B-A3B-UD-IQ3_XXS") == 131072
        assert _universal_ctx_goal(False, 24564, 32768, "Qwen3.6-35B-A3B-UD-Q4_K_M") == 131072

    def test_12gb_gets_24k(self):
        assert _universal_ctx_goal(False, 12288, 32768) == 24576

    def test_8gb_gets_the_fallback(self):
        assert _universal_ctx_goal(False, 8192, 16384) == 16384

    def test_cpu_window_follows_ram(self):
        assert _universal_ctx_goal(True, 0, 31455) == 32768
        assert _universal_ctx_goal(True, 0, 24000) == 16384
        assert _universal_ctx_goal(True, 0, 15500) == 8192
        assert _universal_ctx_goal(True, 0, 8192) == 8192


def test_the_migration_only_raises_the_old_default():
    """A window the user chose (65 535) must survive an upgrade."""
    assert _legacy_universal_ctx(16311) == 24576
    assert _legacy_universal_ctx(24564) == 32768
    assert _legacy_universal_ctx(12288) == 16384
    assert _legacy_universal_ctx(16311) != 65535
