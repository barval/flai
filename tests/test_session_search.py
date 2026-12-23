"""Sessions can be searched instantly and organised with groups and pins."""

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
def test_sessions_route_passes_search_and_group_filters(client):
    _login(client)
    with patch.object(db, "get_user_sessions", return_value=[]) as get_sessions:
        response = client.get("/api/sessions?q=contract&group_id=group-1")

    assert response.status_code == 200
    get_sessions.assert_called_once_with("alice", query="contract", group_id="group-1")


@pytest.mark.unit
def test_session_group_create_requires_a_name(client):
    _login(client)
    response = client.post("/api/session-groups", json={"name": " "})
    assert response.status_code == 400


@pytest.mark.unit
def test_session_group_create_rejects_a_duplicate(client):
    _login(client)
    with patch.object(db, "create_session_group", return_value=None):
        response = client.post("/api/session-groups", json={"name": "Work"})
    assert response.status_code == 400


@pytest.mark.unit
def test_session_pin_and_group_routes_update_the_owner_session(client):
    _login(client)
    with patch.object(db, "set_session_pinned", return_value=True) as pin:
        response = client.post("/api/sessions/s1/pin", json={"pinned": True})
    assert response.status_code == 200
    pin.assert_called_once_with("s1", "alice", True)
    with patch.object(db, "set_session_group", return_value=True) as move:
        response = client.post("/api/sessions/s1/group", json={"group_id": "g1"})
    assert response.status_code == 200
    move.assert_called_once_with("s1", "alice", "g1")
    assert response.get_json()["group_id"] == "g1"


@pytest.mark.unit
def test_session_group_route_requires_group_id(client):
    _login(client)
    response = client.post("/api/sessions/s1/group", json={})
    assert response.status_code == 400
    assert response.get_json()["error"]


@pytest.mark.unit
def test_session_ui_wires_search_groups_and_pinning():
    template = CHAT_HTML.read_text(encoding="utf-8")
    script = SESSIONS_JS.read_text(encoding="utf-8")
    assert 'id="session-search-input"' in template
    assert 'id="session-search-clear"' in template
    assert 'title="{{ _(\'Clear filter\') }}"' in template
    assert 'id="session-group-filter"' in template
    assert 'id="new-session-group-button"' in template
    for endpoint in ("/api/session-groups", "/group", "/pin"):
        assert endpoint in script
    assert "sessionGroupOptions" in script
    assert "pinned" in script
    for stale in ("session-folder", "sessionFolders", "folder_id", "__unfiled__"):
        assert stale not in script, stale


@pytest.mark.unit
def test_get_user_sessions_search_query_uses_fts_and_returns_organisation_fields():
    """The SQL reads the group columns and keeps the text/group filters in the same query."""
    source = (ROOT / "app" / "db.py").read_text(encoding="utf-8")
    assert "to_tsvector('simple'" in source
    assert "plainto_tsquery('simple'" in source
    assert "cs.group_id" in source
    assert "cs.pinned DESC, cs.updated_at DESC" in source
    assert "def get_session_groups" in source
    assert "def create_session_group" in source
    assert "def set_session_group" in source
    assert "session_groups" in source
    assert "def _session_search_first_match" in source
    assert "match_id" in source


@pytest.mark.unit
def test_session_search_ui_highlights_matches_without_sidebar_snippets():
    template = CHAT_HTML.read_text(encoding="utf-8")
    script = SESSIONS_JS.read_text(encoding="utf-8")
    messages = (ROOT / "app" / "static" / "js" / "chat-messages.js").read_text(encoding="utf-8")
    css = (ROOT / "app" / "static" / "css" / "chat.css").read_text(encoding="utf-8")
    assert 'id="chat-search-bar"' in template
    assert "session_search_found" in template
    for marker in ("highlightChatQuery", "applyPendingSearchHighlight", "search-hit"):
        assert marker in script, marker
    assert "highlightSessionQuery" not in script
    assert "session-match" not in script
    assert ".session-match" not in css
    assert ".session-search-clear" in css
    assert "::-webkit-search-cancel-button" in css
    assert "applyPendingSearchHighlight" in messages
    assert "mark.search-hit" in css
    queue = (ROOT / "app" / "static" / "js" / "chat-queue.js").read_text(encoding="utf-8")
    assert "sessionSearchQuery" in queue
    assert "sessionSearchResults" in queue


@pytest.mark.unit
def test_session_schema_renames_legacy_folders_to_groups():
    database = (ROOT / "app" / "database.py").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS session_groups" in database
    assert "CREATE TABLE IF NOT EXISTS session_folders" not in database
    assert "ALTER TABLE session_folders RENAME TO session_groups" in database
    assert "ALTER INDEX idx_session_folders_user_name RENAME TO idx_session_groups_user_name" in database
    assert "RENAME CONSTRAINT session_folders_pkey TO session_groups_pkey" in database
    assert "ALTER TABLE chat_sessions RENAME COLUMN folder_id TO group_id" in database
    assert "ADD COLUMN group_id TEXT" in database


