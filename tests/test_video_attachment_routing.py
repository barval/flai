# tests/test_video_attachment_routing.py
"""An attached clip takes the path its host can actually run.

WeMM only when the card holds it beside the chat model; otherwise stills plus a
Whisper transcript; a host without ffmpeg keeps the plain text turn.
"""

from pathlib import Path

import pytest

from app.video_mode import resolve_mode

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
ROUTE = (ROOT / "app" / "routes" / "messages.py").read_text(encoding="utf-8")


def test_the_route_asks_the_resolver_instead_of_deciding_on_its_own():
    assert "video_mode = mode_for_request()" in ROUTE
    assert "if video_mode == \"wemm\":" in ROUTE
    assert "elif video_mode == \"hybrid\":" in ROUTE
    # The old two-way choice is gone; a missing sidecar is no longer "text".
    assert '_wemm_configured()' not in ROUTE


def test_the_two_analysis_paths_queue_their_own_types():
    assert 'request_type = "video_understand"' in ROUTE
    assert 'request_type = "video_frames"' in ROUTE
    assert '"type": "video_frames"' in ROUTE
    assert '"type": "video_understand"' in ROUTE


def test_the_frames_payload_carries_the_clip_and_the_question():
    block = ROUTE.split('elif request_type == "video_frames":', 1)[1].split("elif request_type ==", 1)[0]
    for field in ('"video_path": video_part["path"]', '"video_type": video_part["type"]',
                  '"video_name": video_part["name"]', '"text": message_text',
                  '"current_message_id": user_message_id', '"stream": False'):
        assert field in block, field


def test_a_host_without_ffmpeg_keeps_the_text_turn():
    assert (
        resolve_mode("auto", wemm_configured=False, total_vram_mb=0, min_vram_mb=24576, ffmpeg=False)
        == "text"
    )
