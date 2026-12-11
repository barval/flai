"""A clip and a song are told apart by their streams, not by their MIME type.

Measured 2026-12-02: a browser sent an `.mp4` as `audio/mp4`, Whisper can read the
sound of any container, and the clip was transcribed while the request became a
fresh generation. ffprobe decides; the MIME type is only the fallback.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from app import media_probe

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("file_type", "file_name"),
    [("video/mp4", "clip.mp4"), ("audio/mp4", "clip.mp4"), ("application/octet-stream", "clip.mkv")],
)
def test_a_clip_container_is_recognised(file_type, file_name):
    assert media_probe.is_video_container(file_type, file_name)


@pytest.mark.parametrize(("file_type", "file_name"), [("audio/mpeg", "song.mp3"), ("audio/wav", "note.wav")])
def test_plain_audio_is_not_a_container(file_type, file_name):
    assert not media_probe.is_video_container(file_type, file_name)


def test_a_video_stream_makes_the_file_a_clip(monkeypatch):
    monkeypatch.setattr(media_probe.shutil, "which", lambda _name: "/usr/bin/ffprobe")

    def fake_run(command, capture_output, timeout):
        assert command[-1].endswith(".mp4")
        return subprocess.CompletedProcess(command, 0, stdout=b"video\n", stderr=b"")

    monkeypatch.setattr(media_probe.subprocess, "run", fake_run)

    assert media_probe.has_video_stream(b"payload", "clip.mp4") is True


def test_an_audio_only_container_is_not_a_clip(monkeypatch):
    monkeypatch.setattr(media_probe.shutil, "which", lambda _name: "/usr/bin/ffprobe")
    monkeypatch.setattr(
        media_probe.subprocess,
        "run",
        lambda command, capture_output, timeout: subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b""),
    )

    assert media_probe.has_video_stream(b"payload", "song.mp4") is False


def test_a_missing_probe_answers_none_so_the_mime_type_decides(monkeypatch):
    monkeypatch.setattr(media_probe.shutil, "which", lambda _name: None)

    assert media_probe.has_video_stream(b"payload", "clip.mp4") is None


def test_a_soundtrack_reports_an_audio_stream(monkeypatch):
    monkeypatch.setattr(media_probe.shutil, "which", lambda _name: "/usr/bin/ffprobe")

    def fake_run(command, capture_output, timeout):
        assert "a:0" in command
        return subprocess.CompletedProcess(command, 0, stdout=b"audio\n", stderr=b"")

    monkeypatch.setattr(media_probe.subprocess, "run", fake_run)

    assert media_probe.has_audio_stream(b"payload", "clip.mp4") is True


def test_a_silent_clip_reports_no_audio_stream(monkeypatch):
    monkeypatch.setattr(media_probe.shutil, "which", lambda _name: "/usr/bin/ffprobe")
    monkeypatch.setattr(
        media_probe.subprocess,
        "run",
        lambda command, capture_output, timeout: subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b""),
    )

    assert media_probe.has_audio_stream(b"payload", "clip.mp4") is False


def test_a_missing_probe_answers_none_for_the_soundtrack_question(monkeypatch):
    monkeypatch.setattr(media_probe.shutil, "which", lambda _name: None)

    assert media_probe.has_audio_stream(b"payload", "clip.mp4") is None


@pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="ffmpeg and ffprobe are not installed",
)
def test_real_files_separate_a_silent_clip_from_a_soundtrack(tmp_path):
    """The measured case: a generated 10 s clip carries no audio stream at all."""
    silent = tmp_path / "silent.mp4"
    sound = tmp_path / "sound.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=1:size=64x64:rate=5",
         "-c:v", "mpeg4", str(silent)],
        check=True,
    )
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=1:size=64x64:rate=5",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:v", "mpeg4", "-c:a", "aac", "-shortest",
         str(sound)],
        check=True,
    )

    assert media_probe.has_video_stream(silent.read_bytes(), "silent.mp4") is True
    assert media_probe.has_audio_stream(silent.read_bytes(), "silent.mp4") is False
    assert media_probe.has_audio_stream(sound.read_bytes(), "sound.mp4") is True


def test_a_broken_probe_answers_none_instead_of_raising(monkeypatch):
    monkeypatch.setattr(media_probe.shutil, "which", lambda _name: "/usr/bin/ffprobe")

    def boom(command, capture_output, timeout):
        raise OSError("ffprobe died")

    monkeypatch.setattr(media_probe.subprocess, "run", boom)

    assert media_probe.has_video_stream(b"payload", "clip.mp4") is None
