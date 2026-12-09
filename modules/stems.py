"""Client for the optional stem-separation sidecar (Demucs).

The isolator removes what surrounds a voice; it cannot keep two talkers apart or
give back an instrumental. Demucs does the other job: it splits a recording into
the vocal and the accompaniment, as two files in one zip. Measured on a song, the
isolator kept 11-19 % of the level and lost the voice; this is the action that
answers "separate the vocals".

The container is optional. Availability is probed and cached, never assumed, and
every caller falls back to a sentence the model can repeat.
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


class StemError(RuntimeError):
    """The sidecar could not separate the recording."""


_lock = threading.Lock()
_state: dict[str, Any] = {"available": None, "checked_at": 0.0, "last_error": None, "device": "cpu"}


def _url() -> str:
    return str(setting("STEM_SEPARATION_URL", "") or "").rstrip("/")


def reset_availability_cache() -> None:
    with _lock:
        _state.update({"available": None, "checked_at": 0.0})


def available(force: bool = False) -> bool:
    """Whether the sidecar can separate a file right now."""
    base = _url()
    if not base or not bool(setting("STEM_SEPARATION_ENABLED", True)):
        with _lock:
            _state["available"] = False
            _state["checked_at"] = time.monotonic()
        return False
    ttl = float(setting("STEM_SEPARATION_HEALTH_TTL_S", _DEFAULT_HEALTH_TTL_S) or _DEFAULT_HEALTH_TTL_S)
    with _lock:
        cached = _state["available"]
        fresh = cached is not None and (time.monotonic() - float(_state["checked_at"])) < ttl
    if cached is not None and fresh and not force:
        return bool(cached)
    try:
        resp = requests.get(f"{base}/health", timeout=_PROBE_TIMEOUT_S)
        body = resp.json() if resp.status_code == 200 else {}
        ok = bool(body.get("ok")) and bool(body.get("cli"))
        with _lock:
            _state.update(
                {
                    "available": ok,
                    "checked_at": time.monotonic(),
                    "device": str(body.get("device") or "cpu"),
                    "last_error": body.get("last_error"),
                }
            )
        return ok
    except Exception as exc:  # noqa: BLE001 - a down sidecar is an answer, not a crash
        logger.info("stem separator unavailable: %s", exc)
        with _lock:
            _state.update({"available": False, "checked_at": time.monotonic(), "last_error": str(exc)[:200]})
        return False


def device() -> str:
    with _lock:
        return str(_state.get("device") or "cpu")


# Measured 2026-12-09 on the reference CPU host: a 180 s track took 83.5 s
# through the sidecar (RTF 0.46, the per-request model load included). The
# announced estimate keeps headroom over that point instead of doubling it.
CPU_SECONDS_PER_SECOND = 0.5
CUDA_SECONDS_PER_SECOND = 0.15


def estimate_seconds(duration_s: float, device_name: str | None = None) -> int:
    """Rough wall clock of one separation, including the ten-second overhead."""
    chosen = device_name or device()
    rate = CUDA_SECONDS_PER_SECOND if chosen == "cuda" else CPU_SECONDS_PER_SECOND
    return int(round(max(0.0, float(duration_s)) * rate + 10))


def duration(audio_bytes: bytes, mime: str, filename: str, *, timeout: float | None = None) -> float:
    """Length of a file in seconds, asked before any promise is made."""
    base = _url()
    if not base:
        raise StemError("stem separator is not configured")
    try:
        response = requests.post(
            f"{base}/duration",
            files={"file": (filename or "audio", audio_bytes, mime or "application/octet-stream")},
            timeout=timeout or _PROBE_TIMEOUT_S * 5,
        )
    except (requests.RequestException, OSError) as exc:
        raise StemError(f"stem separator request failed: {exc}") from exc
    if response.status_code != 200:
        raise StemError(f"stem separator answered {response.status_code}")
    return float((response.json() or {}).get("seconds") or 0.0)


def separate(audio_bytes: bytes, mime: str, filename: str, *, max_minutes: int) -> bytes:
    """Return a zip with ``vocals.mp3`` and ``accompaniment.mp3``."""
    base = _url()
    if not base:
        raise StemError("stem separator is not configured")
    wait = float(setting("STEM_SEPARATION_TIMEOUT_S", 3600) or 3600)
    try:
        response = requests.post(
            f"{base}/separate",
            files={"file": (filename or "audio", audio_bytes, mime or "application/octet-stream")},
            params={"max_minutes": int(max_minutes)},
            timeout=wait,
        )
    except (requests.RequestException, OSError) as exc:
        raise StemError(f"stem separator request failed: {exc}") from exc
    if response.status_code == 200:
        return response.content
    reason = ""
    try:
        reason = str((response.json() or {}).get("reason") or "")
    except ValueError:
        reason = ""
    raise StemError(reason or f"stem separator answered {response.status_code}")


def vram_info() -> dict[str, Any] | None:
    """What the sidecar holds, or ``None`` when it does not answer the contract."""
    base = _url()
    if not base:
        return None
    try:
        resp = requests.get(f"{base}/v1/vram_info", timeout=_PROBE_TIMEOUT_S)
        if resp.status_code != 200:
            return None
        return (resp.json() or {}).get("data") or {}
    except Exception:  # noqa: BLE001 - an older image answers 404 and keeps the old behaviour
        return None


def unload() -> bool:
    base = _url()
    if not base:
        return False
    try:
        return requests.post(f"{base}/v1/unload", timeout=30).status_code == 200
    except Exception:  # noqa: BLE001
        return False
