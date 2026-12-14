# tests/test_video_mode.py
"""Which path answers a clip: WeMM only when the card holds both models."""

from pathlib import Path

import pytest

from app.video_mode import DEFAULT_MIN_VRAM_MB, resolve_mode

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "mode,wemm,vram,ffmpeg,expected",
    [
        ("auto", True, 24576, True, "wemm"),
        ("auto", True, 16311, True, "hybrid"),
        ("auto", False, 0, True, "hybrid"),
        ("auto", False, 0, False, "text"),
        ("auto", True, 16311, False, "text"),
        ("wemm", True, 0, False, "wemm"),
        ("wemm", False, 24576, True, "text"),
        ("hybrid", True, 24576, True, "hybrid"),
        ("hybrid", False, 0, False, "text"),
        ("off", True, 24576, True, "text"),
        ("", True, 24576, True, "wemm"),
        ("AUTO", True, 16311, True, "hybrid"),
        ("nonsense", False, 0, True, "hybrid"),
    ],
)
def test_resolve_mode(mode, wemm, vram, ffmpeg, expected):
    resolved = resolve_mode(
        mode,
        wemm_configured=wemm,
        total_vram_mb=vram,
        min_vram_mb=DEFAULT_MIN_VRAM_MB,
        ffmpeg=ffmpeg,
    )
    assert resolved == expected


def test_the_threshold_setting_is_honoured():
    """A 16 GB card with a smaller chat model may still fit WeMM beside it."""
    assert (
        resolve_mode("auto", wemm_configured=True, total_vram_mb=16311, min_vram_mb=16311, ffmpeg=True)
        == "wemm"
    )


def test_the_panel_keys_exist_in_the_registry_and_the_config():
    registry = (ROOT / "app" / "settings_registry.py").read_text(encoding="utf-8")
    config = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
    for key in (
        "VIDEO_UNDERSTAND_MODE",
        "VIDEO_WEMM_MIN_VRAM_MB",
        "VIDEO_FRAMES_COUNT",
        "VIDEO_UPLOAD_TARGET_MB",
        "VIDEO_UPLOAD_MAX_WIDTH",
        "VIDEO_UPLOAD_MAX_SECONDS",
        "VIDEO_TRANSCRIPT_MAX_SECONDS",
        "MAX_CHUNKED_UPLOAD_MB",
    ):
        assert f'"{key}"' in registry, key
        assert f'app.config["{key}"]' in config, key
