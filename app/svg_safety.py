"""Validation for SVG documents written by the assistant.

SVG is executable content: a script inside a file opened at the application's origin
would run with the reader's session. The preview is served as an image and carries a
sandbox CSP, but the stored file must also be safe to download and open elsewhere.

The checks are deliberately conservative: a drawing that needs a remote font, a remote
image or an embedded script is not something this product should store.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

# Animation is CSS-only. SMIL can retarget attributes such as href at runtime, and the
# writer has no parser that would prove the target stays local.
FORBIDDEN_ELEMENTS = frozenset(
    {
        "script",
        "foreignobject",
        "iframe",
        "object",
        "embed",
        "audio",
        "video",
        "canvas",
        "handler",
        "listener",
        "animate",
        "animatecolor",
        "animatetransform",
        "animatemotion",
        "set",
        "discard",
        "mpath",
        # A raster image is either remote (a fetch) or a data: URI whose content
        # nothing here inspects; neither belongs in a stored drawing.
        "image",
    }
)
# SMIL is refused for a reason a model can act on: CSS keyframes animate the same
# way and stay inside the file. A separate code lets the refusal say that, instead
# of a bare "unsafe" the model answered with "impossible" (measured 2026-11-27).
SMIL_ELEMENTS = frozenset(
    {"animate", "animatecolor", "animatetransform", "animatemotion", "set", "discard", "mpath"}
)

# What a drawing may contain, instead of a list of what it may not. The list was
# built from the 53 SVG documents this installation actually produced (2026-12-04:
# 26 element names, 52 attributes, 30 CSS properties), so it refuses unknown
# constructs without refusing a drawing that already exists. A new construct is
# added here with a measurement, which is cheaper than discovering that the
# blacklist missed something nobody thought of.
ALLOWED_ELEMENTS = frozenset(
    {
        "svg",
        "g",
        "defs",
        "style",
        "title",
        "desc",
        "metadata",
        "symbol",
        "use",
        "marker",
        "pattern",
        "clippath",
        "mask",
        "lineargradient",
        "radialgradient",
        "stop",
        "filter",
        "feblend",
        "fecolormatrix",
        "fecomponenttransfer",
        "fecomposite",
        "fefunca",
        "fefuncb",
        "fefuncg",
        "fefuncr",
        "fedropshadow",
        "fegaussianblur",
        "femerge",
        "femergenode",
        "feoffset",
        "text",
        "tspan",
        "textpath",
        "rect",
        "circle",
        "ellipse",
        "line",
        "polyline",
        "polygon",
        "path",
    }
)

ALLOWED_ATTRIBUTES = frozenset(
    {
        # identity and layout
        "id",
        "class",
        "style",
        "transform",
        "viewbox",
        "preserveaspectratio",
        "width",
        "height",
        "x",
        "y",
        "x1",
        "y1",
        "x2",
        "y2",
        "dx",
        "dy",
        "cx",
        "cy",
        "r",
        "rx",
        "ry",
        "d",
        "points",
        "offset",
        "version",
        "baseprofile",
        "role",
        "aria-label",
        "aria-hidden",
        "xmlns",
        "xlink",
        "href",
        # paint
        "fill",
        "fill-opacity",
        "fill-rule",
        "stroke",
        "stroke-width",
        "stroke-opacity",
        "stroke-linecap",
        "stroke-linejoin",
        "stroke-dasharray",
        "stroke-dashoffset",
        "opacity",
        "clip-path",
        "mask",
        "filter",
        "marker-start",
        "marker-mid",
        "marker-end",
        "markerwidth",
        "markerheight",
        "markerunits",
        "refx",
        "refy",
        "orient",
        "stop-color",
        "stop-opacity",
        "flood-color",
        "flood-opacity",
        "color",
        "display",
        "visibility",
        "pointer-events",
        # text
        "font-family",
        "font-size",
        "font-size-adjust",
        "font-weight",
        "font-style",
        "text-anchor",
        "dominant-baseline",
        "letter-spacing",
        "word-spacing",
        "textlength",
        "lengthadjust",
        # gradients and filters
        "gradientunits",
        "gradienttransform",
        "spreadmethod",
        "patternunits",
        "patterncontentunits",
        "patterntransform",
        "stddeviation",
        "in",
        "in2",
        "result",
        "type",
        "mode",
        "values",
        "slope",
        "intercept",
        "amplitude",
        "exponent",
        "tablevalues",
        "startoffset",
        "fx",
        "fy",
    }
)

# CSS keeps animation (the writer's drawings animate with keyframes) but nothing
# that can fetch, execute or bind.
ALLOWED_CSS_PROPERTIES = frozenset(
    {
        "animation",
        "animation-delay",
        "animation-direction",
        "animation-duration",
        "animation-fill-mode",
        "animation-iteration-count",
        "animation-name",
        "animation-play-state",
        "animation-timing-function",
        "transition",
        "transition-delay",
        "transition-duration",
        "transition-property",
        "transition-timing-function",
        "transform",
        "transform-box",
        "transform-origin",
        "opacity",
        "fill",
        "fill-opacity",
        "fill-rule",
        "stroke",
        "stroke-width",
        "stroke-opacity",
        "stroke-linecap",
        "stroke-linejoin",
        "stroke-dasharray",
        "stroke-dashoffset",
        # The `font` shorthand is what a model writes for a heading
        # (`font:700 15px sans-serif`); refusing it cost a whole round on
        # 2026-12-05 — the model repeated the call instead of splitting it.
        "font",
        "font-family",
        "font-size",
        "font-style",
        "font-weight",
        "letter-spacing",
        "text-anchor",
        "dominant-baseline",
        "marker-end",
        "filter",
        "cursor",
        "pointer-events",
        "user-select",
        "display",
        "visibility",
        "mix-blend-mode",
        # SVG 2 geometry properties: browsers honour these, and one measured
        # document rounds a box with `rx: 8` in CSS.
        "x",
        "y",
        "width",
        "height",
        "cx",
        "cy",
        "r",
        "rx",
        "ry",
        "d",
    }
)

ALLOWED_AT_RULES = frozenset({"keyframes", "-webkit-keyframes", "media", "supports"})

_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_AT_RULE = re.compile(r"@([a-zA-Z-]+)")
# A declaration always follows ``{`` or ``;``. A selector such as ``rect:hover``
# does not, which is why the start of the text is given a virtual ``{``.
_CSS_DECLARATION = re.compile(r"[{;]\s*([a-zA-Z-]+)\s*:")

CSS_FORBIDDEN = re.compile(
    r"@import|@font-face|expression\s*\(|behavior\s*:|-moz-binding|javascript:|vbscript:|image-set\s*\(",
    re.IGNORECASE,
)
CSS_EXTERNAL = re.compile(r"https?://", re.IGNORECASE)
URL = re.compile(r"url\s*\(\s*(['\"]?)([^'\")]*)", re.IGNORECASE)
ENTITY = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b|<\?xml-stylesheet", re.IGNORECASE)


class SvgValidationError(ValueError):
    """A document the writer refuses; ``code`` is the sentence key, ``detail`` names it."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _local(name: str) -> str:
    """The local part of a namespaced XML name, lower-cased."""
    return name.rsplit("}", 1)[-1].lower()


