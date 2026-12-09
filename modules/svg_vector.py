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
        if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
            rgba = image.convert("RGBA")
            white = Image.new("RGB", rgba.size, (255, 255, 255))
            white.paste(rgba, mask=rgba.getchannel("A"))
            image = white
        else:
            image = image.convert("RGB")
        if max(image.size) > size:
            scale = size / max(image.size)
            image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))))
        out = io.BytesIO()
        image.save(out, format="PNG")
    return out.getvalue()


def _convert(png: bytes, colors: int, speckle: int, precision: int) -> str:
    import vtracer

    config = vtracer.Config.photo()
    config.max_colors = colors
    config.filter_speckle = speckle
    config.path_precision = precision
    return str(config.convert_bytes(png))


# The chat renders an SVG inline only below its own limit, and a message is
# stored as one row: a 1600 px photo with full colour precision traced to
# hundreds of thousands of characters and arrived as raw code (measured
# 2026-12-10). Each attempt is smaller and flatter than the previous one.
_ATTEMPTS = (
    (1200, 16, 8, 1, 150_000),
    (900, 12, 16, 1, 150_000),
    (700, 8, 24, 0, 220_000),
)


def vectorize_prepared(image_bytes: bytes) -> str:
    """Vectorize a picture, stepping down until the markup is small enough."""
    if not image_bytes:
        raise SvgVectorError("no_image")
    for size, colors, speckle, precision, limit in _ATTEMPTS:
        try:
            markup = _convert(_prepare(image_bytes, size), colors, speckle, precision)
        except SvgVectorError:
            raise
        except Exception as exc:  # noqa: BLE001 - a decoder refusal is the answer
            logger.warning("vtracer failed: %s", exc)
            raise SvgVectorError("failed") from exc
        match = _SVG_RE.search(markup)
        if match and len(match.group()) <= limit:
            return match.group()
    raise SvgVectorError("too_detailed")
