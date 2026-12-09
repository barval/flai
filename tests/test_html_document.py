"""A page the person asked to keep is stored as an HTML document, not as a stub."""

import pytest

from app import db, documents_write
from app.documents_write import DocumentWriteError, read_document_text, write_document_file

pytestmark = pytest.mark.requires_db

LOGIN = "html_writer"


@pytest.fixture
def writer_env(test_app, tmp_path, monkeypatch):
    root = tmp_path / "documents"
    monkeypatch.setattr(documents_write, "_documents_root", lambda: str(root))
    # The preview routes resolve through the app config, not the writer helper.
    monkeypatch.setitem(test_app.config, "DOCUMENTS_FOLDER", str(root))
    with test_app.app_context():
        with db.get_db() as conn:
            conn.cursor().execute("DELETE FROM documents WHERE user_id = %s", (LOGIN,))
        yield root
        with db.get_db() as conn:
            conn.cursor().execute("DELETE FROM documents WHERE user_id = %s", (LOGIN,))


def test_a_page_saved_with_the_html_format_is_readable(writer_env):
    page = "<!DOCTYPE html><html><body><h1>Report</h1></body></html>"

    written = write_document_file(LOGIN, "page.html", content=page, fmt="html")
    assert written.filename == "page.html"

    read = read_document_text(LOGIN, "page.html")
    assert read.format == "html"
    assert "<h1>Report</h1>" in read.text


def test_an_html_body_under_markdown_is_still_refused(writer_env):
    with pytest.raises(DocumentWriteError) as excinfo:
        write_document_file(LOGIN, "page.md", content="<!DOCTYPE html><html></html>", fmt="md")

    assert excinfo.value.code == "html_page"


def test_a_page_name_with_another_format_is_refused(writer_env):
    with pytest.raises(DocumentWriteError) as excinfo:
        write_document_file(LOGIN, "page.html", content="plain text", fmt="txt")

    assert excinfo.value.code == "html_page"


def test_the_save_endpoint_stores_the_page(client, test_app, writer_env):
    import uuid

    session_id = str(uuid.uuid4())
    with test_app.app_context(), db.get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO chat_sessions (id, user_id, title) VALUES (%s, %s, %s)",
            (session_id, LOGIN, "html save"),
        )
        cursor.execute(
            "INSERT INTO messages (session_id, role, content) VALUES (%s, %s, %s) RETURNING id",
            (session_id, "assistant", "```html\n<!DOCTYPE html><html><body>x</body></html>\n```"),
        )
        message_id = cursor.fetchone()["id"]
    with client.session_transaction() as browser_session:
        browser_session["login"] = LOGIN
        browser_session["user_id"] = LOGIN

    response = client.post("/api/documents/from-message", json={"message_id": message_id})

    assert response.status_code == 200
    body = response.get_json()
    assert body["filename"].endswith(".html")
    assert read_document_text(LOGIN, body["filename"]).text.strip().startswith("<!DOCTYPE html>")


def test_the_save_endpoint_stores_the_clicked_block(client, test_app, writer_env):
    import uuid

    session_id = str(uuid.uuid4())
    content = (
        "```html\n<!DOCTYPE html><html><body>first page</body></html>\n```\n\n"
        "```html\n<!DOCTYPE html><html><body>second page</body></html>\n```"
    )
    with test_app.app_context(), db.get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO chat_sessions (id, user_id, title) VALUES (%s, %s, %s)",
            (session_id, LOGIN, "two pages"),
        )
        cursor.execute(
            "INSERT INTO messages (session_id, role, content) VALUES (%s, %s, %s) RETURNING id",
            (session_id, "assistant", content),
        )
        message_id = cursor.fetchone()["id"]
    with client.session_transaction() as browser_session:
        browser_session["login"] = LOGIN
        browser_session["user_id"] = LOGIN

    response = client.post(
        "/api/documents/from-message", json={"message_id": message_id, "block_index": 1}
    )

    assert response.status_code == 200
    body = response.get_json()
    stored = read_document_text(LOGIN, body["filename"]).text
    assert "second page" in stored
    assert "first page" not in stored


def test_the_preview_returns_the_source_and_opens_a_full_page(client, test_app, writer_env):
    written = write_document_file(
        LOGIN, "page.html", content="<!DOCTYPE html><html><body>preview me</body></html>", fmt="html"
    )
    with client.session_transaction() as browser_session:
        browser_session["login"] = LOGIN
        browser_session["user_id"] = LOGIN

    meta = client.get(f"/api/documents/{written.id}/preview").get_json()
    assert meta["kind"] == "html"
    assert "preview me" in meta["text"]

    full = client.get(f"/api/documents/{written.id}/preview/html")
    assert full.status_code == 200
    policy = full.headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in policy
    assert "sandbox" not in policy


def test_the_save_endpoint_refuses_an_answer_without_a_page(client, test_app, writer_env):
    import uuid

    session_id = str(uuid.uuid4())
    with test_app.app_context(), db.get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO chat_sessions (id, user_id, title) VALUES (%s, %s, %s)",
            (session_id, LOGIN, "no page"),
        )
        cursor.execute(
            "INSERT INTO messages (session_id, role, content) VALUES (%s, %s, %s) RETURNING id",
            (session_id, "assistant", "just text"),
        )
        message_id = cursor.fetchone()["id"]
    with client.session_transaction() as browser_session:
        browser_session["login"] = LOGIN
        browser_session["user_id"] = LOGIN

    response = client.post("/api/documents/from-message", json={"message_id": message_id})

    assert response.status_code == 400
