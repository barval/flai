# tests/test_image_svg_marker.py
"""An attached picture asked into SVG is traced, not re-rendered as a raster."""

import base64
import logging
import types
from pathlib import Path

import pytest

from app import documents_write
from app.queue import RedisRequestQueue
from modules import svg_trace

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


class _Base:
    def _(self, key, lang=None, **kwargs):
        return key.format(**kwargs) if kwargs else key


class _Queue:
    logger = logging.getLogger("test-image-svg")
    app = types.SimpleNamespace(modules={"base": _Base()})


def test_the_classifier_has_a_fifth_vector_variant_in_both_languages():
    ru = _read("prompts/ru/image_text.template")
    en = _read("prompts/en/image_text.template")
    assert "[-SVG-TRACE-]" in ru and "[-SVG-TRACE-]" in en
    assert "из пяти вариантов" in ru
    assert "TRACE it into SVG" in en
    assert "Создай SVG по картинке" in ru
    assert "Create an SVG from this picture" in en


def test_both_image_paths_honour_the_marker():
    queue = _read("app/queue.py")
    assert "def _trace_image_to_svg_document(" in queue
    assert queue.count('startswith("[-SVG-TRACE-]")') == 1
    assert 'svg_marker = "[-SVG-TRACE-]"' in queue
    assert "if svg_marker in buffer:" in queue
    assert 'extra={"model_type": "svg"}' in queue


def test_the_tracer_stores_a_document(monkeypatch):
    written = types.SimpleNamespace(filename="diagram.svg")
    monkeypatch.setattr(svg_trace, "available", lambda force=False: True)
    monkeypatch.setattr(svg_trace, "trace", lambda data, mime="image/png": "<svg></svg>")
    monkeypatch.setattr(documents_write, "write_document_file", lambda *a, **k: written)

    message, document = RedisRequestQueue._trace_image_to_svg_document(
        _Queue(),
        base64.b64encode(b"image").decode(),
        "image/png",
        "diagram.png",
        "alice",
        "ru",
    )

    assert document is written
    assert "diagram.svg" in message
    assert not message.startswith("⚠️ ")


def test_a_missing_sidecar_is_a_localized_refusal(monkeypatch):
    monkeypatch.setattr(svg_trace, "available", lambda force=False: False)

    message, document = RedisRequestQueue._trace_image_to_svg_document(
        _Queue(), base64.b64encode(b"image").decode(), "image/png", "diagram.png", "alice", "ru"
    )

    assert document is None
    assert message.startswith("⚠️ ")
    assert "Image tracing is not available right now." in message
