# tests/test_video_attachment_preview.py
"""An attached clip is a player in the chat, not a nameless "file" chip.

The row columns drive the primary attachment; a clip-only message stored its
path in ``file_path`` but left the type and name inside the content JSON, and the
chat fell through to the generic file chip (measured 2026-12-14).
"""

import json
import re
from pathlib import Path

from app.db import _fill_primary_attachment_meta

ROOT = Path(__file__).resolve().parents[1]


def _content(parts: list[dict]) -> str:
    return json.dumps(parts, ensure_ascii=False)


def test_the_type_and_name_come_from_the_content_part():
    msg = {
        "file_path": "session/clip.mp4",
        "file_type": "",
        "file_name": "",
        "content": _content(
            [{"type": "video", "file_type": "video/mp4", "file_name": "cartoon.mp4", "file_path": "session/clip.mp4"}]
        ),
    }
    filled = _fill_primary_attachment_meta(msg)
    assert filled["file_type"] == "video/mp4"
    assert filled["file_name"] == "cartoon.mp4"


def test_a_row_that_already_has_both_is_untouched():
    msg = {
        "file_path": "session/clip.mp4",
        "file_type": "video/mp4",
        "file_name": "clip.mp4",
        "content": _content([{"type": "video", "file_type": "video/quicktime", "file_name": "other.mov"}]),
    }
    assert _fill_primary_attachment_meta(msg) == msg


def test_only_the_missing_half_is_filled():
    msg = {
        "file_path": "session/report.pdf",
        "file_type": "application/pdf",
        "file_name": "",
        "content": _content(
            [{"type": "file", "file_type": "application/pdf", "file_name": "report.pdf",
              "file_path": "session/report.pdf"}]
        ),
    }
    assert _fill_primary_attachment_meta(msg)["file_name"] == "report.pdf"


def test_a_part_with_another_path_is_not_used():
    msg = {
        "file_path": "session/clip.mp4",
        "file_type": "",
        "file_name": "",
        "content": _content([{"type": "image", "file_type": "image/png", "file_name": "shot.png", "file_path": "other/x.png"}]),
    }
    assert _fill_primary_attachment_meta(msg)["file_type"] == ""


def test_broken_content_is_left_alone():
    for content in (None, "not json", '{"type": "video"}'):
        msg = {"file_path": "session/clip.mp4", "file_type": "", "file_name": "", "content": content}
        assert _fill_primary_attachment_meta(msg)["file_type"] == ""


def test_a_new_row_stores_the_columns_itself():
    source = (ROOT / "app" / "routes" / "messages.py").read_text(encoding="utf-8")
    assert 'file_type, file_name = video_part["type"], video_part["name"]' in source


def test_the_chat_renders_an_attached_clip_as_a_player():
    js = (ROOT / "app" / "static" / "js" / "chat-messages.js").read_text(encoding="utf-8")
    # Both the collector and the extra-attachment renderer must know the part.
    assert js.count("part.type === 'video'") >= 2
    assert "video.src = partUrl" in js
    init = (ROOT / "app" / "static" / "js" / "chat-init.js").read_text(encoding="utf-8")
    assert "fileType.startsWith('video/')) type = \"video\"" in init


def test_a_chunked_clip_is_painted_before_the_server_answers():
    """The optimistic element must show the clip at once, not only after F5.

    A large clip has no base64 in the browser: the render uses a blob URL over
    the picked File, and the renderer has to accept it (measured 2026-12-15: the
    prepared clip appeared only after a reload).
    """
    chat = (ROOT / "app" / "static" / "js" / "chat-init.js").read_text(encoding="utf-8")
    assert "URL.createObjectURL(tempAttachedFile)" in chat
    assert "readExtraAttachments" in chat
    # The bubble is painted before the pieces go up: a phone clip takes minutes.
    block = chat[chat.index("isClipFile(tempAttachedFile) && tempAttachedFile.size"):][:1600]
    assert block.index("displayUserMessage(") < block.index("await uploadClipInChunks(")
    messages = (ROOT / "app" / "static" / "js" / "chat-messages.js").read_text(encoding="utf-8")
    assert "String(fileData).startsWith('blob:')" in messages
    assert "String(part.file_data || '').startsWith('blob:')" in messages


def test_only_a_recording_is_an_audio_container():
    """A .mp4 clip must not be demoted to an audio player in the optimistic render.

    The list still held mp4/mov/mkv/avi from the old lone-clip demotion, so the
    first render built an <audio> and a reload replaced it with the video player
    (measured 2026-12-14).
    """
    chat = (ROOT / "app" / "static" / "js" / "chat-init.js").read_text(encoding="utf-8")
    line = next(
        item for item in chat.splitlines() if item.startswith("const AUDIO_CONTAINER_EXTENSIONS")
    )
    for extension in ("mp4", "mov", "mkv", "avi"):
        assert f"'{extension}'" not in line
    assert "'webm'" in line and "'ogg'" in line
    assert "displayFileType(tempAttachedFile)" in chat


def test_the_reduced_notice_is_saved_after_the_user_message():
    source = (ROOT / "app" / "routes" / "messages.py").read_text(encoding="utf-8")
    user_save = re.search(r'db\.save_message\(\s*session_id,\s*"user"', source)
    assert user_save is not None
    notice_save = source.index('"assistant", pending_notice')
    assert user_save.start() < notice_save
