# tests/test_svg_vector.py
"""vtracer turns a photo into SVG in one call, with no model."""

import io

import pytest
from PIL import Image, ImageDraw

from modules import svg_vector

pytestmark = pytest.mark.unit


def _picture() -> bytes:
    image = Image.new("RGB", (240, 200), "white")
    draw = ImageDraw.Draw(image)
    draw.ellipse([40, 30, 200, 170], fill="#c0392b")
    draw.rectangle([90, 80, 150, 120], fill="#2ecc71")
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def test_the_library_is_available():
    assert svg_vector.available() is True


def test_a_picture_becomes_svg_without_the_xml_prolog():
    svg = svg_vector.vectorize_prepared(_picture())

    assert svg.startswith("<svg")
    assert svg.rstrip().endswith("</svg>")
    assert "<?xml" not in svg
    assert "Generator:" not in svg


def test_an_empty_payload_is_refused():
    with pytest.raises(svg_vector.SvgVectorError) as excinfo:
        svg_vector.vectorize(b"")

    assert excinfo.value.code == "no_image"


def test_a_large_picture_is_capped_before_tracing():
    big = Image.new("RGB", (3000, 2000), "white")
    out = io.BytesIO()
    big.save(out, format="PNG")

    svg = svg_vector.vectorize_prepared(out.getvalue())

    assert svg.startswith("<svg")


def test_a_textured_picture_stays_below_the_chat_limit():
    """A message is one row and the chat renders an SVG only under 700 000 chars."""
    import random

    image = Image.new("RGB", (300, 300))
    pixels = image.load()
    for y in range(300):
        for x in range(300):
            pixels[x, y] = (random.randint(0, 255), random.randint(0, 255), random.randint(0, 255))
    out = io.BytesIO()
    image.save(out, format="PNG")

    svg = svg_vector.vectorize_prepared(out.getvalue())

    assert len(svg) <= 220_000


def test_the_ladder_trades_curves_for_resolution():
    """Spline at full size cost over a million characters; polygons fit the cap."""
    assert {attempt[4] for attempt in svg_vector._ATTEMPTS} == {"polygon"}
    assert svg_vector._ATTEMPTS[0][0] == 1200
    assert svg_vector._ATTEMPTS[0][1] == 32
    assert svg_vector._ATTEMPTS[0][2] == 4, "the raised limit buys small speckles"
    assert svg_vector._ATTEMPTS[0][5] == 650_000
    assert [attempt[0] for attempt in svg_vector._ATTEMPTS] == [1200, 900, 700]
