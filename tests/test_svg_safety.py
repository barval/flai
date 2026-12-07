"""The SVG validator refuses executable content and malformed documents.

The preview is served as an image with a sandbox CSP, but a stored file can also be
downloaded and opened on its own; these checks are what makes that safe.
"""

import pytest

from app.svg_safety import SvgValidationError, validate_svg

pytestmark = pytest.mark.unit

VALID_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" width="20" height="20">
  <title>Pulse</title>
  <desc>A red square with a gradient and a CSS animation.</desc>
  <defs>
    <linearGradient id="g"><stop offset="0" stop-color="#fff"/></linearGradient>
    <marker id="arrow"><path d="M0 0L4 2L0 4Z"/></marker>
  </defs>
  <style>
    @keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: .4; } }
    .pulse { animation: pulse 2s ease-in-out infinite; }
  </style>
  <rect class="pulse" width="20" height="20" fill="url(#g)"/>
  <path d="M0 0L10 10" marker-end="url(#arrow)"/>
  <text x="2" y="12" font-family="system-ui">Привет</text>
</svg>"""


def test_a_self_contained_svg_passes():
    validate_svg(VALID_SVG)


def test_an_internal_reference_passes():
    validate_svg('<svg xmlns="http://www.w3.org/2000/svg"><use href="#icon"/></svg>')
    validate_svg('<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:url(#g)"/></svg>')
    validate_svg('<svg xmlns="http://www.w3.org/2000/svg"><rect fill="url( #g )"/></svg>')


@pytest.mark.parametrize(
    ("document", "code"),
    [
        ("<svg><rect></svg>", "svg_invalid"),
        ("<div/>", "svg_invalid"),
        ("<svg><script>alert(1)</script></svg>", "svg_unsafe"),
        ("<svg><SCRIPT>alert(1)</SCRIPT></svg>", "svg_unsafe"),
        ('<svg><rect onload="alert(1)"/></svg>', "svg_unsafe"),
        ('<svg><image href="https://example.test/x.png"/></svg>', "svg_unsafe"),
        ('<svg><image xlink:href="https://example.test/x.png" xmlns:xlink="http://www.w3.org/1999/xlink"/></svg>', "svg_unsafe"),
        ('<svg><rect href="javascript:alert(1)"/></svg>', "svg_unsafe"),
        ('<svg><rect fill="url(https://example.test/x.svg#g)"/></svg>', "svg_unsafe"),
        ("<svg><style>@import url(https://example.test/x.css);</style></svg>", "svg_unsafe"),
        ("<svg><style>@font-face{font-family:x;src:url(https://example.test/x.woff)}</style></svg>", "svg_unsafe"),
        ('<svg><style>rect{background:image-set("//example.test/x.png" 1x)}</style></svg>', "svg_unsafe"),
        ('<svg><rect style="background:url(//example.test/x.png)"/></svg>', "svg_unsafe"),
        ("<svg><foreignObject><div/></foreignObject></svg>", "svg_unsafe"),
        ('<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd"><svg/>', "svg_unsafe"),
        ('<!ENTITY x "y"><svg/>', "svg_unsafe"),
        ('<?xml-stylesheet href="https://example.test/x.css"?><svg/>', "svg_unsafe"),
        ('<svg><animate attributeName="href" to="javascript:alert(1)"/></svg>', "svg_smil"),
        ('<svg><set attributeName="onload" to="alert(1)"/></svg>', "svg_smil"),
    ],
)
def test_executable_or_external_content_is_refused(document, code):
    with pytest.raises(SvgValidationError) as exc:
        validate_svg(document)
    assert exc.value.code == code


def test_smil_animation_is_refused_with_a_code_a_model_can_act_on():
    """2026-11-27: `<animate>` came back as a bare "unsafe", the model answered
    that animated SVG is impossible, and the drawing never became a document."""
    with pytest.raises(SvgValidationError) as error:
        validate_svg('<svg xmlns="http://www.w3.org/2000/svg"><circle r="4"><animate attributeName="r" values="4;8;4" dur="2s"/></circle></svg>')

    assert error.value.code == "svg_smil"
    assert "animate" in error.value.detail


def test_css_animation_is_still_accepted():
    """The alternative the refusal points at must actually work."""
    validate_svg(
        '<svg xmlns="http://www.w3.org/2000/svg"><style>@keyframes spin { to { transform: rotate(360deg); } }'
        ' .s { animation: spin 2s linear infinite; }</style><circle class="s" r="4"/></svg>'
    )


class TestAllowlist:
    """A drawing is accepted by listing what it may contain, not by listing what it may not."""

    def test_an_unknown_element_is_refused(self):
        with pytest.raises(SvgValidationError) as exc:
            validate_svg('<svg xmlns="http://www.w3.org/2000/svg"><blink/></svg>')
        assert exc.value.code == "svg_element"
        assert "blink" in str(exc.value)

    def test_an_unknown_attribute_is_refused(self):
        with pytest.raises(SvgValidationError) as exc:
            validate_svg('<svg xmlns="http://www.w3.org/2000/svg"><rect formaction="/x"/></svg>')
        assert exc.value.code == "svg_attribute"
        assert "formaction" in str(exc.value)

    def test_an_unknown_css_property_is_refused(self):
        with pytest.raises(SvgValidationError) as exc:
            validate_svg('<svg xmlns="http://www.w3.org/2000/svg"><rect style="background-image:url(#a)"/></svg>')
        assert exc.value.code == "svg_css"
        assert "background-image" in str(exc.value)

    def test_the_font_shorthand_is_accepted(self):
        """`font:700 15px sans-serif` is what a model writes for a heading.

        Measured 2026-12-05: refusing it made the model repeat the same write
        until the loop guard stopped it, and the answer then invented an 8 KB
        limit that does not exist.
        """
        style = "<style>.h{font:700 15px sans-serif;fill:#fff}</style>"
        assert validate_svg(f'<svg xmlns="http://www.w3.org/2000/svg">{style}</svg>') is None

    def test_an_unknown_at_rule_is_refused(self):
        style = "<style>@font-face{font-family:x;src:local(y)}</style>"
        with pytest.raises(SvgValidationError):
            validate_svg(f'<svg xmlns="http://www.w3.org/2000/svg">{style}</svg>')

    def test_keyframes_and_geometry_properties_are_accepted(self):
        style = (
            "<style>"
            ".box { rx: 8; ry: 8; transform-box: fill-box; }"
            "@keyframes pulse { 0% { opacity: 1 } 50% { opacity: .4 } }"
            "rect:hover { fill: #f59e0b; cursor: pointer; }"
            "</style>"
        )
        validate_svg(f'<svg xmlns="http://www.w3.org/2000/svg">{style}<rect class="box"/></svg>')

    def test_a_selector_is_not_mistaken_for_a_property(self):
        style = "<style>rect:hover { fill: red }</style>"
        validate_svg(f'<svg xmlns="http://www.w3.org/2000/svg">{style}<rect/></svg>')
