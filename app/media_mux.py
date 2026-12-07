"""ffmpeg paths for a video that carries an attached audio file.

Two of the three routes never touch a generator: a still image becomes a video of
the audio's length, and an existing clip is muxed as is. Both run in the CPU lane,
so a five-minute picture does not wait behind a Wan render or evict the chat model.

The command builders are pure so their shape is testable; `mux_*` runs them.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"
STILL_FPS = 25
# Codecs mp4 can carry without re-encoding the video stream.
MP4_VIDEO_CODECS = {"h264", "hevc"}


class MediaMuxError(RuntimeError):
    """A failure the caller turns into a localized sentence."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def video_is_mp4_compatible(codec: str) -> bool:
    return (codec or "").strip().lower() in MP4_VIDEO_CODECS


def build_still_command(image: str | Path, audio: str | Path, out: str | Path, *, seconds: float) -> list[str]:
    """A looped still frame for `seconds`, with the audio carrying the length."""
    return [
        "ffmpeg", "-y", "-loglevel", "error",
        "-loop", "1", "-framerate", str(STILL_FPS), "-i", str(image),
        "-stream_loop", "-1", "-i", str(audio),
        "-map", "0:v:0", "-map", "1:a:0",
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
        "-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p", "-preset", "veryfast",
        "-c:a", "aac", "-b:a", "192k", "-af", LOUDNORM,
        "-t", f"{seconds:g}", str(out),
    ]


def build_video_command(
    video: str | Path,
    audio: str | Path,
    out: str | Path,
    *,
    seconds: float,
    copy_video: bool,
) -> list[str]:
    """The clip keeps its length; a short soundtrack is looped, a long one cut."""
    command = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", str(video),
        "-stream_loop", "-1", "-i", str(audio),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "copy" if copy_video else "libx264",
    ]
    if not copy_video:
        command += ["-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "23"]
    command += [
        "-c:a", "aac", "-b:a", "192k", "-af", LOUDNORM,
        "-t", f"{seconds:g}", str(out),
    ]
    return command


def build_clip_music_command(clip: str | Path, audio: str | Path, out: str | Path, *, seconds: float) -> list[str]:
    """A generated clip keeps its length; the soundtrack fills it (looped or cut)."""
    return [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", str(clip),
        "-stream_loop", "-1", "-i", str(audio),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-af", LOUDNORM,
        "-t", f"{seconds:g}", str(out),
    ]


def probe_duration(path: str | Path) -> float:
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            ],
            capture_output=True, text=True, timeout=30,
        )
        return float((result.stdout or "").strip() or 0)
    except Exception as exc:  # noqa: BLE001 - an unreadable file is a mux error later
        raise MediaMuxError("probe", str(exc)) from exc


def probe_video_codec(path: str | Path) -> str:
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=codec_name",
                "-of", "default=noprint_wrappers=1:nokey=1", str(path),
            ],
            capture_output=True, text=True, timeout=30,
        )
        return (result.stdout or "").strip().splitlines()[0] if result.stdout.strip() else ""
    except Exception as exc:  # noqa: BLE001
        raise MediaMuxError("probe", str(exc)) from exc


def _run(command: list[str], timeout_s: int) -> None:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        raise MediaMuxError("timeout", f"{timeout_s}s") from exc
    if result.returncode != 0:
        raise MediaMuxError("ffmpeg", (result.stderr or "").strip()[:300])


def mux_still(
    image: str | Path,
    audio: str | Path,
    out: str | Path,
    *,
    max_seconds: int,
    timeout_s: int = 300,
) -> dict[str, Any]:
    """A still picture shown for the audio's length, capped by the setting."""
    audio_seconds = probe_duration(audio)
    if audio_seconds <= 0:
        raise MediaMuxError("audio", "no duration")
    seconds = min(audio_seconds, float(max_seconds))
    _run(build_still_command(image, audio, out, seconds=seconds), timeout_s)
    return {"path": str(out), "seconds": round(seconds, 2), "truncated": audio_seconds > max_seconds}


def mux_video_audio(
    video: str | Path,
    audio: str | Path,
    out: str | Path,
    *,
    timeout_s: int = 300,
) -> dict[str, Any]:
    """The clip as is with the attached audio, cut to the clip's own length."""
    seconds = probe_duration(video)
    if seconds <= 0:
        raise MediaMuxError("video", "no duration")
    copy_video = video_is_mp4_compatible(probe_video_codec(video))
    _run(build_video_command(video, audio, out, seconds=seconds, copy_video=copy_video), timeout_s)
    return {"path": str(out), "seconds": round(seconds, 2), "reencoded": not copy_video}
