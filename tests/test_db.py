# tests/test_db.py
"""Integration tests for database functions."""

import uuid
from contextlib import nullcontext
from datetime import datetime
from unittest.mock import Mock, patch

import pytest

pytestmark = pytest.mark.requires_db


def generate_unique_name(prefix="test"):
    """Generate unique name for test isolation."""
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


@pytest.mark.unit
def test_get_user_documents_returns_recognition_and_embedding_models(test_app):
    from app.db import get_user_documents

    row = {
        "id": "doc-1",
        "filename": "scan.pdf",
        "file_size": 1234,
        "file_ext": ".pdf",
        "file_path": "user/scan.pdf",
        "uploaded_at": None,
        "index_status": "indexed",
        "indexed_at": datetime(2026, 9, 23, 10, 0, 5),
        "indexing_started_at": datetime(2026, 9, 23, 10, 0, 0),
        "embedding_model": "bge-m3-Q8_0.gguf",
        "description_model": "Qwen3VL-8B.gguf",
    }
    cursor = Mock()
    cursor.fetchall.return_value = [row]
    connection = Mock()
    connection.cursor.return_value = cursor

    with test_app.app_context(), patch("app.db.get_db", return_value=nullcontext(connection)):
        documents = get_user_documents("user")

    query = cursor.execute.call_args.args[0]
    assert "embedding_model" in query
    assert "description_model" in query
    assert documents[0]["embedding_model"] == "bge-m3-Q8_0.gguf"
    assert documents[0]["description_model"] == "Qwen3VL-8B.gguf"
    assert documents[0]["processing_time"] == 5


@pytest.mark.integration
def test_visual_bible_columns_roundtrip(test_app):
    """visual_bible columns persist and parse back (jsonb dict + booleans)."""
    from app.tasks import store

    with test_app.app_context():
        task_id = store.create_task(
            user_id=generate_unique_name("vb_user"),
            task_class=5,
            title=generate_unique_name("vb_task"),
            lang="en",
            response_style="neutral",
        )
        store.update_task(
            task_id,
            visual_bible={"style": "watercolor"},
            visual_bible_attempted=True,
            visual_bible_stale=True,
        )
        row = store.get_task(task_id)
        assert row["visual_bible"] == {"style": "watercolor"}
        assert row["visual_bible_attempted"] is True
        assert row["visual_bible_stale"] is True


@pytest.mark.integration
class TestDatabase:
    """Test database operations."""

    def test_create_session(self, test_app):
        """Test creating a session."""
        username = generate_unique_name()
        with test_app.app_context():
            from app.db import create_session, get_user_sessions

            # Create session
            session_id = create_session(username, title="Test Session")

            # Verify session was created
            sessions = get_user_sessions(username)
            assert len(sessions) >= 1
            assert any(s["id"] == session_id for s in sessions)

    def test_save_and_get_messages(self, test_app):
        """Test saving and retrieving messages."""
        username = generate_unique_name()
        with test_app.app_context():
            from app.db import create_session, get_session_messages, save_message

            # Create session
            session_id = create_session(username, title="Message Test")

            # Save messages
            save_message(session_id, "user", "Hello")
            save_message(session_id, "assistant", "Hi there")

            # Get messages
            messages = get_session_messages(session_id)
            assert len(messages) == 2
            assert messages[0]["role"] == "user"
            assert messages[1]["role"] == "assistant"

    def test_save_message_with_token_counts(self, test_app):
        """Token counters (prompt/completion) survive a save+get roundtrip."""
        username = generate_unique_name()
        with test_app.app_context():
            from app.db import create_session, get_session_messages, save_message

            session_id = create_session(username, title="Token Test")
            save_message(
                session_id,
                "assistant",
                "Answer text",
                model_name="gpt-oss-20b",
                completion_tokens=120,
                prompt_tokens=3401,
                model_type="reasoning",
            )

            messages = get_session_messages(session_id)
            assert len(messages) == 1
            assert messages[0]["prompt_tokens"] == 3401
            assert messages[0]["completion_tokens"] == 120

    def test_save_message_with_file(self, test_app):
        """Test saving message with file attachment."""
        username = generate_unique_name()
        with test_app.app_context():
            from app.db import create_session, get_session_messages, save_message

            # Create session
            session_id = create_session(username, title="File Test")

            # Save message with file
            save_message(
                session_id,
                "user",
                "Check this image",
                file_data="base64data",
                file_type="image/jpeg",
                file_name="test.jpg",
                file_path="testuser/test.jpg",
            )

            # Get messages
            messages = get_session_messages(session_id)
            assert len(messages) == 1
            assert messages[0]["file_name"] == "test.jpg"
            assert messages[0]["file_type"] == "image/jpeg"

    def test_delete_session_and_messages(self, test_app):
        """Test deleting session and its messages."""
        username = generate_unique_name()
        with test_app.app_context():
            from app.db import create_session, delete_session_and_messages, get_session_messages, save_message

            # Create session with messages
            session_id = create_session(username, title="Delete Test")
            save_message(session_id, "user", "Message 1")
            save_message(session_id, "assistant", "Message 2")

            # Delete session
            result = delete_session_and_messages(session_id, username)
            assert result is True

            # Verify messages were deleted
            messages = get_session_messages(session_id)
            assert len(messages) == 0

    def test_delete_session_removes_extra_image_files(self, test_app):
        """Session deletion removes every image file referenced in content JSON.

        Multi-attachment chat stores images 2..N only inside the content JSON
        (the file_path column holds the first image alone) — the deletion
        routine must unlink those files too and subtract them from the user
        storage counter.
        """
        username = generate_unique_name()
        with test_app.app_context():
            import json as _json
            import os as _os

            from app.db import create_session, delete_session_and_messages, save_message

            upload_folder = test_app.config["UPLOAD_FOLDER"]
            sess_dir = _os.path.join(upload_folder, "sess-test")
            _os.makedirs(sess_dir, exist_ok=True)
            paths = []
            for name in ("a.png", "b.png", "c.png"):
                p = _os.path.join(sess_dir, name)
                with open(p, "wb") as f:
                    f.write(b"x" * 10)
                paths.append(p)

            content = _json.dumps(
                [
                    {"type": "text", "text": "compare"},
                    {
                        "type": "image",
                        "file_data": None,
                        "file_type": "image/png",
                        "file_name": "a.png",
                        "file_path": "sess-test/a.png",
                    },
                    {
                        "type": "image",
                        "file_data": None,
                        "file_type": "image/png",
                        "file_name": "b.png",
                        "file_path": "sess-test/b.png",
                    },
                    {
                        "type": "image",
                        "file_data": None,
                        "file_type": "image/png",
                        "file_name": "c.png",
                        "file_path": "sess-test/c.png",
                    },
                ]
            )
            session_id = create_session(username, title="Extra files test")
            save_message(session_id, "user", content, file_path="sess-test/a.png")

            result = delete_session_and_messages(session_id, username, upload_folder=upload_folder)
            assert result is True
            for p in paths:
                assert not _os.path.exists(p), f"file must be deleted from disk: {p}"


