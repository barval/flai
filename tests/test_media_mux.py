"""Muxing an attached audio file without a GPU.

Two routes never touch a generator: a still image becomes a video of the audio's
length (capped by MEDIA_STILL_MAX_SECONDS) and an existing clip is muxed as is.
The commands are built by pure functions so their shape is tested without running
ffmpeg; one live check runs them in the container.
"""

import pytest

from app.media_mux import (
    build_still_command,
    build_video_command,
    video_is_mp4_compatible,
)

pytestmark = pytest.mark.unit


def test_a_still_image_becomes_a_looped_video():
    command = build_still_command("image.png", "song.mp3", "out.mp4", seconds=42)

    assert command[0] == "ffmpeg"
    assert "-loop" in command and "1" in command
    assert "-tune" in command and "stillimage" in command
    assert "libx264" in command
    assert "42" in command


def test_the_still_command_levels_the_audio():
    command = build_still_command("image.png", "song.mp3", "out.mp4", seconds=10)

    assert "loudnorm=I=-16:TP=-1.5:LRA=11" in command
    assert "-c:a" in command and "aac" in command


def test_a_second_long_clip_is_not_reencoded():
    command = build_video_command("clip.mp4", "song.mp3", "out.mp4", seconds=8, copy_video=True)

    assert "-c:v" in command
    assert command[command.index("-c:v") + 1] == "copy"
    assert "-t" in command and "8" in command


def test_a_short_soundtrack_is_looped_not_trimming_the_clip():
    command = build_video_command("clip.mp4", "song.mp3", "out.mp4", seconds=8, copy_video=True)

    assert "-stream_loop" in command
    assert command[command.index("-stream_loop") + 1] == "-1"


def test_a_vp9_clip_is_reencoded():
    assert video_is_mp4_compatible("h264") is True
    assert video_is_mp4_compatible("hevc") is True
    assert video_is_mp4_compatible("vp9") is False
    assert video_is_mp4_compatible("vp8") is False
    assert video_is_mp4_compatible("av1") is False


def test_the_mux_runs_without_a_gpu_or_a_model():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")

    assert 'if req_type == "media_mux":\n            return "fast"' in source
    assert 'if task_type == "media_mux" or req_type == "media_mux":\n            return "none"' in source
    assert "def _process_media_mux_task(" in source
