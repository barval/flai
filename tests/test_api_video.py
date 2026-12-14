# tests/test_api_video.py
"""A clip through the public API takes the same WeMM-or-frames path as the web.

The part is a FLAI extension: ``{"type": "video_url", "video_url": {"url":
"data:video/mp4;base64,…"}}`` — one per request, never together with images.
"""

import base64
from pathlib import Path

import pytest
from flask import Flask

from app.api_bridge import ApiImageRejectedError, normalize_chat_messages

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
CLIP = base64.b64encode(b"\x00\x00\x00\x18ftypmp42" + b"0" * 64).decode()
VIDEO_PART = {"type": "video_url", "video_url": {"url": f"data:video/mp4;base64,{CLIP}"}}
IMAGE_PART = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}


@pytest.fixture(autouse=True)
def _app_context():
    app = Flask(__name__)
    app.config["MAX_CHAT_IMAGES"] = 4
    app.config["MAX_DOCUMENT_SIZE_MB"] = 25
    with app.app_context():
        yield app


def test_a_clip_part_is_parsed():
    text, images, videos = normalize_chat_messages(
        [{"role": "user", "content": [{"type": "text", "text": "What happens here?"}, VIDEO_PART]}]
    )

    assert text == "What happens here?"
    assert images == []
    assert len(videos) == 1
    assert videos[0]["file_type"] == "video/mp4"
    assert videos[0]["file_data"] == CLIP


def test_one_clip_per_message():
    with pytest.raises(ApiImageRejectedError):
        normalize_chat_messages([{"role": "user", "content": [VIDEO_PART, VIDEO_PART]}])


def test_a_clip_is_not_mixed_with_images():
    with pytest.raises(ApiImageRejectedError):
        normalize_chat_messages([{"role": "user", "content": [IMAGE_PART, VIDEO_PART]}])


def test_a_non_video_data_url_is_refused():
    part = {"type": "video_url", "video_url": {"url": "data:application/pdf;base64,AAAA"}}
    with pytest.raises(ApiImageRejectedError):
        normalize_chat_messages([{"role": "user", "content": [part]}])


def test_an_oversized_clip_is_refused(_app_context):
    _app_context.config["MAX_DOCUMENT_SIZE_MB"] = 1
    big = base64.b64encode(b"0" * (1024 * 1024 + 16)).decode()
    part = {"type": "video_url", "video_url": {"url": f"data:video/mp4;base64,{big}"}}
    with pytest.raises(ApiImageRejectedError):
        normalize_chat_messages([{"role": "user", "content": [part]}])


def test_the_route_passes_the_clip_and_the_bridge_routes_it():
    route = (ROOT / "app" / "routes" / "api_v1.py").read_text(encoding="utf-8")
    assert "text, images, videos = normalize_chat_messages" in route
    assert "enqueue_chat(g.api_user, session_id, text, images, videos)" in route

    bridge = (ROOT / "app" / "api_bridge.py").read_text(encoding="utf-8")
    assert 'from app.video_mode import mode_for_request' in bridge
    assert '"wemm": "video_understand", "hybrid": "video_frames"' in bridge
    assert '"video_path": clip.get("file_path")' in bridge
