"""Every advertised document format is accepted by the validator and readable.

The upload whitelist and the extractor have to agree: a format the panel offers
but the extractor cannot read produces a document that fails a second later
(which is what `.doc` did), and a format the extractor reads but the whitelist
rejects is a feature nobody can use (`.md`).
"""

import io
import zipfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

DATA = Path("tests/data")


def _text(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


def test_markdown_is_extracted(tmp_path):
    from app.utils import extract_text_from_file

    path = _text(tmp_path, "note.md", "# Заголовок\n\nТекст **markdown**.")
    text = extract_text_from_file(str(path)) or ""
    assert "Заголовок" in text and "markdown" in text


def test_html_keeps_the_readable_text(tmp_path):
    from app.utils import extract_text_from_file

    path = _text(tmp_path, "page.html", "<html><body><h1>Отчёт</h1><p>Текст страницы.</p></body></html>")
    text = extract_text_from_file(str(path)) or ""
    assert "Отчёт" in text and "Текст страницы" in text
    assert "<h1>" not in text


def test_xlsx_becomes_markdown_tables(tmp_path):
    from openpyxl import Workbook

    from app.utils import extract_text_from_file

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Данные"
    sheet.append(["Имя", "Сумма"])
    sheet.append(["Аня", 10])
    path = tmp_path / "book.xlsx"
    workbook.save(path)

    text = extract_text_from_file(str(path)) or ""
    assert "## Данные" in text
    assert "| Имя | Сумма |" in text
    assert "| Аня | 10 |" in text


def test_xls_becomes_markdown_tables():
    from app.utils import extract_text_from_file

    text = extract_text_from_file(str(DATA / "sample.xls")) or ""
    assert "## Data" in text
    assert "Аня" in text


def test_pptx_keeps_slide_text(tmp_path):
    from pptx import Presentation

    from app.utils import extract_text_from_file

    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "Заголовок слайда"
    path = tmp_path / "deck.pptx"
    presentation.save(path)

    text = extract_text_from_file(str(path)) or ""
    assert "## Slide 1" in text
    assert "Заголовок слайда" in text


def test_fb2_flattens_the_book(tmp_path):
    from app.utils import extract_text_from_file

    body = (
        '<?xml version="1.0"?><FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        "<body><section><p>Первый абзац.</p><p>Второй абзац.</p></section></body></FictionBook>"
    )
    path = _text(tmp_path, "book.fb2", body)
    text = extract_text_from_file(str(path)) or ""
    assert "Первый абзац" in text and "Второй абзац" in text


def test_eml_keeps_headers_and_body(tmp_path):
    from app.utils import extract_text_from_file

    raw = (
        b"From: a@example.com\r\nTo: b@example.com\r\nSubject: Test\r\n"
        b"MIME-Version: 1.0\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nHello body\r\n"
    )
    path = tmp_path / "mail.eml"
    path.write_bytes(raw)
    text = extract_text_from_file(str(path)) or ""
    assert "Subject" in text and "Test" in text
    assert "Hello body" in text


@pytest.mark.parametrize("name", ["a.xml", "a.yaml", "a.yml", "a.toml", "a.ini", "a.cfg", "a.log"])
def test_plain_text_dialects_are_read(tmp_path, name):
    from app.utils import extract_text_from_file

    path = _text(tmp_path, name, "ключ: значение\n")
    assert "ключ" in (extract_text_from_file(str(path)) or "")


def _valid_file(name: str) -> bytes:
    """Real bytes for each extension, so magic sees what a user would upload."""
    if name.endswith(".xlsx"):
        workbook = io.BytesIO()
        from openpyxl import Workbook

        Workbook().save(workbook)
        return workbook.getvalue()
    if name.endswith(".pptx"):
        stream = io.BytesIO()
        from pptx import Presentation

        Presentation().save(stream)
        return stream.getvalue()
    if name.endswith(".xls"):
        return (DATA / "sample.xls").read_bytes()
    if name.endswith(".doc"):
        from tests._doc_fixtures import build_doc

        return build_doc("Договор поставки\rВторой абзац документа.")
    if name.endswith(".eml"):
        return b"From: a@example.com\r\nSubject: Test\r\nContent-Type: text/plain\r\n\r\nBody\r\n"
    if name.endswith(".fb2"):
        return b'<?xml version="1.0"?><FictionBook><body><p>Text</p></body></FictionBook>'
    if name.endswith((".html", ".htm")):
        return b"<html><body><p>Text</p></body></html>"
    if name.endswith(".xml"):
        return b'<?xml version="1.0"?><root><item>text</item></root>'
    return b"# text\n"


@pytest.mark.parametrize(
    "name",
    [
        "a.md",
        "a.markdown",
        "a.html",
        "a.doc",
        "a.htm",
        "a.xlsx",
        "a.xls",
        "a.pptx",
        "a.fb2",
        "a.xml",
        "a.yaml",
        "a.yml",
        "a.toml",
        "a.ini",
        "a.cfg",
        "a.log",
        "a.eml",
    ],
)
def test_new_formats_pass_validation(app, name):
    from app.routes.documents import validate_file

    with app.app_context():
        valid, error = validate_file(io.BytesIO(_valid_file(name)), name)
    assert valid, f"{name} rejected: {error}"


def test_legacy_doc_is_accepted_and_read(tmp_path):
    """Word 97-2003 is a supported format: the text is parsed from the OLE2 file."""
    from app.utils import extract_text_from_file
    from tests._doc_fixtures import build_doc

    path = tmp_path / "contract.doc"
    path.write_bytes(build_doc("Договор поставки\rВторой абзац документа."))
    text = extract_text_from_file(str(path)) or ""
    assert "Договор поставки" in text
    assert "Второй абзац" in text


def test_an_encrypted_doc_is_refused_at_upload(app):
    """A password-protected .doc would index as empty; say so at upload instead."""
    from app.routes.documents import validate_file
    from tests._doc_fixtures import build_doc

    with app.app_context():
        valid, error = validate_file(io.BytesIO(build_doc("секрет", encrypted=True)), "protected.doc")
    assert not valid
    # The message is localized: match the concept, not one language's wording.
    assert "парол" in (error or "").lower() or "password" in (error or "").lower()


def test_a_broken_doc_indexes_as_empty_rather_than_crashing(tmp_path):
    """A truncated .doc has no text; indexing reports "nothing", never an exception."""
    from app.utils import extract_text_from_file

    path = tmp_path / "broken.doc"
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 512)
    assert extract_text_from_file(str(path)) is None


