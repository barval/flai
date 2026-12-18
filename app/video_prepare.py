# app/video_prepare.py
"""Make an uploaded clip small enough to keep and to analyse.

A phone records at tens of Mbit/s, so a few minutes are hundreds of megabytes:
the upload runs into the body limit, the file eats the storage quota, and the
frame extraction decodes pixels nobody looks at. The image route already
rescales pictures before storing them; this is the same policy for a clip — the
stored copy is re-encoded at `VIDEO_UPLOAD_MAX_WIDTH` and cut at
`VIDEO_UPLOAD_MAX_SECONDS`. The analysis reads the stored copy, so the smaller
file is also what the stills and the transcript come from.

Measured 2026-12-14 on the reference cartoon (560 s, 256x144, 19.9 MB): the
re-encode is a straight copy of the quality that already answered well.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

# The hybrid path extracts stills at up to 768 px, so a stored copy wider than
# 768 px gives the model no extra detail. CRF 30 and 64 kbit/s mono audio stay
# compact: measured 2026-12-17, a 15 s 1080p clip became 768x432 / 0.47 MB.
DEFAULT_MAX_WIDTH = 768
DEFAULT_TARGET_MB = 25
DEFAULT_MAX_SECONDS = 1800
COMPRESS_TIMEOUT_S = 900


@dataclass(frozen=True)
class ClipInfo:
    width: int
    height: int
    duration: float
    has_audio: bool


@dataclass(frozen=True)
class PreparedClip:
    """The bytes to store, plus what changed so the chat can say it."""

    data: bytes
    file_type: str
    compressed: bool
    trimmed: bool
    seconds: float
    size: int
    width: int = 0
    height: int = 0


def probe(path: str, timeout_s: float = 60) -> ClipInfo | None:
    """Width, height, duration and whether a soundtrack exists, or None."""
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path,
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    try:
        body = json.loads(result.stdout or "{}")
    except ValueError:
        return None
    video = next((s for s in body.get("streams", []) if s.get("codec_type") == "video"), None)
    if not video:
        return None
    try:
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
    except (TypeError, ValueError):
        width = height = 0
    try:
        duration = float((body.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    return ClipInfo(
        width=width,
        height=height,
        duration=duration,
        has_audio=any(s.get("codec_type") == "audio" for s in body.get("streams", [])),
    )


def needs_compression(info: ClipInfo | None, size: int, target_mb: int, max_width: int) -> bool:
    """Whether a clip should be re-encoded before it is stored and analysed."""
    if size > max(1, target_mb) * 1024 * 1024:
        return True
    return bool(info and info.width > max_width)


def compress(
    source: str,
    target: str,
    *,
    max_width: int = DEFAULT_MAX_WIDTH,
    max_seconds: int = DEFAULT_MAX_SECONDS,
    timeout_s: int = COMPRESS_TIMEOUT_S,
) -> bool:
    """Re-encode ``source`` into an mp4 at ``max_width``, cut at ``max_seconds``."""
    if not shutil.which("ffmpeg"):
        return False
    command = [
        "ffmpeg", "-y", "-nostdin", "-loglevel", "error",
        "-i", source,
        "-map", "0:v:0", "-map", "0:a:0?",
        "-vf", f"scale='min({max_width},iw)':-2",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ac", "1", "-ar", "16000", "-b:a", "64k",
        "-movflags", "+faststart",
    ]
    if max_seconds > 0:
        command += ["-t", str(int(max_seconds))]
    command.append(target)
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout_s)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def prepare_clip(
    source: str,
    *,
    target_mb: int = DEFAULT_TARGET_MB,
    max_width: int = DEFAULT_MAX_WIDTH,
    max_seconds: int = DEFAULT_MAX_SECONDS,
) -> PreparedClip | None:
    """The bytes to store for an uploaded clip.

    The original bytes are returned untouched when the clip is already small and
    narrow (a 256x144 cartoon needs no second lossy pass); otherwise the copy is
    re-encoded in a temporary file next to the source.
    """
    path = Path(source)
    info = probe(source)
    size = path.stat().st_size if path.is_file() else 0
    if not needs_compression(info, size, target_mb, max_width):
        return PreparedClip(
            data=path.read_bytes(),
            file_type="video/mp4",
            compressed=False,
            trimmed=False,
            seconds=float(info.duration if info else 0),
            size=size,
            width=info.width if info else 0,
            height=info.height if info else 0,
        )
    handle, temp_name = tempfile.mkstemp(prefix="clip-prepare-", suffix=".mp4", dir=str(path.parent))
    os.close(handle)
    try:
        if not compress(source, temp_name, max_width=max_width, max_seconds=max_seconds):
            return None
        produced = Path(temp_name)
        if not produced.is_file() or produced.stat().st_size == 0:
            return None
        prepared = probe(temp_name)
        return PreparedClip(
            data=produced.read_bytes(),
            file_type="video/mp4",
            compressed=True,
            trimmed=bool(prepared and max_seconds > 0 and prepared.duration >= max_seconds - 1),
            seconds=float(prepared.duration if prepared else 0),
            size=produced.stat().st_size,
            width=prepared.width if prepared else 0,
            height=prepared.height if prepared else 0,
        )
    finally:
        Path(temp_name).unlink(missing_ok=True)


def prepare_bytes(
    data: bytes,
    *,
    suffix: str = ".mp4",
    target_mb: int = DEFAULT_TARGET_MB,
    max_width: int = DEFAULT_MAX_WIDTH,
    max_seconds: int = DEFAULT_MAX_SECONDS,
) -> PreparedClip | None:
    """``prepare_clip`` for bytes that have not been written to disk yet."""
    with tempfile.TemporaryDirectory(prefix="clip-upload-") as folder:
        source = Path(folder) / ("source" + (suffix if suffix.startswith(".") else "." + suffix))
        source.write_bytes(data)
        return prepare_clip(
            str(source), target_mb=target_mb, max_width=max_width, max_seconds=max_seconds
        )
