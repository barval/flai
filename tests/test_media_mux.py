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


def test_the_still_command_forces_even_dimensions():
    """libx264 rejects odd width/height; a plain screenshot has both."""
    command = build_still_command("image.png", "song.mp3", "out.mp4", seconds=10)

    assert "-vf" in command
    assert any("trunc(iw/2)*2:trunc(ih/2)*2" in part for part in command)


def test_the_still_command_carries_an_explicit_duration():
    command = build_still_command("image.png", "song.mp3", "out.mp4", seconds=42)

    assert command[command.index("-t") + 1] == "42"


def test_a_clip_with_no_duration_is_not_replaced():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    body = source.split("def _add_music_to_clip(", 1)[1].split("\n    def ", 1)[0]

    assert "if clip_seconds <= 0:" in body


def test_a_long_track_is_cut_to_the_setting(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from app import media_mux

    calls = {}
    monkeypatch.setattr(media_mux, "probe_duration", lambda path: 500.0)

    def fake_run(command, **kwargs):
        calls["command"] = command
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(media_mux.subprocess, "run", fake_run)
    result = media_mux.mux_still("i.png", "a.mp3", tmp_path / "o.mp4", max_seconds=300)

    assert result == {"path": str(tmp_path / "o.mp4"), "seconds": 300.0, "truncated": True}
    assert calls["command"][calls["command"].index("-t") + 1] == "300"


def test_a_short_track_keeps_its_own_length(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from app import media_mux

    monkeypatch.setattr(media_mux, "probe_duration", lambda path: 7.5)
    monkeypatch.setattr(
        media_mux.subprocess, "run", lambda command, **kwargs: SimpleNamespace(returncode=0, stderr="")
    )
    result = media_mux.mux_still("i.png", "a.mp3", tmp_path / "o.mp4", max_seconds=300)

    assert result["seconds"] == 7.5
    assert result["truncated"] is False


def test_the_display_name_is_human_readable():
    """The stored file keeps a UUID; the name in the chat and the download is not one."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    body = source.split("def _process_media_mux_task(", 1)[1].split("\n    def ", 1)[0]

    assert 'display_name = f"video-with-audio-' in body
    assert 'file_name=display_name' in body
