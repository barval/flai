"""Follow-up questions about images already present in a conversation (v14.3)."""

from __future__ import annotations

import base64
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app import session_images, tools


@pytest.mark.unit
def test_user_message_with_several_images_lists_every_one():
    row = {
        "id": 42,
        "role": "user",
        "content": json.dumps(
            [
                {"type": "text", "text": "Compare these two photos"},
                {"type": "image", "file_path": "s1/a.png", "file_name": "a.png", "file_type": "image/png"},
                {"type": "image", "file_path": "s1/b.jpg", "file_name": "b.jpg", "file_type": "image/jpeg"},
            ]
        ),
        "file_type": "image/png",
        "file_name": "a.png",
        "file_path": "s1/a.png",
        "model_type": None,
        "timestamp": "2026-12-21 10:00:00",
    }
    images = session_images.images_from_message_row(row)
    assert [image["id"] for image in images] == ["42:0", "42:1"]
    assert [image["file_name"] for image in images] == ["a.png", "b.jpg"]
    assert all(image["origin"] == "user" for image in images)
    assert all(image["caption"] == "Compare these two photos" for image in images)


@pytest.mark.unit
def test_legacy_image_part_inherits_the_row_path():
    row = {
        "id": 7,
        "role": "user",
        "content": json.dumps([{"type": "image", "file_data": "legacy"}]),
        "file_type": "image/jpeg",
        "file_name": "old.jpg",
        "file_path": "s1/old.jpg",
    }
    images = session_images.images_from_message_row(row)
    assert len(images) == 1
    assert images[0]["id"] == "7:0"
    assert images[0]["file_path"] == "s1/old.jpg"


@pytest.mark.unit
def test_generated_and_camera_messages_are_image_sources():
    generated = {
        "id": 50,
        "role": "assistant",
        "content": json.dumps({"prefix": "Image generated from request: ", "text": "a red fox"}),
        "file_type": "image/png",
        "file_name": "fox.png",
        "file_path": "s1/fox.png",
        "model_type": "image_gen",
    }
    camera = {
        "id": 51,
        "role": "assistant",
        "content": json.dumps({"prefix": "Camera snapshot: ", "text": "kitchen"}),
        "file_type": "image/jpeg",
        "file_name": "kitchen.jpg",
        "file_path": "s1/kitchen.jpg",
        "model_type": "camera",
    }
    generated_images = session_images.images_from_message_row(generated)
    camera_images = session_images.images_from_message_row(camera)
    assert generated_images[0]["origin"] == "generated"
    assert generated_images[0]["caption"] == "a red fox"
    assert generated_images[0]["id"] == "50:0"
    assert camera_images[0]["origin"] == "camera"
    assert camera_images[0]["caption"] == "kitchen"
    assert camera_images[0]["id"] == "51:0"


@pytest.mark.unit
def test_select_image_by_id_message_filename_or_default_latest():
    images = [
        {"id": "42:0", "message_id": 42, "file_name": "a.png", "file_path": "s1/a.png"},
        {"id": "45:0", "message_id": 45, "file_name": "b.jpg", "file_path": "s1/b.jpg"},
    ]
    assert session_images.select_image(images, "42:0")["id"] == "42:0"
    assert session_images.select_image(images, "45")["id"] == "45:0"
    assert session_images.select_image(images, "a.png")["id"] == "42:0"
    assert session_images.select_image(images, "")["id"] == "45:0"
    assert session_images.select_image(images, "latest")["id"] == "45:0"
    assert session_images.select_image(images, "missing.png") is None
    assert session_images.select_image([], None) is None


@pytest.mark.unit
def test_session_and_router_sections_name_the_tool_and_the_ids():
    images = [
        {
            "id": "42:0",
            "origin": "user",
            "file_name": "photo.jpg",
            "caption": "what is this?",
            "file_path": "s1/photo.jpg",
        }
    ]
    section = session_images.format_session_images_section(images, "en")
    assert "image_id=42:0" in section
    assert "photo.jpg" in section
    assert "view_image" in section
    assert "history search" in section
    hint = session_images.format_router_images_hint(images, "en")
    assert "42:0" in hint and "view_image" in hint and "never history" in hint.lower()
    assert "document search" in hint.lower()
    ru_hint = session_images.format_router_images_hint(images, "ru")
    assert "view_image" in ru_hint and "не поиск по истории" in ru_hint.lower()
    assert "поиск по документам" in ru_hint.lower()


