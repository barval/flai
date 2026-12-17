"""Decide whether an uploaded file really carries a picture track.

A browser reports an `.mp4` as `audio/mp4` when another tool produced it, and
Whisper can read the audio of any video container, so the MIME type and the
extension cannot tell a clip from a soundtrack. ffprobe can: one request says
whether the file has a video stream.

Measured 2026-12-02: a clip and a song attached to one message were both treated
as audio, so the clip was transcribed (a Whisper credit line over the music) and
the request became a fresh generation instead of a mux.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import tempfile

# Containers that may hold either a picture or only sound.
VIDEO_CONTAINERS = frozenset(
    {".mp4", ".m4v", ".mov", ".avi", ".mkv", ".webm", ".ogv", ".3gp", ".mpeg", ".mpg", ".ts"}
)


def is_video_container(file_type: str | None, file_name: str | None) -> bool:
    """True when the part is a container that may carry a picture."""
    if file_type and file_type.startswith("video/"):
        return True
    return os.path.splitext(file_name or "")[1].lower() in VIDEO_CONTAINERS


def video_duration_seconds(path: str, timeout_s: float = 20) -> float | None:
    """Length of a media file in seconds, or ``None`` when ffprobe cannot say.

    Used to refuse a clip longer than the analysis ceiling before the sidecar is
    asked to generate anything. A doubtful file is not refused here; the sidecar
    has its own timeout and limit.
    """
    if not path or not shutil.which("ffprobe"):
        return None
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        return float((probe.stdout or "").strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def media_duration_seconds(data: bytes, file_name: str | None = None, timeout_s: float = 20) -> float | None:
    """Length of media bytes in seconds, or ``None`` when ffprobe cannot say.

    Used to refuse audio longer than the transcription ceiling before Whisper
    is woken. ``None`` means unanswerable and never refuses the file; the HTTP
    timeout remains the final guard.
    """
    if not data or not shutil.which("ffprobe"):
        return None
    suffix = os.path.splitext(file_name or "")[1] or ".bin"
    path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as handle:
            handle.write(data)
            path = handle.name
        return video_duration_seconds(path, timeout_s=timeout_s)
    except OSError:
        return None
    finally:
        if path:
            with contextlib.suppress(OSError):
                os.unlink(path)


def _stream_type(data: bytes, file_name: str | None, selector: str, timeout_s: float) -> bytes | None:
    """The ``codec_type`` lines of the selected stream, or ``None`` when unanswerable.

    The bytes go to a temporary file rather than a pipe: ffprobe cannot seek on
    a pipe, and an MP4 whose index sits at the end would be read as unreadable.
    """
    if not data or not shutil.which("ffprobe"):
        return None
    suffix = os.path.splitext(file_name or "")[1] or ".bin"
    path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as handle:
            handle.write(data)
            path = handle.name
        probe = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", selector,
                "-show_entries", "stream=codec_type", "-of", "csv=p=0", path,
            ],
            capture_output=True,
            timeout=timeout_s,
        )
        return probe.stdout or b""
    except Exception:  # noqa: BLE001 - a doubtful file falls back to its MIME type
        return None
    finally:
        if path:
            with contextlib.suppress(OSError):
                os.unlink(path)


def has_video_stream(data: bytes, file_name: str | None = None, timeout_s: float = 20) -> bool | None:
    """True when the bytes carry at least one video stream.

    ``None`` means the question could not be answered (no ffprobe, unreadable
    file) and the caller should fall back to the MIME type; it is never a crash.
    """
    streams = _stream_type(data, file_name, "v:0", timeout_s)
    return None if streams is None else b"video" in streams


def has_audio_stream(data: bytes, file_name: str | None = None, timeout_s: float = 20) -> bool | None:
    """True when the bytes carry a soundtrack.

    The other half of the clip question: a generated clip has a picture and no
    sound, so a container the browser calls ``audio/mp4`` may be a silent video.
    Measured 2026-12-11: such a clip was sent to Whisper, ffmpeg found no stream
    and the question failed instead of being answered from the stills.
    """
    streams = _stream_type(data, file_name, "a:0", timeout_s)
    return None if streams is None else b"audio" in streams
