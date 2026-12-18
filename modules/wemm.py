"""Client for the optional WeMM-Video sidecar: watch a clip, answer in text.

Tencent's WeMM-Video 2B reads frames and the original soundtrack together. Its
runtime is a one-shot CLI in its own container, so this module is the only place
that knows the HTTP contract. Measured 2026-12-09: a 55 s clip takes 12.5 s and
6 859 MiB on the reference card, 35.3 s on six CPU threads.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import requests

from app.config import setting

logger = logging.getLogger(__name__)

_DEFAULT_HEALTH_TTL_S = 60.0
_PROBE_TIMEOUT_S = 3.0

_lock = threading.Lock()
_state: dict[str, object] = {"available": None, "checked_at": 0.0}


class WemmError(RuntimeError):
    """The sidecar is off, busy, refused the clip or produced nothing."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _url() -> str:
    return str(setting("WEMM_VIDEO_URL", "") or "").rstrip("/")


def enabled() -> bool:
    return bool(setting("WEMM_VIDEO_ENABLED", True))


def reset_availability_cache() -> None:
    with _lock:
        _state.update({"available": None, "checked_at": 0.0})


def available(force: bool = False) -> bool:
    """Whether the sidecar answers right now; cached for a minute."""
    base = _url()
    if not base or not enabled():
        with _lock:
            _state["available"] = False
            _state["checked_at"] = time.monotonic()
        return False
    ttl = float(str(setting("WEMM_VIDEO_HEALTH_TTL_S", _DEFAULT_HEALTH_TTL_S) or _DEFAULT_HEALTH_TTL_S))
    with _lock:
        cached = _state["available"]
        fresh = cached is not None and (time.monotonic() - float(str(_state["checked_at"] or 0))) < ttl
    if cached is not None and fresh and not force:
        return bool(cached)
    try:
        response = requests.get(f"{base}/health", timeout=_PROBE_TIMEOUT_S)
        ok = response.status_code == 200
    except (requests.RequestException, OSError):
        ok = False
    with _lock:
        _state["available"] = ok
        _state["checked_at"] = time.monotonic()
    return ok


def remember_plan(duration: float | None, fps: float = 1.0, max_frames: int = 32) -> dict:
    """Pick sampling that covers the whole clip with the configured frame budget.

    A fixed ``fps=1`` with ``max_frames=32`` samples only the first 32 seconds
    of a two-minute clip. Lowering the rate to ``min(fps, max_frames/duration)``
    spreads the same frames across the full recording; the returned
    ``covered_seconds`` states how far the chosen rate reaches when the clip
    still cannot be covered (unknown duration or a very low configured rate).
    """
    try:
        frame_cap = max(4, min(128, int(max_frames or 32)))
    except (TypeError, ValueError):
        frame_cap = 32
    try:
        desired = float(fps if fps is not None else 1.0)
    except (TypeError, ValueError):
        desired = 1.0
    desired = max(0.01, min(30.0, desired))
    effective = desired
    if duration is not None and duration > 0:
        effective = min(desired, frame_cap / float(duration))
    effective = max(0.01, min(30.0, effective))
    covered = None
    if duration is not None and duration > 0:
        covered = min(float(duration), frame_cap / effective)
    return {
        "fps": round(effective, 4),
        "max_frames": frame_cap,
        "covered_seconds": round(covered, 1) if covered is not None else None,
    }


def understand(
    video_path: str,
    prompt: str,
    *,
    fps: float | None = None,
    max_frames: int | None = None,
    context: int | None = None,
    threads: int | None = None,
    max_tokens: int = 512,
    timeout: int | None = None,
) -> dict:
    """Send one clip and return ``{text, seconds, prefill_seconds, ...}``."""
    base = _url()
    if not base:
        raise WemmError("not_configured")
    path = Path(video_path)
    if not path.is_file():
        raise WemmError("no_file")

    form = {
        "prompt": prompt,
        "fps": str(fps if fps is not None else setting("WEMM_VIDEO_FPS", 1)),
        "max_frames": str(max_frames if max_frames is not None else setting("WEMM_VIDEO_MAX_FRAMES", 32)),
        "context": str(context if context is not None else setting("WEMM_VIDEO_CONTEXT", 32768)),
        "max_tokens": str(max_tokens),
    }
    threads = threads if threads is not None else int(setting("WEMM_VIDEO_THREADS", 0) or 0)
    if threads:
        form["threads"] = str(threads)

    wait = float(timeout if timeout is not None else setting("WEMM_VIDEO_TIMEOUT_S", 900))
    try:
        with path.open("rb") as handle:
            response = requests.post(
                f"{base}/v1/understand",
                files={"file": (path.name, handle, "video/mp4")},
                data=form,
                timeout=wait,
            )
    except (requests.RequestException, OSError) as exc:
        logger.warning("WeMM sidecar unreachable: %s", exc)
        raise WemmError("unreachable") from exc

    if response.status_code == 499:
        raise WemmError("cancelled")
    if response.status_code in (413, 422):
        raise WemmError("too_large")
    if response.status_code == 503:
        payload = response.json() if response.content else {}
        code = str(payload.get("error") or "busy")
        raise WemmError("model_missing" if code == "model_missing" else "busy")
    if response.status_code != 200:
        logger.warning("WeMM sidecar answered %s: %s", response.status_code, response.text[:300])
        raise WemmError("failed")

    payload = dict(response.json() or {})
    text = str(payload.get("text") or "").strip()
    if not text:
        raise WemmError("empty")
    return payload


def cancel() -> bool:
    """Ask the sidecar to stop the running analysis."""
    base = _url()
    if not base:
        return False
    try:
        requests.post(f"{base}/cancel", timeout=5)
        return True
    except (requests.RequestException, OSError):
        return False