@pytest.mark.unit
def test_load_image_bytes_is_confined_to_the_session_folder(tmp_path):
    root = tmp_path / "uploads"
    session_dir = root / "session-1"
    session_dir.mkdir(parents=True)
    (session_dir / "photo.png").write_bytes(b"png")
    other = root / "other-session"
    other.mkdir()
    (other / "secret.png").write_bytes(b"secret")
    app = SimpleNamespace(config={"UPLOAD_FOLDER": str(root)})
    entry = {"file_path": "session-1/photo.png", "scope": "session-1", "file_type": "image/png"}
    assert session_images.load_image_bytes(app, entry) == b"png"
    assert session_images.load_image_bytes(app, {"file_path": "../other-session/secret.png", "scope": "session-1"}) is None
    assert session_images.load_image_bytes(app, {"file_path": str(other / "secret.png"), "scope": "session-1"}) is None
    assert session_images.load_image_bytes(app, {"file_path": "session-1/missing.png", "scope": "session-1"}) is None
    url = session_images.image_data_url(entry, b"png")
    assert url.startswith("data:image/png;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == b"png"


class _Guard:
    def __init__(self):
        self.entries = 0
        self.exits = 0

    def __enter__(self):
        self.entries += 1
        return self

    def __exit__(self, *exc):
        self.exits += 1
        return False


class _Multimodal:
    available = True

    def __init__(self):
        self.calls = []

    def process_image_with_text(self, image_data, question, current_time_str, **kwargs):
        self.calls.append((image_data, question, current_time_str, kwargs))
        return "A cat sits on the windowsill.", None


@pytest.mark.unit
def test_view_image_calls_the_vision_model_under_the_gpu_guard(tmp_path):
    root = tmp_path / "uploads"
    session_dir = root / "session-1"
    session_dir.mkdir(parents=True)
    (session_dir / "photo.png").write_bytes(b"png")
    guard = _Guard()
    multimodal = _Multimodal()
    app = SimpleNamespace(
        config={"UPLOAD_FOLDER": str(root)},
        modules={"multimodal": multimodal},
        request_queue=SimpleNamespace(gpu_lock_guard=lambda: guard),
    )
    image = {
        "id": "42:0",
        "message_id": 42,
        "origin": "user",
        "file_path": "session-1/photo.png",
        "file_name": "photo.png",
        "file_type": "image/png",
        "scope": "session-1",
    }
    ctx = {
        "app": app,
        "user_id": "alice",
        "lang": "en",
        "current_session_id": "session-1",
        "message_text": "what is on the photo?",
    }
    with (
        patch.object(session_images, "list_session_images", return_value=[image]),
        patch("app.utils.get_current_time_in_timezone", return_value="2026-12-21 10:00"),
    ):
        result = tools._exec_view_image(ctx, "what animal is there?", "42:0")
    assert result == "A cat sits on the windowsill."
    assert guard.entries == 1 and guard.exits == 1
    assert len(multimodal.calls) == 1
    image_data, question, current_time, kwargs = multimodal.calls[0]
    assert image_data.startswith("data:image/png;base64,")
    assert question == "what animal is there?"
    assert current_time == "2026-12-21 10:00"
    assert kwargs["mode"] == "view"


@pytest.mark.unit
def test_view_image_without_images_is_a_localized_refusal():
    app = SimpleNamespace(config={"UPLOAD_FOLDER": "data/uploads"}, modules={})
    result = tools._exec_view_image(
        {"app": app, "user_id": "alice", "lang": "en", "current_session_id": "session-1"},
        "what is there?",
    )
    with patch.object(session_images, "list_session_images", return_value=[]):
        result = tools._exec_view_image(
            {"app": app, "user_id": "alice", "lang": "en", "current_session_id": "session-1"},
            "what is there?",
        )
    assert result.startswith("⚠️ ")
    assert "no images" in result.lower()


@pytest.mark.unit
def test_view_image_reports_a_miss_with_the_available_ids(tmp_path):
    app = SimpleNamespace(config={"UPLOAD_FOLDER": str(tmp_path)}, modules={})
    image = {"id": "42:0", "message_id": 42, "file_name": "photo.png", "file_path": "s/photo.png", "scope": "s"}
    with patch.object(session_images, "list_session_images", return_value=[image]):
        result = tools._exec_view_image(
            {"app": app, "user_id": "alice", "lang": "en", "current_session_id": "s"},
            "what is there?",
            "99:0",
        )
    assert result.startswith("⚠️ ")
    assert "42:0" in result and "photo.png" in result


@pytest.mark.unit
def test_view_image_resolves_a_task_image_by_file_name(tmp_path):
    root = tmp_path / "uploads"
    task_dir = root / "task-1"
    task_dir.mkdir(parents=True)
    (task_dir / "attached.jpg").write_bytes(b"jpg")
    multimodal = _Multimodal()
    app = SimpleNamespace(
        config={"UPLOAD_FOLDER": str(root)},
        modules={"multimodal": multimodal},
        request_queue=SimpleNamespace(gpu_lock_guard=lambda: _Guard()),
    )
    with patch("app.utils.get_current_time_in_timezone", return_value="now"):
        result = tools._exec_view_image(
            {
                "app": app,
                "user_id": "alice",
                "lang": "en",
                "task_id": "task-1",
                "task_images": [{"file_path": "task-1/attached.jpg", "file_name": "attached.jpg", "file_type": "image/jpeg"}],
            },
            "what is shown?",
            "attached.jpg",
        )
    assert result == "A cat sits on the windowsill."
    assert multimodal.calls[0][0].startswith("data:image/jpeg;base64,")


@pytest.mark.unit
def test_view_image_is_offered_and_survives_kernel_narrowing():
    names = [item["function"]["name"] for item in tools.get_tool_definitions("en")]
    assert tools.VIEW_IMAGE_TOOL in names
    assert tools.VIEW_IMAGE_TOOL in tools.NARROWING_EXEMPT_TOOLS
    narrowed = [item["function"]["name"] for item in tools.select_tool_definitions(("calculator",), "en")]
    assert tools.VIEW_IMAGE_TOOL in narrowed


@pytest.mark.unit
def test_the_gpu_lock_guard_is_reentrant_on_the_same_thread():
    from app.queue import RedisRequestQueue

    queue = RedisRequestQueue.__new__(RedisRequestQueue)
    queue._gpu_lock = threading.Lock()
    queue._gpu_lock_local = threading.local()
    with queue.gpu_lock_guard():
        assert queue._gpu_lock.locked()
        with queue.gpu_lock_guard():
            assert queue._gpu_lock.locked()
        assert queue._gpu_lock.locked()
    assert not queue._gpu_lock.locked()


def test_a_web_turn_keeps_the_kernel_narrowed_tools(monkeypatch):
    """A web turn has no display_text key; it must not get the full catalogue.

    Measured: the dictated-voice fallback treated every web message as dictated,
    exposing generate_music — and a question about an image generated a song.
    """
    from app.queue import _chat_tools_for_turn

    fake = [
        {"function": {"name": "view_image"}},
        {"function": {"name": "generate_music"}},
        {"function": {"name": "isolate_voice"}},
    ]

    def fake_select(selected, lang="ru"):
        if selected is None:
            return list(fake)
        return [item for item in fake if item["function"]["name"] in selected]

    monkeypatch.setattr("app.queue.select_tool_definitions", fake_select)
    web_tools = _chat_tools_for_turn({"data": {"text": "look at the image"}}, ("view_image",), "en")
    assert [item["function"]["name"] for item in web_tools] == ["view_image"]
    dictated = _chat_tools_for_turn({"data": {"display_text": ""}}, ("view_image",), "en")
    assert "isolate_voice" not in {item["function"]["name"] for item in dictated}
    assert "generate_music" in {item["function"]["name"] for item in dictated}


@pytest.mark.unit
def test_prompt_templates_route_image_follow_ups_through_view_image():
    root = Path(__file__).resolve().parents[1]
    for name in ("prompts/en/base_text.template", "prompts/ru/base_text.template"):
        text = (root / name).read_text(encoding="utf-8")
        assert "view_image" in text
    kernel = (root / "prompts/en/kernel.template").read_text(encoding="utf-8")
    assert "view_image" in kernel
    assert "never rag" in kernel.lower()
    for name in ("prompts/en/base_text.template", "prompts/ru/base_text.template"):
        assert "NOT category 5" in (root / name).read_text(encoding="utf-8") or "НЕ категория 5" in (
            root / name
        ).read_text(encoding="utf-8")
    for name in ("prompts/en/chat.template", "prompts/ru/chat.template"):
        assert "view_image" in (root / name).read_text(encoding="utf-8")
    for name in ("prompts/en/view_image.template", "prompts/ru/view_image.template"):
        assert (root / name).exists()
