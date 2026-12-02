"""Muxing an existing clip with an attached audio file.

The clip is copied when mp4 can carry its codec (h264/hevc) and re-encoded when it
cannot (vp9/vp8/av1 — a browser recording). The length is the clip's, never the
audio's: a short track is looped, a long one is cut.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from app import media_mux

pytestmark = pytest.mark.unit


def _patch(monkeypatch, *, duration=6.0, codec="h264"):
    calls = {}

    monkeypatch.setattr(media_mux, "probe_duration", lambda path: duration)
    monkeypatch.setattr(media_mux, "probe_video_codec", lambda path: codec)

    def fake_run(command, **kwargs):
        calls["command"] = command
        calls["timeout"] = kwargs.get("timeout")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(media_mux.subprocess, "run", fake_run)
    return calls


def test_an_h264_clip_is_copied(monkeypatch, tmp_path):
    calls = _patch(monkeypatch, codec="h264")

    result = media_mux.mux_video_audio("in.mp4", "a.mp3", tmp_path / "out.mp4")

    assert result["reencoded"] is False
    assert calls["command"][calls["command"].index("-c:v") + 1] == "copy"


def test_a_vp9_clip_is_reencoded(monkeypatch, tmp_path):
    calls = _patch(monkeypatch, codec="vp9")

    result = media_mux.mux_video_audio("in.webm", "a.mp3", tmp_path / "out.mp4")

    assert result["reencoded"] is True
    assert calls["command"][calls["command"].index("-c:v") + 1] == "libx264"


def test_the_length_is_the_clip_not_the_audio(monkeypatch, tmp_path):
    calls = _patch(monkeypatch, duration=9.5)

    media_mux.mux_video_audio("in.mp4", "a.mp3", tmp_path / "out.mp4")

    assert calls["command"][calls["command"].index("-t") + 1] == "9.5"


def test_a_short_track_is_looped(monkeypatch, tmp_path):
    calls = _patch(monkeypatch)

    media_mux.mux_video_audio("in.mp4", "a.mp3", tmp_path / "out.mp4")

    assert calls["command"][calls["command"].index("-stream_loop") + 1] == "-1"


def test_an_unreadable_clip_is_reported(monkeypatch, tmp_path):
    _patch(monkeypatch, duration=0.0)

    with pytest.raises(media_mux.MediaMuxError):
        media_mux.mux_video_audio("in.mp4", "a.mp3", tmp_path / "out.mp4")
