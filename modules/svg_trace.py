"""Client for the optional Unlimited-SVG sidecar: raster image to editable SVG.

The model redraws a picture as vector markup. It runs on the CPU sidecar so it never
competes with the chat model for the card: measured 2026-12-09, a 768×768 flowchart
became a 1063-character SVG in 11.7 s with llama.cpp b12973 (greedy).
"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
import threading
import time

import requests

from app import sidecar_idle
from app.config import setting

logger = logging.getLogger(__name__)

_DEFAULT_HEALTH_TTL_S = 60.0
_PROBE_TIMEOUT_S = 3.0
_SVG_RE = re.compile(r"<svg\b.*?</svg>", re.DOTALL | re.IGNORECASE)

_lock = threading.Lock()
_state: dict[str, object] = {"available": None, "checked_at": 0.0}


class SvgTraceError(RuntimeError):
    """The sidecar or the model could not produce a usable SVG."""


def _url() -> str:
    return str(setting("SVG_TRACE_URL", "") or "").rstrip("/")


def reset_availability_cache() -> None:
    with _lock:
        _state.update({"available": None, "checked_at": 0.0})


def available(force: bool = False) -> bool:
    """Whether the sidecar answers right now; cached for a minute."""
    base = _url()
    if not base or not bool(setting("SVG_TRACE_ENABLED", True)):
        with _lock:
            _state["available"] = False
            _state["checked_at"] = time.monotonic()
        return False
    ttl = float(str(setting("SVG_TRACE_HEALTH_TTL_S", _DEFAULT_HEALTH_TTL_S) or _DEFAULT_HEALTH_TTL_S))
    with _lock:
        cached = _state["available"]
        fresh = cached is not None and (time.monotonic() - float(str(_state["checked_at"] or 0))) < ttl
    if cached is not None and fresh and not force:
        return bool(cached)
    try:
        response = requests.get(f"{base}/health", timeout=_PROBE_TIMEOUT_S)
        ok = response.status_code == 200
        if ok:
            sidecar_idle.clear_idle_marker("svg-trace")
    except (requests.RequestException, OSError):
        ok = sidecar_idle.is_sidecar_idled("svg-trace")
    with _lock:
        _state["available"] = ok
        _state["checked_at"] = time.monotonic()
    return ok


def prepare_image(image_bytes: bytes, size: int = 2048) -> bytes:
    """Pad the picture to a grey square, exactly as the model card requires.

    Transparent pixels are composited onto white first, otherwise alpha reads as
    black. The long edge is scaled to ``size`` and the result is centred on a grey
    canvas; no tiling.
    """
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(image_bytes)) as source:
        image = ImageOps.exif_transpose(source)
        if image is None:
            raise SvgTraceError("invalid image")
        if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
            rgba = image.convert("RGBA")
            white = Image.new("RGB", rgba.size, (255, 255, 255))
            white.paste(rgba, mask=rgba.getchannel("A"))
            image = white
        else:
            image = image.convert("RGB")
        padded = ImageOps.pad(image, (size, size), method=Image.Resampling.BICUBIC, color=(127, 127, 127))
        out = io.BytesIO()
        padded.save(out, format="PNG")
        return out.getvalue()


def extract_svg(text: str) -> str:
    """The SVG document in the answer, validated before it can reach the user.

    A model that stops mid-drawing emits no closing tag; that is a refusal, not a
    partial document. ``validate_svg`` refuses scripts, external references and
    SMIL animation the same way a stored document does.
    """
    match = _SVG_RE.search(str(text or ""))
    if not match:
        raise SvgTraceError("the answer contains no complete SVG")
    svg = match.group()
    # The model tags groups with inert `data-*` attributes (measured: `data-ocr`).
    # They carry no behaviour, but the document validator has an attribute
    # whitelist, so they are removed before the markup is judged.
    svg = re.sub(r'\sdata-[A-Za-z0-9_.-]+\s*=\s*"[^"]*"', "", svg)
    svg = re.sub(r"\sdata-[A-Za-z0-9_.-]+\s*=\s*'[^']*'", "", svg)
    from app.svg_safety import SvgValidationError, validate_svg

    try:
        validate_svg(svg)
    except SvgValidationError as exc:
        raise SvgTraceError(str(exc)) from exc
    return svg


def trace(image_bytes: bytes, mime: str = "image/png", *, timeout: float | None = None) -> str:
    """Trace one image, waking the sidecar if the idle watcher stopped it."""
    with sidecar_idle.sidecar_activity("svg-trace"):
        if not sidecar_idle.ensure_sidecar_running("svg-trace"):
            raise SvgTraceError("the SVG tracer did not start")
        return _trace_impl(image_bytes, mime, timeout=timeout)


def _trace_impl(image_bytes: bytes, mime: str = "image/png", *, timeout: float | None = None) -> str:
    """Trace one image; returns the SVG markup or raises ``SvgTraceError``."""
    base = _url()
    if not base:
        raise SvgTraceError("the SVG tracer is not configured")
    prepared = prepare_image(image_bytes)
    url = base if base.endswith("/v1") else f"{base}/v1"
    body = {
        "model": "unlimited-svg",
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64," + base64.b64encode(prepared).decode("ascii")},
                    },
                    {"type": "text", "text": "<image> SVG:"},
                ],
            }
        ],
        "temperature": 0,
        "max_tokens": int(setting("SVG_TRACE_MAX_TOKENS", 12000) or 12000),
        # Close the drawing, not the token budget: without this a photo the model
        # cannot outline runs to max_tokens (measured 2026-12-10: 6 400+ tokens
        # and still going, the chat hung over three minutes).
        "stop": ["</svg>"],
        "stream": False,
    }
    # Stream the completion: a photo the tracer cannot outline generates paths
    # until the token ceiling (measured 2026-12-10: 6 400+ tokens and still
    # going after three minutes), and a non-streaming call cannot be abandoned.
    # Reading deltas lets the deadline stop it, and closing the response makes
    # llama-server drop the generation instead of holding its only slot.
    deadline = float(timeout or setting("SVG_TRACE_DEADLINE_S", 180) or 240)
    body["stream"] = True
    started = time.monotonic()
    chunks: list[str] = []
    too_complex = False
    try:
        with requests.post(f"{url}/chat/completions", json=body, timeout=(10, deadline + 60), stream=True) as response:
            if response.status_code != 200:
                raise SvgTraceError(f"SVG tracer answered {response.status_code}")
            for raw_line in response.iter_lines():
                if not raw_line:
                    continue
                # SSE carries no charset, so requests decodes it as latin-1 and
                # every Cyrillic station label arrived as mojibake (measured
                # 2026-12-10: "Ð¡ÑÐµÐ»Ñ" instead of the name on the map).
                line = raw_line.decode("utf-8", "replace") if isinstance(raw_line, bytes) else raw_line
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    delta = json.loads(data)["choices"][0]["delta"].get("content") or ""
                except (ValueError, KeyError, IndexError, TypeError):
                    continue
                chunks.append(str(delta))
                text = "".join(chunks)
                if "</svg>" in text:
                    break
                if time.monotonic() - started > deadline:
                    too_complex = True
                    break
    except (requests.RequestException, OSError) as exc:
        raise SvgTraceError(f"SVG tracer request failed: {exc}") from exc

    text = "".join(chunks)
    if too_complex or ("</svg>" not in text and time.monotonic() - started > deadline):
        raise SvgTraceError("too_complex")
    # llama-server removes the matched stop sequence from the output, so a
    # drawing that stopped exactly on `</svg>` arrives without its closing tag.
    if "<svg" in text and "</svg>" not in text:
        text = text.rstrip() + "</svg>"
    return extract_svg(text)
