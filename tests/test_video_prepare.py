# tests/test_video_prepare.py
"""An uploaded clip is stored at a usable size: re-encoded, trimmed, not kept raw.

The helpers run real ffmpeg on tiny generated clips, so the test needs ffmpeg and
skips without it.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

from app.video_prepare import needs_compression, prepare_bytes, prepare_clip, probe

pytestmark = pytest.mark.unit


def _make_clip(path: Path, seconds: int = 2, size: str = "640x360", audio: bool = True) -> Path:
    command = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=24:duration={seconds}",
    ]
    if audio:
        command += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    command += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if audio:
        command += ["-c:a", "aac", "-shortest"]
    command.append(str(path))
    subprocess.run(command, check=True, timeout=120)
    return path


needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def test_compression_is_decided_by_width_and_weight():
    from app.video_prepare import ClipInfo

    wide = ClipInfo(width=1920, height=1080, duration=5, has_audio=True)
    narrow = ClipInfo(width=256, height=144, duration=5, has_audio=True)
    assert needs_compression(wide, size=1_000, target_mb=25, max_width=480) is True
    assert needs_compression(narrow, size=1_000, target_mb=25, max_width=480) is False
    assert needs_compression(narrow, size=26 * 1024 * 1024, target_mb=25, max_width=480) is True
    # A clip whose probe failed is judged by its weight alone.
    assert needs_compression(None, size=30 * 1024 * 1024, target_mb=25, max_width=480) is True


@needs_ffmpeg
def test_probe_reads_size_duration_and_sound(tmp_path):
    clip = _make_clip(tmp_path / "in.mp4", seconds=2)
    info = probe(str(clip))
    assert info is not None
    assert (info.width, info.height) == (640, 360)
    assert 1.5 < info.duration < 3.0
    assert info.has_audio is True


@needs_ffmpeg
def test_a_wide_clip_is_reencoded_at_the_cap(tmp_path):
    clip = _make_clip(tmp_path / "wide.mp4", seconds=2)
    prepared = prepare_clip(str(clip), max_width=320, target_mb=25)
    assert prepared is not None
    assert prepared.compressed is True
    assert prepared.width <= 320
    assert prepared.size > 0
    assert prepared.data[:4] != b"" and len(prepared.data) == prepared.size


@needs_ffmpeg
def test_a_small_narrow_clip_keeps_its_bytes(tmp_path):
    clip = _make_clip(tmp_path / "narrow.mp4", seconds=2, size="256x144")
    before = clip.read_bytes()
    prepared = prepare_clip(str(clip), max_width=480, target_mb=25)
    assert prepared is not None
    assert prepared.compressed is False
    assert prepared.data == before


@needs_ffmpeg
def test_a_long_clip_is_cut_at_the_ceiling(tmp_path):
    clip = _make_clip(tmp_path / "long.mp4", seconds=4)
    prepared = prepare_clip(str(clip), max_width=320, max_seconds=1)
    assert prepared is not None
    assert prepared.trimmed is True
    assert prepared.seconds <= 2.0


@needs_ffmpeg
def test_prepare_bytes_matches_prepare_clip(tmp_path):
    clip = _make_clip(tmp_path / "bytes.mp4", seconds=1)
    from_bytes = prepare_bytes(clip.read_bytes(), suffix=".mp4", max_width=320)
    from_path = prepare_clip(str(clip), max_width=320)
    assert from_bytes is not None and from_path is not None
    assert from_bytes.compressed == from_path.compressed is True
    assert from_bytes.width == from_path.width


def test_the_route_prepares_a_clip_before_storing_it():
    source = (Path(__file__).resolve().parents[1] / "app" / "routes" / "messages.py").read_text(encoding="utf-8")
    assert "from app.video_prepare import prepare_bytes" in source
    assert "VIDEO_UPLOAD_TARGET_MB" in source
    assert "The video has been reduced to" in source


def test_the_transcript_is_capped_separately():
    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    assert 'setting("VIDEO_TRANSCRIPT_MAX_SECONDS", 900)' in source
    assert '"-t", str(transcript_window)' in source
