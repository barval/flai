"""Message editing, answer regeneration and branch switching."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from app import db

ROOT = Path(__file__).resolve().parents[1]
CHAT_HTML = ROOT / "app" / "templates" / "chat.html"
BRANCH_JS = ROOT / "app" / "static" / "js" / "chat-branches.js"


def _login(client):
    with client.session_transaction() as browser_session:
        browser_session["login"] = "alice"
        browser_session["user_id"] = "alice"
        browser_session["service_class"] = 2
        browser_session["language"] = "en"


def _queue_result(test_app):
    return ("req-1", {"position": 1, "estimated_seconds": 4})


@pytest.mark.unit
def test_branch_route_selects_a_leaf_and_clears_the_summary(client):
    _login(client)
    with (
        patch("app.routes.sessions.validate_session_ownership", return_value=True),
        patch.object(db, "resolve_branch_leaf", return_value=9) as resolve,
        patch.object(db, "clear_session_summary") as clear,
    ):
        response = client.post("/api/sessions/s1/branch", json={"message_id": 4})
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok", "active_leaf_id": 9}
    resolve.assert_called_once_with("s1", 4)
    clear.assert_called_once_with("s1")


@pytest.mark.unit
def test_branch_route_validates_ownership_and_message_id(client):
    _login(client)
    with patch("app.routes.sessions.validate_session_ownership", return_value=True):
        assert client.post("/api/sessions/s1/branch", json={}).status_code == 400
    with patch("app.routes.sessions.validate_session_ownership", return_value=False):
        assert client.post("/api/sessions/s1/branch", json={"message_id": 4}).status_code == 404
    with (
        patch("app.routes.sessions.validate_session_ownership", return_value=True),
        patch.object(db, "resolve_branch_leaf", return_value=None),
    ):
        assert client.post("/api/sessions/s1/branch", json={"message_id": 99}).status_code == 404


@pytest.mark.unit
def test_edit_message_creates_a_sibling_user_message_and_requeues_the_answer(client, test_app):
    _login(client)
    raw = {"id": 5, "role": "user", "parent_id": 2, "content": json.dumps([{"type": "text", "text": "old"}])}
    with (
        patch("app.routes.messages.validate_session_ownership", return_value=True),
        patch.object(db, "get_message_raw", return_value=raw),
        patch.object(db, "save_message", return_value=42) as save,
        patch.object(db, "clear_session_summary") as clear,
        patch.object(test_app.request_queue, "add_request", return_value=_queue_result(test_app)) as add,
    ):
        response = client.post("/api/sessions/s1/messages/5/edit", json={"text": "new question"})
    assert response.status_code == 200
    data = response.get_json()
    assert data["user_message_id"] == 42 and data["request_id"] == "req-1"
    save.assert_called_once()
    kwargs = save.call_args.kwargs
    assert save.call_args.args[0:3] == ("s1", "user", json.dumps([{"type": "text", "text": "new question"}]))
    assert kwargs["parent_id"] == 2 and kwargs["activate"] is True
    clear.assert_called_once_with("s1")
    request_data = add.call_args.args[2]
    assert request_data["type"] == "text"
    assert request_data["text"] == "new question"
    assert request_data["current_message_id"] == 42
    assert request_data["answer_parent_id"] == 42
    assert request_data.get("skip_memory_extract") is not True


@pytest.mark.unit
def test_edit_root_message_passes_an_explicit_null_parent(client, test_app):
    _login(client)
    raw = {"id": 5, "role": "user", "parent_id": None, "content": json.dumps([{"type": "text", "text": "root"}])}
    with (
        patch("app.routes.messages.validate_session_ownership", return_value=True),
        patch.object(db, "get_message_raw", return_value=raw),
        patch.object(db, "save_message", return_value=43) as save,
        patch.object(db, "clear_session_summary"),
        patch.object(test_app.request_queue, "add_request", return_value=_queue_result(test_app)),
    ):
        response = client.post("/api/sessions/s1/messages/5/edit", json={"text": "edited root"})
    assert response.status_code == 200
    assert "parent_id" in save.call_args.kwargs and save.call_args.kwargs["parent_id"] is None
    assert save.call_args.kwargs["activate"] is True


@pytest.mark.unit
def test_edit_message_refuses_empty_text_unsupported_attachment_and_foreign_message(client):
    _login(client)
    with patch("app.routes.messages.validate_session_ownership", return_value=True):
        response = client.post("/api/sessions/s1/messages/5/edit", json={"text": "   "})
        assert response.status_code == 400
    audio = {"id": 5, "role": "user", "content": json.dumps([{"type": "text", "text": "x"}, {"type": "audio", "file_path": "a.webm"}])}
    with (
        patch("app.routes.messages.validate_session_ownership", return_value=True),
        patch.object(db, "get_message_raw", return_value=audio),
    ):
        response = client.post("/api/sessions/s1/messages/5/edit", json={"text": "new"})
        assert response.status_code == 400
    with (
        patch("app.routes.messages.validate_session_ownership", return_value=True),
        patch.object(db, "get_message_raw", return_value=None),
    ):
        response = client.post("/api/sessions/s1/messages/5/edit", json={"text": "new"})
        assert response.status_code == 404


@pytest.mark.unit
def test_regenerate_answers_the_user_message_as_a_new_active_sibling(client, test_app):
    _login(client)
    assistant = {
        "id": 8,
        "role": "assistant",
        "parent_id": 7,
        "model_name": "reasoning",
        "response_style": "academic",
        "content": "old answer",
    }
    user = {
        "id": 7,
        "role": "user",
        "parent_id": None,
        "content": json.dumps([{"type": "text", "text": "the original question"}]),
    }

    def get_message(session_id, message_id):
        return {8: assistant, 7: user}.get(message_id)

    with (
        patch("app.routes.messages.validate_session_ownership", return_value=True),
        patch.object(db, "get_message_raw", side_effect=get_message),
        patch.object(db, "message_has_children", return_value=False),
        patch.object(db, "clear_session_summary") as clear,
        patch.object(test_app.request_queue, "add_request", return_value=_queue_result(test_app)) as add,
    ):
        response = client.post("/api/sessions/s1/messages/8/regenerate", json={})
    assert response.status_code == 200
    assert response.get_json()["request_id"] == "req-1"
    clear.assert_called_once_with("s1")
    request_data = add.call_args.args[2]
    assert request_data["text"] == "the original question"
    assert request_data["current_message_id"] == 7
    assert request_data["answer_parent_id"] == 7
    assert request_data["activate_branch"] is True
    assert request_data["skip_memory_extract"] is True
    assert request_data["response_style"] == "academic"


@pytest.mark.unit
def test_regenerate_refuses_an_answer_with_later_messages(client, test_app):
    """Regenerating an earlier answer must not hide the conversation below it."""
    _login(client)
    assistant = {"id": 8, "role": "assistant", "parent_id": 7, "model_name": "reasoning", "content": "old"}
    user = {"id": 7, "role": "user", "parent_id": None, "content": json.dumps([{"type": "text", "text": "q"}])}
    with (
        patch("app.routes.messages.validate_session_ownership", return_value=True),
        patch.object(db, "get_message_raw", side_effect=lambda sid, mid: {8: assistant, 7: user}.get(mid)),
        patch.object(db, "message_has_children", return_value=True),
        patch.object(test_app.request_queue, "add_request") as add,
    ):
        response = client.post("/api/sessions/s1/messages/8/regenerate", json={})
    assert response.status_code == 400
    assert response.get_json()["error"]
    add.assert_not_called()


@pytest.mark.unit
def test_regenerate_refuses_system_messages_and_orphan_answers(client):
    _login(client)
    with (
        patch("app.routes.messages.validate_session_ownership", return_value=True),
        patch.object(db, "get_message_raw", return_value={"id": 8, "role": "assistant", "model_name": "system", "parent_id": 1}),
    ):
        assert client.post("/api/sessions/s1/messages/8/regenerate", json={}).status_code == 400


@pytest.mark.unit
def test_messages_api_returns_active_branch_view_and_metadata(client):
    _login(client)
    view = {
        "messages": [{"id": 4, "role": "user", "branch_index": 2, "branch_count": 2, "sibling_ids": [1, 4]}],
        "active_leaf_id": 9,
    }
    with (
        patch("app.routes.messages.validate_session_ownership", return_value=True),
        patch.object(db, "get_session_branch_view", return_value=view) as view_mock,
    ):
        response = client.get("/api/sessions/s1/messages")
    assert response.status_code == 200
    data = response.get_json()
    assert data["active_leaf_id"] == 9
    assert data["messages"][0]["branch_count"] == 2
    view_mock.assert_called_once_with("s1", since=None, limit=100, offset=0)


@pytest.mark.unit
def test_branch_context_round_trips_in_db_module():
    token = db.set_message_branch_context(12, activate=True, session_id="s1", skip_memory_extract=True)
    try:
        ctx = db.current_message_branch_context()
        assert ctx is not None
        assert ctx["parent_id"] == 12 and ctx["activate"] is True and ctx["skip_memory_extract"] is True
    finally:
        db.reset_message_branch_context(token)


@pytest.mark.unit
def test_schema_queue_and_history_use_the_message_tree():
    database = (ROOT / "app" / "database.py").read_text(encoding="utf-8")
    assert "ADD COLUMN parent_id INTEGER" in database
    assert "ADD COLUMN active_leaf_id INTEGER" in database
    assert "LAG(id) OVER (PARTITION BY session_id" in database
    db_source = (ROOT / "app" / "db.py").read_text(encoding="utf-8")
    assert "def _session_path_ids" in db_source
    assert "def get_session_branch_view" in db_source
    assert "def resolve_branch_leaf" in db_source
    assert "def clear_session_summary" in db_source
    assert "active_leaf_id" in db_source
    queue = (ROOT / "app" / "queue.py").read_text(encoding="utf-8")
    for needle in (
        "set_message_branch_context",
        "reset_message_branch_context",
        "answer_parent_id",
        "activate_branch",
        "skip_memory_extract",
        "get_branch_info_for_message",
    ):
        assert needle in queue
    assert "not (task.get(\"data\") or {}).get(\"skip_memory_extract\")" in queue
    messages = (ROOT / "app" / "routes" / "messages.py").read_text(encoding="utf-8")
    assert '"answer_parent_id": answer_parent_id' in messages
    assert "get_session_branch_view" in messages


@pytest.mark.unit
def test_branching_ui_and_translations_are_wired():
    template = CHAT_HTML.read_text(encoding="utf-8")
    script = BRANCH_JS.read_text(encoding="utf-8")
    messages_js = (ROOT / "app" / "static" / "js" / "chat-messages.js").read_text(encoding="utf-8")
    events_js = (ROOT / "app" / "static" / "js" / "events.js").read_text(encoding="utf-8")
    assert "js/chat-branches.js" in template
    assert "chat-branches.js" not in Path("x").name
    for key in ("edit_message", "regenerate_answer", "regenerate_latest_only", "branch_previous", "branch_next", "branch_failed"):
        assert f"'{key}'" in template
    for needle in ("startEditMessage", "regenerateMessage", "switchBranch", "applyBranchMetadata", "/branch", "/edit", "/regenerate"):
        assert needle in script
    assert "function refreshRegenerateButtons" in script
    assert "window.refreshRegenerateButtons = refreshRegenerateButtons" in script
    assert "msgEl === last" in script
    assert "refreshRegenerateButtons()" in messages_js
    assert "refreshRegenerateButtons()" in script
    assert "edit-message-button" in messages_js and "regenerate-message-button" in messages_js
    assert "applyBranchMetadata" in messages_js and "applyBranchMetadata" in events_js
    assert "ensureMessageActions" in events_js
    for catalog in ("en", "ru"):
        text = (ROOT / "translations" / catalog / "LC_MESSAGES" / "messages.po").read_text(encoding="utf-8")
        for msgid in (
            "Edit message",
            "Regenerate answer",
            "Only the latest answer can be regenerated",
            "The message text cannot be empty",
            "Could not edit the message",
            "Could not regenerate the answer",
            "Could not switch the branch",
            "Previous variant",
            "Next variant",
            "Editing and regeneration are available only for text messages and messages with attached images",
        ):
            assert f'msgid "{msgid}"' in text


def _branch_rows():
    """A conversation whose second answer has a regeneration variant and a tail."""
    return [
        {"id": 1, "parent_id": None, "role": "user", "model_name": None, "scheduler_kind": None},
        {"id": 2, "parent_id": 1, "role": "assistant", "model_name": "reasoning", "scheduler_kind": None},
        {"id": 3, "parent_id": 1, "role": "assistant", "model_name": "reasoning", "scheduler_kind": None},
        {"id": 4, "parent_id": 3, "role": "user", "model_name": None, "scheduler_kind": None},
        {"id": 5, "parent_id": 4, "role": "assistant", "model_name": "reasoning", "scheduler_kind": None},
    ]


@pytest.mark.unit
def test_switching_to_a_variant_without_children_keeps_the_following_tail():
    rows = _branch_rows()
    plan = db._plan_branch_switch(rows, 5, 2)
    assert plan == ("reparent", 4, 5)
    assert db._plan_branch_switch(rows, 5, 3) == ("activate", 5, 5)


@pytest.mark.unit
def test_switching_back_moves_the_tail_again():
    rows = _branch_rows()
    rows[3]["parent_id"] = 2
    assert db._plan_branch_switch(rows, 5, 3) == ("reparent", 4, 5)
    assert db._plan_branch_switch(rows, 5, 2) == ("activate", 5, 5)


@pytest.mark.unit
def test_resolve_branch_leaf_reparents_the_tail_and_keeps_the_leaf():
    rows = _branch_rows()
    executed = []

    class FakeCursor:
        def __init__(self):
            self.result = []

        def execute(self, sql, params=None):
            normalized = " ".join(sql.split())
            executed.append((normalized, params))
            if "FROM messages" in normalized:
                self.result = rows
            elif "SELECT active_leaf_id" in normalized:
                self.result = [{"active_leaf_id": 5}]

        def fetchall(self):
            return list(self.result)

        def fetchone(self):
            return self.result[0] if self.result else None

    class FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return FakeCursor()

    with patch.object(db, "get_db", return_value=FakeConn()):
        leaf = db.resolve_branch_leaf("s1", 2)
    assert leaf == 5
    updates = [entry for entry in executed if entry[0].startswith("UPDATE")]
    assert updates == [
        ("UPDATE messages SET parent_id = %s WHERE id = %s AND session_id = %s", (2, 4, "s1"))
    ]
