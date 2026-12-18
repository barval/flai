"""Tests for authenticated self-service API key management."""

import re

import pytest

from app.api_tokens import create_api_token, list_api_tokens, verify_api_token
from app.userdb import create_user


@pytest.fixture
def logged_in_client(client, test_app):
    create_user(login="keyowner", password="pw-keyowner-123", name="Key Owner")
    with client.session_transaction() as browser_session:
        browser_session["login"] = "keyowner"
        browser_session["user_id"] = "keyowner"
        browser_session["name"] = "Key Owner"
    return client


@pytest.mark.unit
class TestApiKeyManagementRoutes:
    def test_list_requires_web_login(self, client):
        response = client.get("/api-keys/tokens")

        assert response.status_code == 401
        assert response.get_json()["error"].startswith("⚠️ ")

    def test_create_returns_secret_once_and_list_does_not_return_it(self, logged_in_client):
        created = logged_in_client.post("/api-keys/tokens", json={"name": "n8n"})

        assert created.status_code == 201
        body = created.get_json()
        assert body["token"].startswith("flai-")
        assert body["name"] == "n8n"
        assert "token_hash" not in body

        listed = logged_in_client.get("/api-keys/tokens")
        record = listed.get_json()["tokens"][0]
        assert "token" not in record
        assert "token_hash" not in record
        assert record["token_prefix"] == body["token"][:11]

    def test_revoke_is_owner_scoped(self, logged_in_client, test_app):
        token, record = create_api_token("keyowner", name="n8n")
        create_user(login="otherkey", password="pw-otherkey-123", name="Other")

        with test_app.test_client() as other_client:
            with other_client.session_transaction() as browser_session:
                browser_session["login"] = "otherkey"
            denied = other_client.post(f"/api-keys/tokens/{record['id']}/revoke")

        assert denied.status_code == 404
        assert verify_api_token(token) is not None

        revoked = logged_in_client.post(f"/api-keys/tokens/{record['id']}/revoke")
        assert revoked.status_code == 200
        assert verify_api_token(token) is None

    def test_unknown_key_revoke_is_not_found(self, logged_in_client):
        response = logged_in_client.post("/api-keys/tokens/9999/revoke")

        assert response.status_code == 404
        assert response.get_json()["error"].startswith("⚠️ ")

    def test_chat_header_renders_key_panel_for_regular_user(self, logged_in_client):
        response = logged_in_client.get("/chat")

        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'id="api-keys-panel"' in html
        assert 'id="api-keys-btn"' in html
        assert 'class="api-keys-btn"' not in html
        assert "data-delete-label=" in html
        assert "data-delete-confirm=" in html

    def test_delete_removes_only_revoked_keys(self, logged_in_client, test_app):
        token, record = create_api_token("keyowner", name="old")
        active, active_record = create_api_token("keyowner", name="active")

        refused = logged_in_client.delete(f"/api-keys/tokens/{active_record['id']}")
        assert refused.status_code == 404
        assert verify_api_token(active) is not None

        assert logged_in_client.post(f"/api-keys/tokens/{record['id']}/revoke").status_code == 200
        deleted = logged_in_client.delete(f"/api-keys/tokens/{record['id']}")
        assert deleted.status_code == 200
        assert deleted.get_json()["status"] == "deleted"
        assert verify_api_token(token) is None
        assert [item["name"] for item in list_api_tokens("keyowner")] == ["active"]

    def test_delete_is_owner_scoped(self, logged_in_client, test_app):
        _, record = create_api_token("keyowner", name="old")
        create_user(login="otherkey", password="pw-otherkey-123", name="Other")
        logged_in_client.post(f"/api-keys/tokens/{record['id']}/revoke")
        with test_app.test_client() as other_client:
            with other_client.session_transaction() as browser_session:
                browser_session["login"] = "otherkey"
            denied = other_client.delete(f"/api-keys/tokens/{record['id']}")
        assert denied.status_code == 404
        assert len(list_api_tokens("keyowner")) == 1

    def test_revoked_rows_offer_delete_in_the_ui(self):
        from pathlib import Path

        source = Path("app/static/js/api-keys.js").read_text(encoding="utf-8")
        assert "api-keys-delete" in source
        assert "method: 'DELETE'" in source

    def test_username_label_is_the_key_panel_trigger(self, logged_in_client):
        response = logged_in_client.get("/chat")

        html = response.get_data(as_text=True)
        trigger = re.search(r"<button[^>]*id=\"api-keys-btn\"[^>]*>(.*?)</button>", html, re.S)
        assert trigger is not None
        assert "Key Owner" in trigger.group(1)
        assert 'aria-controls="api-keys-panel"' in trigger.group(0)

    def test_admin_header_shows_plain_label_without_key_panel(self, client, test_app):
        create_user(login="adminkey", password="pw-adminkey-123", name="Root")
        with client.session_transaction() as browser_session:
            browser_session["login"] = "adminkey"
            browser_session["user_id"] = "adminkey"
            browser_session["name"] = "Root"
            browser_session["is_admin"] = True

        response = client.get("/admin/")

        assert response.status_code == 200
        html = response.get_data(as_text=True)
        # The admin has no profile popup at all — no Tavily / API-key blocks.
        assert 'id="api-keys-panel"' not in html
        assert 'id="tavily-section"' not in html
        # Instead of the popup trigger the header carries an inert label.
        label = re.search(r'<span[^>]*id="api-keys-btn"[^>]*>(.*?)</span>', html, re.S)
        assert label is not None
        assert "<button" not in label.group(0)
        assert "▾" not in label.group(1)
        assert "Root" not in label.group(1)
        assert "Администратор" in label.group(1) or "Administrator" in label.group(1)

    def test_key_management_post_requires_csrf_when_enabled(self, logged_in_client, test_app):
        test_app.config["WTF_CSRF_ENABLED"] = True
        response = logged_in_client.post("/api-keys/tokens", json={"name": "without-csrf"})

        assert response.status_code == 400

    def test_key_management_post_accepts_valid_csrf_token(self, logged_in_client, test_app):
        test_app.config["WTF_CSRF_ENABLED"] = True
        page = logged_in_client.get("/chat")
        csrf_match = re.search(r'<meta name="csrf-token" content="([^"]+)"', page.get_data(as_text=True))
        assert csrf_match is not None

        response = logged_in_client.post(
            "/api-keys/tokens",
            json={"name": "with-csrf"},
            headers={"X-CSRFToken": csrf_match.group(1)},
        )

        assert response.status_code == 201
        assert len(list_api_tokens("keyowner")) == 1

    def test_key_table_combines_created_and_used_into_one_two_line_column(self, logged_in_client):
        from pathlib import Path

        html = logged_in_client.get("/chat").get_data(as_text=True)
        header = re.search(r'<table class="api-keys-table">.*?</thead>', html, re.S)
        assert header is not None
        assert len(re.findall(r"<th(?:\s|>)", header.group(0))) == 4
        assert "Создан / использован" in html or "Created / used" in html
        assert "api_keys_col_created" not in html
        assert "api_keys_col_last_used" not in html

        script = Path("app/static/js/api-keys.js").read_text(encoding="utf-8")
        assert script.count("api-keys-date-line") == 2
        assert "row.append(nameCell, prefixCell, datesCell, actionCell)" in script

        css = Path("app/static/css/header-footer.css").read_text(encoding="utf-8")
        assert ".logout-container span {" not in css
        assert ".logout-container .header-row.row1 span {" in css
        assert ".api-keys-date-line { display: block; white-space: nowrap; }" in css
        assert ".api-keys-revoke { padding: 2px 8px;" in css
        assert "cursor: pointer; white-space: nowrap; }" in css
        assert "min-width: 480px" not in css
        assert ".api-keys-panel { left: 16px; overflow-x: hidden; }" in css
