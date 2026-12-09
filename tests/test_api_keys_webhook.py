"""Per-account scheduler webhook: routes, masking and validation."""

import pytest

from app.userdb import create_user


@pytest.fixture
def logged_in_client(client, test_app):
    create_user(login="hookowner", password="pw-hookowner-123", name="Hook Owner")
    with client.session_transaction() as browser_session:
        browser_session["login"] = "hookowner"
        browser_session["user_id"] = "hookowner"
        browser_session["name"] = "Hook Owner"
    return client


@pytest.mark.unit
class TestWebhookSettingsRoutes:
    def test_the_endpoint_requires_a_web_login(self, client):
        assert client.get("/api-keys/webhook").status_code == 401
        assert client.post("/api-keys/webhook", json={"url": ""}).status_code == 401

    def test_a_saved_destination_is_returned_and_the_secret_is_masked(self, logged_in_client):
        saved = logged_in_client.post(
            "/api-keys/webhook",
            json={"url": "https://example.org/flai-hook", "secret": "s3cret-value"},
        )
        assert saved.status_code == 200

        body = logged_in_client.get("/api-keys/webhook").get_json()
        assert body["url"] == "https://example.org/flai-hook"
        assert body["has_secret"] is True
        assert body["masked_secret"] != "s3cret-value"
        assert "s3cret-value" not in str(body)

    def test_a_url_that_is_not_http_is_refused(self, logged_in_client):
        response = logged_in_client.post("/api-keys/webhook", json={"url": "ftp://example.org/hook"})

        assert response.status_code == 400
        assert response.get_json()["error"].startswith("⚠️ ")

    def test_an_empty_url_clears_the_destination(self, logged_in_client):
        logged_in_client.post(
            "/api-keys/webhook", json={"url": "https://example.org/hook", "secret": "s"}
        )
        logged_in_client.post("/api-keys/webhook", json={"url": "", "secret": ""})

        body = logged_in_client.get("/api-keys/webhook").get_json()
        assert body["url"] == ""
        assert body["has_secret"] is False

    def test_another_account_does_not_see_it(self, logged_in_client, test_app):
        logged_in_client.post(
            "/api-keys/webhook", json={"url": "https://example.org/owner", "secret": "s"}
        )
        create_user(login="otherhook", password="pw-otherhook-123", name="Other Hook")

        with test_app.test_client() as other_client:
            with other_client.session_transaction() as browser_session:
                browser_session["login"] = "otherhook"
                browser_session["user_id"] = "otherhook"
            body = other_client.get("/api-keys/webhook").get_json()

        assert body["url"] == ""
