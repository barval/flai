# tests/test_nul_safety.py
"""A NUL byte from retrieved text must never reach PostgreSQL.

Measured 2026-11-29 (G03): a task `rag` step retrieved 36 chunks, then three
attempts died inside `_end_step` with
``psycopg2 ValueError: A string literal cannot contain NUL (0x00)``, because one
EPUB chunk in Qdrant carried 86 NUL bytes. PostgreSQL cannot store U+0000 in
``text`` or in a JSONB string, and the step ended with no reason at all.
"""

import json

import pytest

from app.utils import strip_nul

pytestmark = pytest.mark.unit


def test_strip_nul_removes_every_nul_recursively():
    assert strip_nul("a\x00b") == "ab"
    assert strip_nul({"text": "chunk\x00text", "n": 1}) == {"text": "chunktext", "n": 1}
    assert strip_nul(["a\x00", 2, None]) == ["a", 2, None]
    assert strip_nul(5) is not None
    assert strip_nul(5) == 5


def test_task_store_text_value_is_sanitised():
    from app.tasks.store import _prepare_value

    assert _prepare_value("result", "a\x00b") == "ab"
    assert _prepare_value("last_error", "⚠️ chunk\x00text") == "⚠️ chunktext"


def test_task_store_jsonb_value_never_holds_a_nul_escape():
    from app.tasks.store import _prepare_value

    packed = _prepare_value("extra", {"text": "chunk\x00text", "nested": ["a\x00"]})

    assert "\x00" not in packed
    assert "\\u0000" not in packed
    assert json.loads(packed) == {"text": "chunktext", "nested": ["a"]}