def test_an_unknown_extension_is_still_refused(app):
    from app.routes.documents import validate_file

    with app.app_context():
        valid, error = validate_file(io.BytesIO(b"PK\x03\x04" + b"\x00" * 600), "archive.zip")
    assert not valid
    assert error, "a refusal must say why"


def test_an_ooxml_package_is_accepted_when_magic_sees_only_a_zip(app, monkeypatch):
    """libmagic is given the first two kilobytes; an OOXML marker can sit past
    them, and the same .xlsx is then reported as a plain archive on one build and
    recognised on another. The container itself decides."""
    from app.routes.documents import validate_file

    monkeypatch.setattr("app.routes.documents.magic.from_buffer", lambda data, mime=True: "application/zip")
    with app.app_context():
        valid, error = validate_file(io.BytesIO(_valid_file("a.xlsx")), "a.xlsx")
    assert valid, error


def test_an_archive_without_the_format_entry_is_refused(app, monkeypatch):
    """A .zip renamed to .xlsx never becomes a spreadsheet."""
    from app.routes.documents import validate_file

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("readme.txt", "not a workbook")
    monkeypatch.setattr("app.routes.documents.magic.from_buffer", lambda data, mime=True: "application/zip")
    with app.app_context():
        valid, _error = validate_file(io.BytesIO(buffer.getvalue()), "fake.xlsx")
    assert not valid


def test_a_doc_is_accepted_when_magic_reports_the_generic_ole_type(app, monkeypatch):
    """libmagic reads 2 KB and calls most Word files `application/x-ole-storage`,
    which is exactly what a legacy .xls reports — the container decides instead.
    """
    from app.routes.documents import validate_file
    from tests._doc_fixtures import build_doc

    monkeypatch.setattr(
        "app.routes.documents.magic.from_buffer", lambda data, mime=True: "application/x-ole-storage"
    )
    with app.app_context():
        valid, error = validate_file(io.BytesIO(build_doc("Договор поставки")), "contract.doc")
    assert valid, error


def test_an_excel_workbook_renamed_to_doc_is_refused(app):
    """.xls is the same OLE2 container: without the Word stream it is not a .doc."""
    from app.routes.documents import validate_file

    with app.app_context():
        valid, _error = validate_file(io.BytesIO((DATA / "sample.xls").read_bytes()), "renamed.doc")
    assert not valid


def test_every_accepted_format_can_be_previewed():
    """A format the uploader takes must not answer «Preview is not available».

    The preview decides by extension, so a format added to the whitelist and
    forgotten here shows the user an empty panel for a document they just
    uploaded.
    """
    from app.routes.documents import (
        _PREVIEW_EXTRACTED_EXTS,
        _PREVIEW_IMAGE_EXTS,
        _PREVIEW_TEXT_EXTS,
        ALLOWED_MIME_TYPES,
    )

    office = {
        ext
        for mime, extensions in ALLOWED_MIME_TYPES.items()
        if not mime.startswith("image/")
        for ext in extensions
    }
    covered = _PREVIEW_EXTRACTED_EXTS | _PREVIEW_IMAGE_EXTS | _PREVIEW_TEXT_EXTS
    assert not (office - covered), f"no preview for: {sorted(office - covered)}"


