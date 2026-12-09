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