@pytest.mark.unit
def test_session_actions_live_on_their_own_row_below_the_date():
    """The pin and group controls must not share the title/date rows."""
    script = SESSIONS_JS.read_text(encoding="utf-8")
    assert "session-pin-mark" not in script, "the pin is one control, not a mark plus a button"
    assert script.count("escapeHtml(pinTitle)") == 1
    block = script[script.index("const pinned = Boolean(s.pinned);"):script.index("sessionsList.innerHTML = html;")]
    assert block.index('class="session-title"') < block.index('class="session-date"')
    assert block.index('class="session-date"') < block.index('class="session-actions"')
    assert block.index("class=\"session-title\"") < block.index("delete-session-button")
    assert block.index("delete-session-button") < block.index('class="session-actions"')
    assert "</span>\n                <button class=\"delete-session-button\"" in block

    css = (ROOT / "app" / "static" / "css" / "chat.css").read_text(encoding="utf-8")
    assert ".session-pin-mark" not in css
    assert "\n.session-content {\n" not in "\n" + css, "the column layout belongs to session cards only"
    assert ".session-item .session-content {\n" in css
    content_rule = css[css.index(".session-item .session-content {\n"):]
    content_rule = content_rule[: content_rule.index("}")]
    assert "flex-direction: column;" in content_rule
    actions_rule = css[css.index(".session-actions {\n"):]
    actions_rule = actions_rule[: actions_rule.index("}")]
    assert "width: 100%;" in actions_rule
    assert ".session-group-select" in css


@pytest.mark.unit
def test_session_group_naming_is_consistent_in_user_docs():
    stale = ("session_folders", "chat_sessions.folder_id", "/api/session-folders", "All folders")
    for rel in (
        "README.md",
        "README-ru.md",
        "docs/ARCHITECTURE.md",
        "docs/ARCHITECTURE-ru.md",
        "docs/DEVELOPMENT.md",
        "docs/DEVELOPMENT-ru.md",
        "docs/ROADMAP.md",
        "docs/ROADMAP-ru.md",
        "docs/DOCUMENTS.md",
        "docs/DOCUMENTS-ru.md",
        "docs/HELP.md",
        "docs/HELP-ru.md",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8")
        for needle in stale:
            assert needle not in text, (rel, needle)
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "### Migration" in changelog
    assert "Session folders become session groups" in changelog


@pytest.mark.unit
def test_new_group_button_moved_to_the_end_of_the_group_filter():
    template = CHAT_HTML.read_text(encoding="utf-8")
    header = template[template.index("<div class=\"header-tabs\">"):template.index("<div class=\"session-toolbar\">")]
    assert 'id="new-session-group-button"' not in header
    assert 'id="new-session-button"' in header
    assert 'id="new-session-folder-button"' not in template
    row = template[template.index('<div class="session-group-filter-row">'):]
    row = row[: row.index("</div>")]
    assert row.index('id="session-group-filter"') < row.index('id="delete-session-group-button"')
    assert row.index('id="delete-session-group-button"') < row.index('id="new-session-group-button"')
    new_group = row[row.index('id="new-session-group-button"') - 10:]
    new_group = new_group[: new_group.index("</button>") + len("</button>")]
    assert 'title="{{ _(\'New group\') }}"' in new_group
    assert 'aria-label="{{ _(\'New group\') }}"' in new_group
    assert ">➕</button>" in new_group
    for stale in ("session-folder", "All folders", "__unfiled__"):
        assert stale not in template, stale


@pytest.mark.unit
def test_session_toolbar_shows_only_in_the_sessions_view_and_open_mobile_panel():
    docs_js = (ROOT / "app" / "static" / "js" / "chat-documents.js").read_text(encoding="utf-8")
    assert "document.querySelector('.session-toolbar')" in docs_js
    assert "sessionToolbar.classList.toggle('hidden', view !== 'sessions')" in docs_js
    css = (ROOT / "app" / "static" / "css" / "chat.css").read_text(encoding="utf-8")
    assert ".sessions-sidebar:not(.panel-open) .session-toolbar" in css
    assert "flex-direction: row;" in css[css.index("@media (max-width: 768px)"):]


@pytest.mark.unit
def test_session_group_selects_offer_creating_a_new_group():
    script = SESSIONS_JS.read_text(encoding="utf-8")
    assert "const NEW_GROUP_VALUE = '__new_group__';" in script
    assert "t('group_new')" in script
    assert script.count("NEW_GROUP_VALUE") >= 4, "option, filter handler and per-session handler use the sentinel"
    assert "createSessionGroupFromPrompt" in script


@pytest.mark.unit
def test_session_ui_strings_are_translated_in_both_catalogs():
    for catalog in ("en", "ru"):
        text = (ROOT / "translations" / catalog / "LC_MESSAGES" / "messages.po").read_text(encoding="utf-8")
        for msgid in (
            "Search sessions",
            "Pin session",
            "Unpin session",
            "Group",
            "All groups",
            "No group",
            "New group",
            "Delete group",
            r'Delete group \"{name}\"?',
            "Enter group name",
            "Group not found",
            "Missing group_id",
        ):
            assert f'msgid "{msgid}"' in text
    html = CHAT_HTML.read_text(encoding="utf-8")
    for key in (
        "'search_sessions'",
        "'all_groups'",
        "'No group'",
        "'Group'",
        "'group_new'",
        "'group_name_label'",
        "'group_delete_confirm'",
        "'pin_session'",
        "'unpin_session'",
    ):
        assert key in html