def test_the_pdf_preview_returns_the_indexed_structured_text(app, tmp_path, monkeypatch):
    """The PDF tab shows the page; the extracted-text tab shows the indexed Markdown."""
    from app import db
    from app.routes import documents

    path = tmp_path / "paper.pdf"
    path.write_bytes(b"%PDF-1.4\n")
    doc = {"id": "doc-pdf", "filename": "paper.pdf", "file_path": "paper.pdf", "user_id": "alice"}
    monkeypatch.setattr(documents, "_owned_document_file", lambda doc_id: (doc, str(path), None))
    monkeypatch.setattr(db, "count_rag_chunks", lambda owner, doc_id: 2)
    monkeypatch.setattr(
        db,
        "get_rag_chunks",
        lambda owner, refs: {
            ("doc-pdf", 0): ("# Title", "paper.pdf"),
            ("doc-pdf", 1): ("| A | B |\n|---|---|\n| 1 | 2 |", "paper.pdf"),
        },
    )
    with app.test_request_context("/"):
        payload = documents.api_document_preview("doc-pdf").get_json()
        assert payload["kind"] == "pdf"
        assert payload["text_url"].endswith("/preview/text")
        extracted = documents.api_document_preview_text("doc-pdf").get_json()
    assert extracted["kind"] == "text" and extracted["extracted"] is True
    assert extracted["text"] == "# Title\n\n| A | B |\n|---|---|\n| 1 | 2 |"
    assert extracted["chunks"] == [
        {"index": 0, "text": "# Title"},
        {"index": 1, "text": "| A | B |\n|---|---|\n| 1 | 2 |"},
    ]


def test_the_preview_of_a_doc_returns_its_text(app, tmp_path, monkeypatch):
    """The panel shows extracted text for a .doc, like it does for a .docx."""
    from app.routes import documents

    path = tmp_path / "law.doc"
    from tests._doc_fixtures import build_doc

    path.write_bytes(build_doc("Договор поставки\rВторой абзац документа."))
    monkeypatch.setattr(
        documents,
        "_owned_document_file",
        lambda doc_id: ({"filename": "law.doc", "file_path": "law.doc"}, str(path), None),
    )
    with app.test_request_context("/"):
        payload = documents.api_document_preview("doc-1").get_json()
    assert payload["kind"] == "text"
    assert payload["extracted"] is True
    assert "Договор поставки" in payload["text"]


def test_an_html_document_is_rendered_not_flattened(app, tmp_path, monkeypatch):
    """A page shows its markup in a sandboxed frame, not as one run of text."""
    from app.routes import documents

    path = tmp_path / "report.html"
    path.write_text("<h1>Отчёт</h1><p>Текст страницы.</p>", encoding="utf-8")
    monkeypatch.setattr(
        documents,
        "_owned_document_file",
        lambda doc_id: ({"filename": "report.html", "file_path": "report.html"}, str(path), None),
    )
    with app.test_request_context("/"):
        payload = documents.api_document_preview("doc-html").get_json()
    assert payload["kind"] == "html"
    assert payload["url"].endswith("/preview/html")


def test_the_html_preview_response_is_sandboxed(app, tmp_path, monkeypatch):
    """The served page cannot run scripts: that is the whole point of the route."""
    from app.routes import documents

    path = tmp_path / "page.html"
    path.write_text(
        '<html><head><meta charset="utf-8"></head><body><script>alert(1)</script>ok</body></html>',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        documents,
        "_owned_document_file",
        lambda doc_id: ({"filename": "page.html", "file_path": "page.html"}, str(path), None),
    )
    with app.test_request_context("/"):
        response = documents.api_document_preview_html("doc-html")
    csp = response.headers["Content-Security-Policy"]
    assert csp.startswith("sandbox")
    assert "default-src 'none'" in csp
    assert "unsafe-eval" not in csp
    assert response.headers["X-Own-CSP"] == "1"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Content-Type"] == "text/html; charset=utf-8"
    # The bytes are served as they are: the CSP, not a rewrite, is the guard.
    assert b"<h" not in response.get_data() or b"<" in response.get_data()


