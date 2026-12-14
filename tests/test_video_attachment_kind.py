"""A lone .mp4 is a video, not a voice note.

Measured 2026-12-14: a 19 MB cartoon from a phone arrived with the MIME
audio/mp4; the ffprobe answer was unavailable at that moment, the fallback
trusted the MIME, and the file was stored as audio and only transcribed.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from app.routes.messages import _is_video_attachment, _lone_clip_stays_video

pytestmark = pytest.mark.unit


def test_a_video_first_extension_is_a_clip_when_the_probe_is_silent():
    with patch("app.media_probe.has_video_stream", return_value=None):
        assert _is_video_attachment("audio/mp4", "cartoon.mp4", b"x") is True
        assert _is_video_attachment("audio/mp4", "voice.m4a", b"x") is False
        assert _is_video_attachment("audio/webm", "voice.webm", b"x") is False


def test_a_lone_video_file_keeps_its_picture():
    with patch("app.media_probe.has_video_stream", return_value=True):
        assert _lone_clip_stays_video({"data": "x", "name": "cartoon.mp4", "type": "audio/mp4"}) is True
    with patch("app.media_probe.has_video_stream", return_value=True):
        assert _lone_clip_stays_video({"data": "x", "name": "voice.webm", "type": "audio/webm"}) is False


def test_a_sound_only_mp4_stays_audio():
    with patch("app.media_probe.has_video_stream", return_value=False):
        assert _lone_clip_stays_video({"data": "x", "name": "voice.mp4", "type": "audio/mp4"}) is False


def test_the_video_path_gives_the_transcript_a_long_budget():
    """A ten-minute cartoon exceeds the 120 s voice-note timeout."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    block = source[source.index("def _process_video_frames_task"):][:8000]
    assert "timeout_s=600" in block


def test_the_hybrid_path_has_no_wemm_duration_ceiling():
    """The 120 s cap belongs to the WeMM sidecar, not to the stills path."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app" / "queue.py").read_text(encoding="utf-8")
    block = source[source.index("def _process_video_frames_task"):][:8000]
    assert "WEMM_VIDEO_MAX_SECONDS" not in block
    assert "timeout_s=600" in block