@pytest.mark.unit
def test_get_user_sessions_token_totals(test_app):
    """Per-session SUMs of prompt/completion tokens appear in the session list.

    The session card renders ``[↑out ↓in]`` from these two fields, so the
    backend must return them summed across every message of the session.
    """
    username = generate_unique_name()
    with test_app.app_context():
        from app.db import create_session, get_user_sessions, save_message

        session_id = create_session(username, title="Token Sums")
        save_message(session_id, "assistant", "first", completion_tokens=120, prompt_tokens=3401, model_type="chat")
        save_message(session_id, "assistant", "second", completion_tokens=30, prompt_tokens=500, model_type="chat")

        sessions = get_user_sessions(username)
        target = next(s for s in sessions if s["id"] == session_id)
        assert target["message_count"] == 2
        assert target["total_prompt_tokens"] == 3901
        assert target["total_completion_tokens"] == 150


@pytest.mark.unit
def test_get_session_recent_history_is_newest_excluding_current(test_app):
    """Router context helper returns the tail and drops the current message."""
    from app.db import get_session_recent_history

    sequence = [
        {"id": 5, "role": "assistant", "content": "ok"},
        {"id": 4, "role": "user", "content": "мы смотрели снимки с камер?"},
        {"id": 3, "role": "assistant", "content": "Снимок с камеры: коридор"},
        {"id": 2, "role": "user", "content": "покажи коридор"},
        {"id": 1, "role": "user", "content": "привет"},
    ]
    with test_app.app_context():
        connection = Mock()
        cursor = connection.cursor.return_value
        cursor.fetchall.return_value = sequence
        with patch("app.db.get_db", return_value=nullcontext(connection)):
            result = get_session_recent_history("s1", limit=3, exclude_message_id=4)
    ids = [m["id"] for m in result]
    assert ids == [2, 3, 5]


@pytest.mark.unit
def test_get_session_recent_history_skips_generation_marker_pairs(test_app):
    """user+assistant pairs ending with a generation marker are dropped,
    exactly like get_session_text_history, so the router never copies old
    markers into new responses."""
    from app.db import get_session_recent_history

    sequence = [
        {"id": 6, "role": "user", "content": "что было дальше?"},
        {"id": 5, "role": "assistant", "content": "[-VIDEO-] create a clip"},
        {"id": 4, "role": "user", "content": "сделай видео"},
        {"id": 3, "role": "assistant", "content": "Мы выбирали ламинат"},
        {"id": 2, "role": "user", "content": "какой ламинат лучше?"},
        {"id": 1, "role": "user", "content": "привет"},
    ]
    with test_app.app_context():
        connection = Mock()
        cursor = connection.cursor.return_value
        cursor.fetchall.return_value = sequence
        with patch("app.db.get_db", return_value=nullcontext(connection)):
            result = get_session_recent_history("s1", limit=10)
    ids = [m["id"] for m in result]
    # Pair (4,5) is dropped (assistant answered with [-VIDEO-]); 3 and 2 survive.
    assert ids == [1, 2, 3, 6]


@pytest.mark.requires_db
def test_a_saved_message_keeps_its_context_tokens(test_app):
    """context_tokens is the newest LLM call's prompt (the context badge), and
    prompt_tokens stays the billed sum of every call in the request."""
    from app.db import create_session, get_session_messages, save_message

    with test_app.app_context():
        session_id = create_session(generate_unique_name("ctx"))
        save_message(
            session_id,
            "assistant",
            "answer",
            prompt_tokens=12_204,
            completion_tokens=900,
            context_tokens=8_031,
            model_type="universal",
        )

        saved = get_session_messages(session_id)
    row = saved[-1]
    assert row["prompt_tokens"] == 12_204
    assert row["context_tokens"] == 8_031
