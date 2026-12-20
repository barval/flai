"""Deterministic raster-to-vector tracing for photographs (vtracer, MIT).

The Unlimited-SVG sidecar is a diagram/OCR tracer: on a photograph it tries to
reproduce texture with thousands of paths and does not close the drawing
(measured 2026-12-10). vtracer is a fast geometric vectorizer — colour clusters
traced to curves — which is what a photo or a logo actually needs. No model, no
GPU: a small image becomes an SVG in well under a second.
"""

from __future__ import annotations

import io
import logging
import re

logger = logging.getLogger(__name__)

_SVG_RE = re.compile(r"<svg\b.*?</svg>", re.DOTALL | re.IGNORECASE)


class SvgVectorError(RuntimeError):
    """vtracer is unavailable or refused the picture."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def available() -> bool:
    try:
        import vtracer  # noqa: F401
    except ImportError:
        return False
    return True


def vectorize(image_bytes: bytes, *, mode: str = "photo") -> str:
    """Return SVG markup for one picture.

    ``mode`` is ``"photo"`` (colour clusters, the default) or ``"bw"``
    (line art / a scan). The XML prolog and the generator comment are stripped,
    because the result is embedded in a chat answer and stored as a document.
    """
    try:
        import vtracer
    except ImportError as exc:  # pragma: no cover - exercised by the unavailable path
        raise SvgVectorError("unavailable") from exc
    if not image_bytes:
        raise SvgVectorError("no_image")
    try:
        config = vtracer.Config.bw() if mode == "bw" else vtracer.Config.photo()
        markup = str(config.convert_bytes(image_bytes))
    except Exception as exc:  # noqa: BLE001 - a decoder refusal is the answer
        logger.warning("vtracer failed: %s", exc)
        raise SvgVectorError("failed") from exc
    match = _SVG_RE.search(markup)
    if not match:
        raise SvgVectorError("empty")
    return match.group()


def _prepare(image_bytes: bytes, size: int) -> bytes:
    """Decode, composite transparency on white and cap the long edge."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(image_bytes)) as source:
        image = ImageOps.exif_transpose(source)
        if image is None:
            raise SvgVectorError("failed")
        if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
            rgba = image.convert("RGBA")
            white = Image.new("RGB", rgba.size, (255, 255, 255))
            white.paste(rgba, mask=rgba.getchannel("A"))
            image = white
        else:
            image = image.convert("RGB")
        if max(image.size) > size:
            scale = size / max(image.size)
            image = image.resize(
                (max(1, round(image.width * scale)), max(1, round(image.height * scale))),
                Image.Resampling.LANCZOS,
            )
        out = io.BytesIO()
        image.save(out, format="PNG")
    return out.getvalue()


def _convert(png: bytes, colors: int, speckle: int, precision: int, shape: str) -> str:
    import vtracer

    config = vtracer.Config.photo()
    config.max_colors = colors
    config.filter_speckle = speckle
    config.path_precision = precision
    config.mode = shape
    return str(config.convert_bytes(png))


# The chat renders an SVG inline only below its own limit (700 000 characters),
# and a message is stored as one row: a 1600 px photo with full colour precision
# traced to hundreds of thousands of characters and arrived as raw code
# (measured 2026-12-10). Each attempt is smaller and flatter than the previous.
#
# Polygon rather than spline: a curve path spends 5-8 times the characters of a
# straight one, and the old ladder dropped to 700 px / 8 colours / 101 regions
# to fit (PSNR 17.6 dB against the source). The polygon ladder keeps 1200 px and
# 32 colours, and with the raised limit it also keeps small speckles: 3 699
# regions and 22.8 dB instead of 1 417 and 22.1 dB. Region count, not character
# count, drives the browser cost (3 699 regions render in ~65 ms in Chrome).
_ATTEMPTS = (
    (1200, 32, 4, 0, "polygon", 650_000),
    (900, 32, 8, 0, "polygon", 220_000),
    (700, 16, 16, 0, "polygon", 220_000),
)


def vectorize_prepared(image_bytes: bytes) -> str:
    """Vectorize a picture, stepping down until the markup is small enough."""
    if not image_bytes:
        raise SvgVectorError("no_image")
    for size, colors, speckle, precision, shape, limit in _ATTEMPTS:
        try:
            markup = _convert(_prepare(image_bytes, size), colors, speckle, precision, shape)
        except SvgVectorError:
            raise
        except Exception as exc:  # noqa: BLE001 - a decoder refusal is the answer
            logger.warning("vtracer failed: %s", exc)
            raise SvgVectorError("failed") from exc
        match = _SVG_RE.search(markup)
        if match and len(match.group()) <= limit:
            return match.group()
    raise SvgVectorError("too_detailed")