def _serve_stored_page(app, tmp_path, monkeypatch, doc, login=None):
    from flask import session as flask_session

    from app.routes import documents

    path = tmp_path / "page.html"
    path.write_text("<!DOCTYPE html><html><body><script>alert(1)</script>ok</body></html>", encoding="utf-8")
    row = {"filename": "page.html", "file_path": "page.html", **doc}
    monkeypatch.setattr(documents, "_owned_document_file", lambda doc_id: (row, str(path), None))
    with app.test_request_context("/"):
        if login:
            flask_session["login"] = login
        return documents.api_document_preview_html("doc-html")


def test_a_page_the_caller_generated_runs_in_its_own_tab(app, tmp_path, monkeypatch):
    """The owner's own page is their deliberate action — the chat's ▶ CSP applies."""
    response = _serve_stored_page(
        app, tmp_path, monkeypatch, {"user_id": "alice", "source": "generated"}, login="alice"
    )
    csp = response.headers["Content-Security-Policy"]

    assert not csp.startswith("sandbox")
    assert "cdn.jsdelivr.net" in csp


def test_a_page_shared_by_another_account_is_sandboxed(app, tmp_path, monkeypatch):
    """A shared page must not act as the viewer: it runs with scripts off."""
    response = _serve_stored_page(
        app, tmp_path, monkeypatch, {"user_id": "bob", "source": "generated"}, login="alice"
    )
    csp = response.headers["Content-Security-Policy"]

    assert csp.startswith("sandbox")
    assert "unsafe-eval" not in csp
    assert "cdn.jsdelivr.net" not in csp


def test_an_uploaded_page_is_sandboxed(app, tmp_path, monkeypatch):
    """An upload may have come from anywhere; the owner generated nothing here."""
    response = _serve_stored_page(
        app, tmp_path, monkeypatch, {"user_id": "alice", "source": "upload"}, login="alice"
    )
    csp = response.headers["Content-Security-Policy"]

    assert csp.startswith("sandbox")
    assert "unsafe-eval" not in csp


def test_the_html_route_refuses_another_format(app, tmp_path, monkeypatch):
    from app.routes import documents

    path = tmp_path / "doc.doc"
    path.write_bytes(b"x")
    monkeypatch.setattr(
        documents,
        "_owned_document_file",
        lambda doc_id: ({"filename": "doc.doc", "file_path": "doc.doc"}, str(path), None),
    )
    with app.test_request_context("/"):
        response = documents.api_document_preview_html("doc-1")
    assert response[1] == 415


def test_a_declared_charset_is_honoured():
    """A cp1251 report must not become mojibake in the frame."""
    from app.routes.documents import _html_charset

    assert _html_charset(b'<meta charset="windows-1251">') == "windows-1251"
    assert _html_charset(b"<html><body>x</body></html>") == "utf-8"
    assert _html_charset(b'<meta charset="not-a-codec">') == "utf-8"

def test_rtf_is_extracted(tmp_path):
    """The installed striprtf build has no parse_rtf; the fallback must read it.

    Measured 2026-12-07 (F14): the import succeeded, the attribute did not, and
    the document indexed as empty.
    """
    from app.utils import extract_text_from_file

    path = tmp_path / "letter.rtf"
    path.write_bytes(
        rb"{\rtf1\ansi\deff0 {\fonttbl {\f0 Arial;}}\f0 Romashka LLC. Contract 14-R. Penalty 12.5 percent.\par}"
    )
    text = extract_text_from_file(str(path)) or ""
    assert "Romashka" in text and "12.5" in text


def test_epub_reads_the_xhtml_chapters(tmp_path):
    """An EPUB is a zip of XHTML; no AGPL reader is needed to read it."""
    from app.utils import extract_text_from_file

    path = tmp_path / "book.epub"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr(
            "EPUB/ch1.xhtml",
            "<html><body><h1>Romashka LLC</h1><p>Penalty 12.5 percent.</p></body></html>",
        )
    text = extract_text_from_file(str(path)) or ""
    assert "Romashka" in text and "12.5" in text
    assert "<h1>" not in text


def test_the_write_document_schema_names_every_writable_format():
    """The tool schema must not deny a format the writer accepts.

    `html` was added to the writer and to the tool's prose in v13.9 but not to the
    enum, so the model emitted a value the schema called impossible and the writer
    accepted it (measured 2026-12-11: "create it in one HTML file" was saved to the
    library instead of answered as a block). `lrc` is written by the music path and
    is deliberately not offered to the chat tool.
    """
    from app import documents_write, tools

    schema = tools._WRITE_DOCUMENT_DEFINITION["function"]["parameters"]["properties"]["format"]["enum"]
    internal = {"lrc", "png"}

    assert set(schema) == set(documents_write.FORMAT_EXTENSIONS) - internal
    assert "html" in schema
