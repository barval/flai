"""Which video-understanding path answers an attached clip on this host.

Two mechanisms exist:

* ``wemm`` — the WeMM-Video sidecar reads frames and the soundtrack together. It
  needs the card on a CUDA host and about 7 GB of it, so on a 16 GB machine it
  only fits by evicting the chat model;
* ``hybrid`` — ffmpeg stills plus a Whisper transcript answered by the resident
  chat model. Measured 2026-12-10: 5.4 s and equal or better answers than WeMM on
  the reference host, and no extra weights.

``auto`` prefers WeMM only when the card can hold both; a CPU host and a small
card take the hybrid, and a host without ffmpeg keeps the plain text turn.
"""

from __future__ import annotations

import shutil

MODES = ("auto", "wemm", "hybrid", "off")

# 24 GB is the smallest card class that holds a 14.4 GB chat model and the
# sidecar's measured 7.3 GB. It is a setting because the fit depends on the
# model, not on the card alone.
DEFAULT_MIN_VRAM_MB = 24576


def resolve_mode(
    mode: str,
    *,
    wemm_configured: bool,
    total_vram_mb: int,
    min_vram_mb: int,
    ffmpeg: bool,
) -> str:
    """``"wemm"``, ``"hybrid"`` or ``"text"`` for the requested mode.

    An unknown value behaves like ``auto``, so a typo in the panel never disables
    clip analysis silently; ``off`` is the explicit way to keep the old turn.
    """
    chosen = (mode or "auto").strip().lower()
    if chosen not in MODES:
        chosen = "auto"
    if chosen == "off":
        return "text"
    if chosen == "wemm":
        return "wemm" if wemm_configured else "text"
    if chosen == "hybrid":
        return "hybrid" if ffmpeg else "text"
    if wemm_configured and total_vram_mb >= max(0, min_vram_mb):
        return "wemm"
    return "hybrid" if ffmpeg else "text"


def wemm_is_configured() -> bool:
    from app.config import setting

    address = str(setting("WEMM_VIDEO_URL", "") or "").strip()
    return bool(address) and bool(setting("WEMM_VIDEO_ENABLED", True))


def total_vram_mb() -> int:
    try:
        from app.resource_manager import get_resource_manager

        return int(getattr(get_resource_manager().hardware, "total_vram_mb", 0) or 0)
    except Exception:  # noqa: BLE001 - a host we cannot read is treated as small
        return 0


def mode_for_request() -> str:
    """The mode for the next clip, read from settings and this machine."""
    from app.config import setting

    configured_min = int(setting("VIDEO_WEMM_MIN_VRAM_MB", DEFAULT_MIN_VRAM_MB) or DEFAULT_MIN_VRAM_MB)
    return resolve_mode(
        str(setting("VIDEO_UNDERSTAND_MODE", "auto") or "auto"),
        wemm_configured=wemm_is_configured(),
        total_vram_mb=total_vram_mb(),
        min_vram_mb=configured_min,
        ffmpeg=shutil.which("ffmpeg") is not None,
    )
