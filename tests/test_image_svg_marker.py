# tests/test_image_svg_marker.py
"""An attached picture asked into SVG is traced or vectorized, not re-rendered."""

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


def test_the_classifier_has_the_four_svg_variants_in_both_languages():
    ru = _read("prompts/ru/image_text.template")
    en = _read("prompts/en/image_text.template")
    for marker in ("[-SVG-TRACE-]", "[-SVG-SAVE-]", "[-SVG-VECTOR-]", "[-SVG-VECTOR-SAVE-]"):
        assert marker in ru, marker
        assert marker in en, marker
    assert "фотография" in ru
    assert "photograph" in en


def test_the_queue_handles_all_four_markers_and_two_engines():
    queue = _read("app/queue.py")
    assert '_SVG_MARKERS = ("[-SVG-TRACE-]", "[-SVG-SAVE-]", "[-SVG-VECTOR-]", "[-SVG-VECTOR-SAVE-]")' in queue
    assert "def _answer_image_svg(" in queue
    assert "def _vectorize_image(" in queue
    assert "if \"VECTOR\" in marker:" in queue
    assert "self._trace_image_to_svg(" in queue
    assert "self._vectorize_image(" in queue
    assert "if any(m in buffer for m in self._SVG_MARKERS):" in queue


def test_the_tracer_returns_the_markup(monkeypatch):
    monkeypatch.setattr(svg_trace, "available", lambda force=False: True)
    monkeypatch.setattr(svg_trace, "trace", lambda data, mime="image/png": "<svg></svg>")

    svg, error = RedisRequestQueue._trace_image_to_svg(
        _Queue(), base64.b64encode(b"image").decode(), "image/png", "ru"
    )

    assert svg == "<svg></svg>"
    assert error is None


def test_a_missing_sidecar_is_a_localized_refusal(monkeypatch):
    monkeypatch.setattr(svg_trace, "available", lambda force=False: False)

    svg, error = RedisRequestQueue._trace_image_to_svg(
        _Queue(), base64.b64encode(b"image").decode(), "image/png", "ru"
    )

    assert svg is None
    assert error.startswith("⚠️ ")
    assert "Image tracing is not available right now." in error


def test_the_vector_engine_returns_the_markup(monkeypatch):
    from modules import svg_vector

    monkeypatch.setattr(svg_vector, "available", lambda: True)
    monkeypatch.setattr(svg_vector, "vectorize_prepared", lambda data: "<svg></svg>")

    svg, error = RedisRequestQueue._vectorize_image(
        _Queue(), base64.b64encode(b"image").decode(), "ru"
    )

    assert svg == "<svg></svg>"
    assert error is None


def test_the_save_variant_stores_a_document(monkeypatch):
    written = types.SimpleNamespace(filename="apple.svg")
    monkeypatch.setattr(documents_write, "write_document_file", lambda *a, **k: written)

    message, document = RedisRequestQueue._store_svg_document(
        _Queue(), "<svg></svg>", "apple.png", "alice", "ru"
    )

    assert document is written
    assert "apple.svg" in message


def test_the_tracer_stops_at_the_closing_tag():
    assert '        "stop": ["</svg>"],' in _read("modules/svg_trace.py")
