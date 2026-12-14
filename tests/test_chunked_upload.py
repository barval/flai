# tests/test_chunked_upload.py
"""A clip arrives in 8 MB pieces, then one message names the upload id.

The helpers work on a temporary directory: no Flask, no ffmpeg.
"""

import json
import time
from pathlib import Path

import pytest

from app.chunked_upload import (
    CHUNK_SIZE,
    append_chunk,
    cleanup_stale,
    create_upload,
    discard_upload,
    finish_upload,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


def _start(tmp_path: Path, size: int = 20, name: str = "clip.mp4") -> tuple[str, str]:
    folder = str(tmp_path / "uploads")
    upload_id = create_upload(folder, user_id="alice", filename=name, declared_size=size)
    return folder, upload_id


def test_pieces_are_assembled_in_order(tmp_path):
    folder, upload_id = _start(tmp_path)
    assert append_chunk(folder, upload_id, 0, "alice", b"0123456789", CHUNK_SIZE) == 10
    assert append_chunk(folder, upload_id, 1, "alice", b"abcdefghij", CHUNK_SIZE) == 20
    finished = finish_upload(folder, upload_id, "alice")
    assert finished is not None
    path, name, mime = finished
    assert path.read_bytes() == b"0123456789abcdefghij"
    assert name == "clip.mp4"
    assert mime == "video/mp4"


def test_an_unfinished_upload_is_not_handed_over(tmp_path):
    folder, upload_id = _start(tmp_path, size=20)
    append_chunk(folder, upload_id, 0, "alice", b"0123456789", CHUNK_SIZE)
    assert finish_upload(folder, upload_id, "alice") is None


def test_out_of_order_and_oversized_pieces_are_refused(tmp_path):
    folder, upload_id = _start(tmp_path, size=10)
    with pytest.raises(ValueError):
        append_chunk(folder, upload_id, 1, "alice", b"x", CHUNK_SIZE)
    append_chunk(folder, upload_id, 0, "alice", b"0123456789", CHUNK_SIZE)
    with pytest.raises(ValueError):
        append_chunk(folder, upload_id, 1, "alice", b"overflow", CHUNK_SIZE)


def test_a_chunk_bigger_than_the_limit_is_refused(tmp_path):
    folder, upload_id = _start(tmp_path, size=10)
    with pytest.raises(ValueError):
        append_chunk(folder, upload_id, 0, "alice", b"x" * 10, max_bytes=4)


def test_another_account_cannot_finish_or_touch_the_upload(tmp_path):
    folder, upload_id = _start(tmp_path, size=10)
    append_chunk(folder, upload_id, 0, "alice", b"0123456789", CHUNK_SIZE)
    assert finish_upload(folder, upload_id, "bob") is None
    with pytest.raises(ValueError):
        append_chunk(folder, upload_id, 1, "bob", b"x", CHUNK_SIZE)
    discard_upload(folder, upload_id, "bob")
    assert finish_upload(folder, upload_id, "alice") is not None


def test_a_broken_id_never_escapes_the_chunk_root(tmp_path):
    folder, _ = _start(tmp_path)
    for bad in ("../../etc", "not-a-uuid", ""):
        assert finish_upload(folder, bad, "alice") is None
        discard_upload(folder, bad, "alice")


def test_discard_removes_the_pieces(tmp_path):
    folder, upload_id = _start(tmp_path, size=10)
    append_chunk(folder, upload_id, 0, "alice", b"0123456789", CHUNK_SIZE)
    discard_upload(folder, upload_id, "alice")
    assert finish_upload(folder, upload_id, "alice") is None


def test_old_directories_are_swept(tmp_path):
    folder, upload_id = _start(tmp_path, size=10)
    append_chunk(folder, upload_id, 0, "alice", b"0123456789", CHUNK_SIZE)
    assert cleanup_stale(folder, now=time.time() + 7 * 3600) == 1
    assert finish_upload(folder, upload_id, "alice") is None


def test_the_meta_is_not_the_users_file(tmp_path):
    folder, upload_id = _start(tmp_path, size=10)
    meta = json.loads((Path(folder) / ".chunks" / upload_id / "meta.json").read_text(encoding="utf-8"))
    assert meta["user_id"] == "alice"
    assert meta["received"] == 0


def test_the_routes_and_the_chat_agree_on_the_protocol():
    routes = (ROOT / "app" / "routes" / "uploads.py").read_text(encoding="utf-8")
    assert '@bp.route("/api/uploads/init", methods=["POST"])' in routes
    assert "/chunk" in routes
    assert 'methods=["DELETE"]' in routes
    messages = (ROOT / "app" / "routes" / "messages.py").read_text(encoding="utf-8")
    assert "finish_upload(" in messages
    assert "upload_id" in messages
    chat = (ROOT / "app" / "static" / "js" / "chat-init.js").read_text(encoding="utf-8")
    assert "CHUNKED_UPLOAD_THRESHOLD" in chat
    assert "/api/uploads/init" in chat
    assert "sendToServer(uploadId)" in chat
