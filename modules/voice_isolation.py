"""Client for the optional voice-isolator sidecar.

The container is optional: when it is absent, disabled or failing, every caller
falls back to the untouched audio. Availability is checked, never assumed — the
same rule ``modules/crawler.py`` and ``app/netdiag.py`` follow.

The sidecar answers ``POST /isolate`` with a 16-bit PCM WAV, converts any input
container through ffmpeg, and refuses a file longer than ``max_minutes`` with
``413``. This module never imports the model: it only speaks HTTP.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import requests

from app.config import setting

logger = logging.getLogger(__name__)

_DEFAULT_HEALTH_TTL_S = 60.0
_PROBE_TIMEOUT_S = 3.0
_DEFAULT_TIMEOUT_S = 600.0

_lock = threading.Lock()
_state: dict[str, Any] = {
    "available": None,
    "checked_at": 0.0,
    "last_error": None,
    "last_ok_at": None,
    "device": "cpu",
}


class IsolationError(RuntimeError):
    """The sidecar could not produce a cleaned file."""


class IsolationTooLongError(IsolationError):
    """The input exceeds the sidecar's duration limit."""


def _url() -> str:
    return str(setting("VOICE_ISOLATION_URL", "") or "").rstrip("/")


def _enabled() -> bool:
    return bool(setting("VOICE_ISOLATION_ENABLED", True))


def _get(url: str, **kwargs: Any) -> requests.Response:
    return requests.get(url, **kwargs)


def _post(url: str, **kwargs: Any) -> requests.Response:
    return requests.post(url, **kwargs)


def reset_availability_cache() -> None:
    with _lock:
        _state.update({"available": None, "checked_at": 0.0})


def available(force: bool = False) -> bool:
    """Whether the sidecar can isolate a file right now."""
    base = _url()
    if not base or not _enabled():
        with _lock:
            _state["available"] = False
            _state["checked_at"] = time.monotonic()
        return False

    ttl = float(setting("VOICE_ISOLATION_HEALTH_TTL_S", _DEFAULT_HEALTH_TTL_S) or _DEFAULT_HEALTH_TTL_S)
    with _lock:
        cached = _state["available"]
        fresh = cached is not None and (time.monotonic() - float(_state["checked_at"])) < ttl
    if fresh and not force:
        return bool(cached)

    ok = False
    error: str | None = None
    try:
        response = _get(f"{base}/health", timeout=_PROBE_TIMEOUT_S)
        payload = response.json() or {}
        ok = response.status_code == 200 and bool(payload.get("ok"))
        if not ok:
            error = f"health answered {response.status_code}"
        else:
            with _lock:
                _state["device"] = str(payload.get("device") or "cpu")
    except (requests.RequestException, OSError, ValueError) as exc:
        error = str(exc) or exc.__class__.__name__

    with _lock:
        _state["available"] = ok
        _state["checked_at"] = time.monotonic()
        if ok:
            _state["last_ok_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            _state["last_error"] = None
        else:
            _state["last_error"] = error or "unavailable"
    if not ok:
        logger.warning("Voice isolator unavailable: %s", error or "unknown reason")
    return ok


def vram_info() -> dict[str, Any] | None:
    """What the sidecar holds, or ``None`` when it does not answer the contract.

    An older image answers 404 here; the caller then keeps its previous
    behaviour instead of treating "no answer" as "nothing loaded".
    """
    url = _url()
    if not url:
        return None
    try:
        resp = _get(f"{url}/v1/vram_info", timeout=_PROBE_TIMEOUT_S)
        if resp.status_code != 200:
            return None
        payload = (resp.json() or {}).get("data")
        return payload if isinstance(payload, dict) else None
    except Exception:  # noqa: BLE001 - a missing route or a dead sidecar
        return None


def unload() -> bool:
    """End the running child, if any; the sidecar holds nothing between requests."""
    url = _url()
    if not url:
        return False
    try:
        resp = _post(f"{url}/v1/unload", timeout=30)
        return resp.status_code == 200
    except Exception:  # noqa: BLE001
        return False


def _isolate_params(
    max_minutes: int,
    output_format: str,
    chunk_seconds: float = 0.0,
    overlap_seconds: float = 0.0,
) -> dict[str, Any]:
    """Query parameters for /isolate; a zero chunk means the checkpoint default."""
    params: dict[str, Any] = {"max_minutes": int(max_minutes), "format": str(output_format or "wav")}
    if chunk_seconds and chunk_seconds > 0:
        params["chunk_seconds"] = float(chunk_seconds)
    if overlap_seconds and overlap_seconds > 0:
        params["overlap_seconds"] = float(overlap_seconds)
    return params


def isolate(
    audio_bytes: bytes,
    mime: str,
    filename: str,
    *,
    max_minutes: int,
    timeout: float | None = None,
    output_format: str = "wav",
    chunk_seconds: float = 0.0,
    overlap_seconds: float = 0.0,
) -> bytes:
    """Return a cleaned WAV for ``audio_bytes``; raise ``IsolationError`` otherwise."""
    base = _url()
    if not base:
        raise IsolationError("voice isolator is not configured")

    wait = float(timeout or setting("VOICE_ISOLATION_TIMEOUT_S", _DEFAULT_TIMEOUT_S) or _DEFAULT_TIMEOUT_S)
    try:
        response = _post(
            f"{base}/isolate",
            files={"file": (filename or "audio", audio_bytes, mime or "application/octet-stream")},
            params=_isolate_params(max_minutes, output_format, chunk_seconds, overlap_seconds),
            timeout=wait,
        )
    except (requests.RequestException, OSError) as exc:
        with _lock:
            _state["last_error"] = str(exc) or exc.__class__.__name__
        raise IsolationError(f"voice isolator request failed: {exc}") from exc

    if response.status_code == 413:
        raise IsolationTooLongError("audio is longer than the isolation limit")
    if response.status_code != 200 or not response.content:
        with _lock:
            _state["last_error"] = f"isolate answered {response.status_code}"
        raise IsolationError(f"voice isolator answered {response.status_code}")
    return response.content


def cancel(*, timeout: float = 10.0) -> bool:
    """Ask the sidecar to end the running file. True when a process was killed."""
    base = _url()
    if not base:
        return False
    try:
        response = _post(f"{base}/cancel", timeout=timeout)
        return response.status_code == 200 and bool((response.json() or {}).get("cancelled"))
    except (requests.RequestException, OSError, ValueError):
        return False


def device() -> str:
    """Which device the sidecar uses, as its last /health answer said."""
    with _lock:
        return str(_state.get("device") or "cpu")


def duration(audio_bytes: bytes, mime: str, filename: str, *, timeout: float | None = None) -> float:
    """Length of a file in seconds, asked of the sidecar before any promise."""
    base = _url()
    if not base:
        raise IsolationError("voice isolator is not configured")
    try:
        response = _post(
            f"{base}/duration",
            files={"file": (filename or "audio", audio_bytes, mime or "application/octet-stream")},
            timeout=timeout or _PROBE_TIMEOUT_S * 5,
        )
    except (requests.RequestException, OSError) as exc:
        raise IsolationError(f"voice isolator request failed: {exc}") from exc
    if response.status_code != 200:
        raise IsolationError(f"voice isolator answered {response.status_code}")
    try:
        return float((response.json() or {}).get("seconds") or 0.0)
    except (TypeError, ValueError) as exc:
        raise IsolationError("voice isolator returned no duration") from exc


def status() -> dict[str, Any]:
    """Last known availability and outcome, for /health and diagnostics."""
    with _lock:
        return dict(_state)
