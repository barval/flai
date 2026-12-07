"""A download link can carry the display name the browser should use.

Measured 2026-12-02: a generated song is stored as ``<session>/<uuid>.mp3`` while
the chat shows ``music-2026-12-02_12-23-41.mp3``. A plain click saved the display
name (the anchor's ``download`` attribute), but the browser's "Save link as..."
reads the URL's last segment and offered the UUID, because the response carried
no ``Content-Disposition``. The name now travels as ``?download=`` and the server
returns it as an attachment filename, which the browser prefers over the URL.
"""

import os

import pytest

pytestmark = pytest.mark.integration


def _file_in_a_session(client, test_app):
    from app.userdb import create_user, get_user_by_login

    with test_app.app_context():
        if not get_user_by_login("downloadtest"):
            create_user("downloadtest", "pass123", "Download Test")

    client.post("/login", data={"login": "downloadtest", "password": "pass123"})
    session_id = client.post("/api/sessions/new").get_json()["id"]

    stored = f"{session_id}/3cd6e888aad049558634cc35998197af.mp3"
    path = os.path.join(test_app.config["UPLOAD_FOLDER"], stored)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(b"ID3\x04\x00\x00\x00\x00\x00\x00")
    return stored


def test_a_download_link_names_the_file_in_the_response(client, test_app):
    stored = _file_in_a_session(client, test_app)

    response = client.get(f"/api/files/{stored}?download=music-2026-12-02_12-23-41.mp3")

    assert response.status_code == 200
    disposition = response.headers.get("Content-Disposition", "")
    assert disposition.startswith("attachment")
    assert "music-2026-12-02_12-23-41.mp3" in disposition


def test_without_the_parameter_the_file_stays_inline(client, test_app):
    stored = _file_in_a_session(client, test_app)

    response = client.get(f"/api/files/{stored}")

    assert response.status_code == 200
    assert not response.headers.get("Content-Disposition", "").startswith("attachment")


def test_the_supplied_name_cannot_escape_the_upload_folder(client, test_app):
    stored = _file_in_a_session(client, test_app)

    response = client.get(f"/api/files/{stored}?download=../../etc/passwd")

    assert response.status_code == 200
    disposition = response.headers.get("Content-Disposition", "")
    assert ".." not in disposition
    assert "/etc/passwd" not in disposition
