"""Sessions can be searched instantly and organised with folders and pins."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from app import db

ROOT = Path(__file__).resolve().parent.parent
CHAT_HTML = ROOT / "app" / "templates" / "chat.html"
SESSIONS_JS = ROOT / "app" / "static" / "js" / "chat-sessions.js"


def _login(client):
    with client.session_transaction() as browser_session:
        browser_session["login"] = "alice"
        browser_session["user_id"] = "alice"
        browser_session["name"] = "Alice"


@pytest.mark.unit
def test_sessions_route_passes_search_and_folder_filters(client):
    _login(client)
    with patch.object(db, "get_user_sessions", return_value=[]) as get_sessions:
        response = client.get("/api/sessions?q=contract&folder_id=folder-1")

    assert response.status_code == 200
    get_sessions.assert_called_once_with("alice", query="contract", folder_id="folder-1")


@pytest.mark.unit
def test_session_folder_create_requires_a_name(client):
    _login(client)
    response = client.post("/api/session-folders", json={"name": " "})
    assert response.status_code == 400


@pytest.mark.unit
def test_session_folder_create_rejects_a_duplicate(client):
    _login(client)
    with patch.object(db, "create_session_folder", return_value=None):
        response = client.post("/api/session-folders", json={"name": "Work"})
    assert response.status_code == 400


@pytest.mark.unit
def test_session_pin_and_folder_routes_update_the_owner_session(client):
    _login(client)
    with patch.object(db, "set_session_pinned", return_value=True) as pin:
        response = client.post("/api/sessions/s1/pin", json={"pinned": True})
    assert response.status_code == 200
    pin.assert_called_once_with("s1", "alice", True)
    with patch.object(db, "set_session_folder", return_value=True) as move:
        response = client.post("/api/sessions/s1/folder", json={"folder_id": "f1"})
    assert response.status_code == 200
    move.assert_called_once_with("s1", "alice", "f1")


@pytest.mark.unit
def test_session_ui_wires_search_folders_and_pinning():
    template = CHAT_HTML.read_text(encoding="utf-8")
    script = SESSIONS_JS.read_text(encoding="utf-8")
    assert 'id="session-search-input"' in template
    assert 'id="session-folder-filter"' in template
    assert 'id="new-session-folder-button"' in template
    for endpoint in ("/api/session-folders", "/folder", "/pin"):
        assert endpoint in script
    assert "sessionFolderOptions" in script
    assert "pinned" in script


@pytest.mark.unit
def test_get_user_sessions_search_query_uses_fts_and_returns_organisation_fields():
    """The SQL reads the new columns and keeps the text/folder filters in the same query."""
    source = (ROOT / "app" / "db.py").read_text(encoding="utf-8")
    assert "to_tsvector('simple'" in source
    assert "plainto_tsquery('simple'" in source
    assert "cs.folder_id" in source
    assert "cs.pinned DESC, cs.updated_at DESC" in source


@pytest.mark.unit
def test_session_ui_strings_are_translated_in_both_catalogs():
    for catalog in ("en", "ru"):
        text = (ROOT / "translations" / catalog / "LC_MESSAGES" / "messages.po").read_text(encoding="utf-8")
        for msgid in ("Search sessions", "All folders", "Pin session", "Unpin session"):
            assert f'msgid "{msgid}"' in text
    html = CHAT_HTML.read_text(encoding="utf-8")
    for key in ("'search_sessions'", "'all_folders'", "'pin_session'", "'unpin_session'"):
        assert key in html
