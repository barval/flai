"""The chat learns about an expired session before the user presses Send."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.userdb import create_user

CHAT_INIT = Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "chat-init.js"


@pytest.fixture
def signed_in(client):
    create_user(login="sessionuser", password="pw-sessionuser-123", name="Session User")
    with client.session_transaction() as browser_session:
        browser_session.permanent = True
        browser_session["login"] = "sessionuser"
        browser_session["user_id"] = "sessionuser"
        browser_session["name"] = "Session User"
    return client


@pytest.mark.unit
def test_anonymous_poll_answers_401_with_the_expiry_flag(client):
    response = client.get("/api/session")

    assert response.status_code == 401
    assert response.get_json()["session_expired"] is True


@pytest.mark.unit
def test_signed_in_poll_names_the_account(signed_in):
    response = signed_in.get("/api/session")

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["login"] == "sessionuser"
    assert payload["session_expired"] is False


@pytest.mark.unit
def test_login_page_explains_an_expired_session(client):
    page = client.get("/login?expired=1").get_data(as_text=True)

    assert "expired" in page.lower() or "истек" in page.lower()


@pytest.mark.unit
def test_the_chat_polls_the_session_and_keeps_the_draft():
    """The poll, the draft key and the guarded redirect must stay wired together."""
    source = CHAT_INIT.read_text(encoding="utf-8")

    assert "/api/session" in source
    assert "flai:expired-draft" in source
    assert "function leaveForLogin" in source
    # Both send-path redirects must keep the draft rather than navigate directly.
    assert "window.location.href = '/login'" not in source


@pytest.mark.unit
def test_poll_does_not_extend_the_session_cookie(signed_in):
    """A GET /api/session is a liveness probe, not user activity."""
    response = signed_in.get("/api/session")

    assert response.status_code == 200
    assert "Set-Cookie" not in response.headers


@pytest.mark.unit
def test_unauthorized_send_marks_the_session_expired(client):
    response = client.post("/api/send_message", json={"message": "hello"})

    assert response.status_code == 401
    assert response.get_json()["session_expired"] is True


@pytest.mark.unit
def test_the_chat_checks_the_session_on_wake_and_before_send():
    source = CHAT_INIT.read_text(encoding="utf-8")

    assert "window.addEventListener('focus'" in source
    assert "window.addEventListener('online'" in source
    assert "window.addEventListener('pageshow'" in source
    assert "if (!(await checkSessionAlive())) return;" in source
