"""Unlimited-SVG client: padding, SVG extraction, safety and the tool wiring."""

import io

import pytest
from PIL import Image

from modules import svg_trace

pytestmark = pytest.mark.unit

SAFE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
    '<rect width="10" height="10" fill="#fff"/></svg>'
)


def _png(size=(100, 50), mode="RGB", color="red"):
    buffer = io.BytesIO()
    Image.new(mode, size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def test_the_image_is_padded_to_a_grey_square():
    prepared = svg_trace.prepare_image(_png())

    with Image.open(io.BytesIO(prepared)) as image:
        assert image.size == (2048, 2048)
        assert image.getpixel((5, 5)) == (127, 127, 127)


def test_a_transparent_picture_is_composited_onto_white():
    prepared = svg_trace.prepare_image(_png(mode="RGBA", color=(255, 0, 0, 0)))

    with Image.open(io.BytesIO(prepared)) as image:
        assert image.getpixel((1024, 1024)) == (255, 255, 255)


def test_the_svg_is_extracted_from_the_surrounding_text():
    assert svg_trace.extract_svg(f"here it is:\n{SAFE_SVG}\ndone") == SAFE_SVG


def test_a_script_inside_the_svg_is_refused():
    unsafe = '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'

    with pytest.raises(svg_trace.SvgTraceError):
        svg_trace.extract_svg(unsafe)


def test_an_incomplete_svg_is_refused():
    with pytest.raises(svg_trace.SvgTraceError):
        svg_trace.extract_svg("<svg><rect")


def test_the_tool_is_not_offered_without_the_sidecar(monkeypatch):
    from app import tools

    monkeypatch.setattr(svg_trace, "available", lambda force=False: False)
    names = [item["function"]["name"] for item in tools.get_tool_definitions("ru")]
    assert "image_to_svg" not in names


def test_the_tool_is_offered_when_the_sidecar_answers(monkeypatch):
    from app import tools

    monkeypatch.setattr(svg_trace, "available", lambda force=False: True)
    names = [item["function"]["name"] for item in tools.get_tool_definitions("ru")]
    assert "image_to_svg" in names


def _fake_db(row):
    import contextlib

    class _Cursor:
        def execute(self, *args, **kwargs):
            return None

        def fetchone(self):
            return row

    class _Conn:
        def cursor(self):
            return _Cursor()

    @contextlib.contextmanager
    def _ctx():
        yield _Conn()

    return _ctx


def test_the_image_attachment_is_read_from_the_message(monkeypatch):
    import json

    from app import database
    from app.tools import _message_image_attachment

    row = {
        "content": json.dumps(
            [
                {"type": "audio", "file_path": "u/a.webm", "file_type": "audio/webm"},
                {"type": "image", "file_path": "u/a.png", "file_name": "a.png", "file_type": "image/png"},
            ]
        ),
        "file_path": None,
        "file_data": None,
        "file_name": None,
        "file_type": None,
    }
    monkeypatch.setattr(database, "get_db", _fake_db(row))

    attachment = _message_image_attachment("session-1", 7)

    assert attachment["file_path"] == "u/a.png"
    assert attachment["file_name"] == "a.png"
    assert attachment["file_type"] == "image/png"


def test_a_message_without_an_image_has_no_attachment(monkeypatch):
    import json

    from app import database
    from app.tools import _message_image_attachment

    row = {"content": json.dumps([{"type": "audio", "file_type": "audio/webm"}]), "file_type": "audio/webm"}
    monkeypatch.setattr(database, "get_db", _fake_db(row))

    assert _message_image_attachment("session-1", 7) is None


def test_the_executor_stores_the_traced_svg(test_app, monkeypatch):
    import types

    from app import documents_write, tools

    monkeypatch.setattr(svg_trace, "available", lambda force=False: True)
    monkeypatch.setattr(tools, "_message_image_attachment", lambda session, message: {"file_name": "diagram.png", "file_type": "image/png"})
    monkeypatch.setattr(tools, "_attachment_bytes", lambda app, attachment: b"image")
    monkeypatch.setattr(svg_trace, "trace", lambda data, mime="image/png": SAFE_SVG)
    monkeypatch.setattr(
        documents_write,
        "write_document_file",
        lambda login, name, content="", fmt="md", **kw: types.SimpleNamespace(filename="diagram.svg"),
    )

    with test_app.app_context():
        result = tools._exec_image_to_svg(
            {
                "app": test_app,
                "lang": "en",
                "user_id": "alice",
                "current_session_id": "s1",
                "current_message_id": 7,
            }
        )

    assert "diagram.svg" in result
    assert not result.startswith("⚠️ ")


def test_the_executor_refuses_a_message_without_an_image(test_app, monkeypatch):
    from app import tools

    monkeypatch.setattr(svg_trace, "available", lambda force=False: True)
    monkeypatch.setattr(tools, "_message_image_attachment", lambda session, message: None)

    with test_app.app_context():
        result = tools._exec_image_to_svg(
            {"app": test_app, "lang": "en", "user_id": "alice", "current_session_id": "s1", "current_message_id": 7}
        )

    assert result.startswith("⚠️ ")


def test_a_drawing_stopped_at_the_closing_tag_is_closed_again(monkeypatch):
    """llama-server strips the stop sequence; the document must still be whole."""
    monkeypatch.setattr(svg_trace, "_url", lambda: "http://svg-trace:8010")
    monkeypatch.setattr(svg_trace, "prepare_image", lambda data, size=2048: data)

    class _Response:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_lines(self, decode_unicode=False):
            yield b'data: {"choices":[{"delta":{"content":"<svg xmlns=\\"http://www.w3.org/2000/svg\\"><rect width=\\"2\\" height=\\"2\\"/>"}}]}'
            yield b"data: [DONE]"

    captured = {}

    def _post(url, json=None, timeout=None, stream=False):
        captured["url"] = url
        captured["body"] = json
        captured["stream"] = stream
        return _Response()

    monkeypatch.setattr(svg_trace.requests, "post", _post)

    svg = svg_trace.trace(b"image")

    assert svg.endswith("</svg>")
    # The refactor that made the call stream dropped the path and every trace
    # answered 404 (measured 2026-12-10: a metro diagram request, no drawing).
    assert captured["url"] == "http://svg-trace:8010/v1/chat/completions"
    assert captured["body"]["stop"] == ["</svg>"]
    assert captured["stream"] is True


def test_a_photo_that_never_closes_is_stopped_by_the_deadline(monkeypatch):
    """A realistic picture generates paths forever; the deadline ends the read."""
    monkeypatch.setattr(svg_trace, "_url", lambda: "http://svg-trace:8010")
    monkeypatch.setattr(svg_trace, "prepare_image", lambda data, size=2048: data)
    monkeypatch.setattr(svg_trace, "setting", lambda key, default=None: -1 if key == "SVG_TRACE_DEADLINE_S" else default)

    class _Response:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_lines(self, decode_unicode=False):
            for _ in range(10):
                yield b'data: {"choices":[{"delta":{"content":"<path d=\\"M0 0\\"/>"}}]}'
            yield b"data: [DONE]"

    monkeypatch.setattr(svg_trace.requests, "post", lambda *a, **k: _Response())

    with pytest.raises(svg_trace.SvgTraceError) as excinfo:
        svg_trace.trace(b"photo")

    assert str(excinfo.value) == "too_complex"


def test_a_cyrillic_label_survives_the_event_stream(monkeypatch):
    """SSE has no charset: decoded as latin-1, a station name became mojibake."""
    monkeypatch.setattr(svg_trace, "_url", lambda: "http://svg-trace:8010")
    monkeypatch.setattr(svg_trace, "prepare_image", lambda data, size=2048: data)

    class _Response:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_lines(self, decode_unicode=False):
            payload = (
                b'data: {"choices":[{"delta":{"content":"<svg xmlns=\\"http://www.w3.org/2000/svg\\">'
                + "<text>Стрелёв</text></svg>".encode()
                + b'"}}]}'
            )
            yield payload
            yield b"data: [DONE]"

    monkeypatch.setattr(svg_trace.requests, "post", lambda *a, **k: _Response())

    svg = svg_trace.trace(b"image")

    assert "Стрелёв" in svg