def _squash(value: str) -> str:
    """Remove whitespace and control characters before comparing a URL scheme."""
    return re.sub(r"[\x00-\x20]+", "", value).lower()


def _check_css_properties(css: str, declarations_only: bool = False) -> None:
    """Refuse a property or at-rule that is not on the allowlist.

    The declarations are read after removing comments and at-rule names, so
    ``@keyframes`` itself is checked but the properties inside it are checked
    like any other.
    """
    text = _CSS_COMMENT.sub("", css or "")
    for rule in _CSS_AT_RULE.finditer(text):
        if rule.group(1).lower() not in ALLOWED_AT_RULES:
            raise SvgValidationError("svg_unsafe", "CSS @" + rule.group(1))
    body = _CSS_AT_RULE.sub("", text)
    if declarations_only:
        # A style attribute is a declaration list: its first property has no `{`
        # before it, while a stylesheet's first token is a selector.
        body = "{" + body
    for match in _CSS_DECLARATION.finditer(body):
        prop = match.group(1).lower()
        if prop not in ALLOWED_CSS_PROPERTIES:
            raise SvgValidationError("svg_css", prop)


def _check_css(css: str, declarations_only: bool = False) -> None:
    text = css or ""
    if CSS_FORBIDDEN.search(text) or CSS_EXTERNAL.search(text):
        raise SvgValidationError("svg_unsafe", "CSS")
    for match in URL.finditer(text):
        if not match.group(2).strip().startswith("#"):
            raise SvgValidationError("svg_unsafe", "CSS url()")
    _check_css_properties(text, declarations_only)


def _check_value(attribute: str, value: str) -> None:
    text = str(value or "")
    if _squash(text).startswith(("javascript:", "vbscript:", "data:text/html")):
        raise SvgValidationError("svg_unsafe", attribute)
    if attribute in ("href", "src") and not text.strip().startswith("#"):
        raise SvgValidationError("svg_unsafe", attribute)
    if "url(" in text.lower():
        _check_css(text)


def validate_svg(text: str) -> None:
    """Raise ``SvgValidationError`` unless the text is a safe, standalone SVG document."""
    raw = str(text or "")
    if ENTITY.search(raw):
        raise SvgValidationError("svg_unsafe", "DOCTYPE or processing instruction")

    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise SvgValidationError("svg_invalid", str(exc)) from exc

    if _local(root.tag) != "svg":
        raise SvgValidationError("svg_invalid", "root is not <svg>")

    for element in root.iter():
        name = _local(element.tag)
        if name in SMIL_ELEMENTS:
            raise SvgValidationError("svg_smil", name)
        if name in FORBIDDEN_ELEMENTS:
            raise SvgValidationError("svg_unsafe", name)
        if name not in ALLOWED_ELEMENTS:
            raise SvgValidationError("svg_element", name)
        for attribute, value in element.attrib.items():
            local = _local(attribute)
            if local.startswith("on"):
                raise SvgValidationError("svg_unsafe", local)
            # href is checked for its scheme before the allowlist: it is the one
            # attribute whose value decides where the file points.
            if local in ("href", "src"):
                _check_value(local, value)
                continue
            if local not in ALLOWED_ATTRIBUTES:
                raise SvgValidationError("svg_attribute", local)
            _check_value(local, value)
            if local == "style":
                _check_css(str(value), declarations_only=True)
        if name == "style" and element.text:
            _check_css(element.text)
