"""Directory model resolution must pick the model shard, never the projector."""

import logging
from unittest.mock import patch

from app.llama_swap_config import LlamaSwapConfigGenerator


def _generator():
    gen = object.__new__(LlamaSwapConfigGenerator)
    gen.logger = logging.getLogger("test")
    return gen


def test_directory_with_projector_picks_the_first_shard(tmp_path):
    name = "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS"
    folder = tmp_path / name
    folder.mkdir()
    (folder / f"{name}-00001-of-00002.gguf").write_bytes(b"a")
    (folder / f"{name}-00002-of-00002.gguf").write_bytes(b"b")
    (folder / "mmproj-Qwen4-35B-A3B-BF16.gguf").write_bytes(b"c")

    with (
        patch("app.llama_swap_config.MODELS_DIR", str(tmp_path)),
        patch("app.llama_swap_config.get_model_config", return_value={"model_name": name}),
    ):
        path = _generator().get_model_path("universal", name)

    assert path.endswith(f"{name}-00001-of-00002.gguf")


def test_projector_is_not_used_when_it_sorts_first(tmp_path):
    name = "Mini"
    folder = tmp_path / name
    folder.mkdir()
    (folder / "mmproj-Mini-F16.gguf").write_bytes(b"c")
    (folder / f"{name}.gguf").write_bytes(b"a")

    with (
        patch("app.llama_swap_config.MODELS_DIR", str(tmp_path)),
        patch("app.llama_swap_config.get_model_config", return_value={"model_name": name}),
    ):
        path = _generator().get_model_path("universal", name)

    assert path.endswith(f"{name}.gguf")
