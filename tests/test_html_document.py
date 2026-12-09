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
