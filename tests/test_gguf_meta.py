"""GGUF header reader used by init_db: scalar header fields without loading tokenizer."""

from __future__ import annotations

import struct

import pytest

from app.database import _read_gguf_meta


def _gguf_string(value: str) -> bytes:
    raw = value.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _kv(key: str, value_type: int, payload: bytes) -> bytes:
    return _gguf_string(key) + struct.pack("<I", value_type) + payload


def _tiny_gguf() -> bytes:
    entries = [
        _kv("general.architecture", 8, _gguf_string("qwen3")),
        _kv("qwen3.block_count", 4, struct.pack("<I", 40)),
        _kv("qwen3.expert_count", 4, struct.pack("<I", 128)),
        _kv("qwen3.context_length", 4, struct.pack("<I", 32768)),
        _kv("qwen3.attention.head_count_kv", 4, struct.pack("<I", 8)),
        _kv("qwen3.nextn_predict_layers", 4, struct.pack("<I", 1)),
        # The tokenizer array is huge in real files and must not be read.
        _kv("tokenizer.ggml.tokens", 9, struct.pack("<IQ", 8, 100000)),
    ]
    header = b"GGUF" + struct.pack("<IQQ", 3, 0, len(entries))
    return header + b"".join(entries)


@pytest.mark.unit
def test_read_gguf_meta_reads_header_fields_without_tokenizer(tmp_path):
    (tmp_path / "tiny.gguf").write_bytes(_tiny_gguf())

    meta = _read_gguf_meta("tiny.gguf", str(tmp_path))

    assert meta["block_count"] == 40
    assert meta["expert_count"] == 128
    assert meta["arch_max_ctx"] == 32768
    assert meta["head_count_kv"] == 8
    assert meta["supports_mtp"] is True
    assert meta["file_size_mb"] > 0


@pytest.mark.unit
def test_read_gguf_meta_missing_file_returns_empty(tmp_path):
    assert _read_gguf_meta("missing.gguf", str(tmp_path)) == {}
