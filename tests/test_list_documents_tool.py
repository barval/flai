# tests/test_list_documents_tool.py
"""The chat can see its own library.

Measured 2026-11-29 (E10): asked to fix a section "in the report", the assistant
asked for the file name although the report was in the library. The tool returns
the exact display names that edit_document and write_document(append=true) take.
"""

import pytest

pytestmark = pytest.mark.unit


def _doc(name, source="generated", indexed="indexed", size=2048, shared_by=None):
    return {
        "id": name,
        "filename": name,
        "source": source,
        "file_size": size,
        "index_status": indexed,
        "shared_by": shared_by,
    }


def test_the_tool_is_advertised_and_survives_narrowing(test_app):
    from app.tools import get_tool_definitions, select_tool_definitions

    with test_app.app_context():
        names = [d["function"]["name"] for d in get_tool_definitions()]
        narrowed = [d["function"]["name"] for d in select_tool_definitions(("web_search",))]

    assert "list_documents" in names
    assert "read_document" in names
    assert "list_documents" in narrowed
    assert "read_document" in narrowed


def test_a_name_filter_returns_the_matching_documents(test_app, monkeypatch):
    from app.tools import _exec_list_documents

    documents = [
        _doc("отчёт.md"),
        _doc("отчёт (2).md", size=4096),
        _doc("договор.pdf", source="upload", indexed="not_indexed"),
    ]
    monkeypatch.setattr("app.db.get_user_documents", lambda login, include_shared=False: documents)

    with test_app.app_context():
        result = _exec_list_documents({"user_id": "u", "lang": "en"}, query="отчёт")

    assert "Documents found: 2" in result
    assert "отчёт.md" in result
    assert "отчёт (2).md" in result
    assert "договор.pdf" not in result


def test_the_list_marks_source_index_and_sharing(test_app, monkeypatch):
    from app.tools import _exec_list_documents

    documents = [_doc("отчёт.md"), _doc("shared.md", source="upload", shared_by="bob")]
    monkeypatch.setattr("app.db.get_user_documents", lambda login, include_shared=False: documents)

    with test_app.app_context():
        result = _exec_list_documents({"user_id": "u", "lang": "en"})

    assert "generated" in result
    assert "uploaded" in result
    assert "shared by bob" in result


def test_the_limit_is_capped_and_reported(test_app, monkeypatch):
    from app.tools import _exec_list_documents

    documents = [_doc(f"file{i}.md") for i in range(5)]
    monkeypatch.setattr("app.db.get_user_documents", lambda login, include_shared=False: documents)

    with test_app.app_context():
        result = _exec_list_documents({"user_id": "u", "lang": "en"}, limit=2)

    assert "Showing the first 2 of 5." in result
    assert result.count("\n- ") == 2


def test_an_empty_library_is_a_sentence_not_an_error(test_app, monkeypatch):
    from app.tools import _exec_list_documents

    monkeypatch.setattr("app.db.get_user_documents", lambda login, include_shared=False: [])

    with test_app.app_context():
        assert "empty" in _exec_list_documents({"user_id": "u", "lang": "en"})
        assert "No document name contains" in _exec_list_documents(
            {"user_id": "u", "lang": "en"}, query="missing"
        )


def test_read_document_reports_the_version_and_truncation(test_app, monkeypatch):
    from app import documents_write
    from app.tools import _exec_read_document

    read = documents_write.ReadDocument(
        filename="отчёт.md", format="md", version=3, text="Раздел 1\nРаздел 2", truncated=True
    )
    monkeypatch.setattr(
        "app.documents_write.read_document_text", lambda login, target, limit=20000: read
    )

    with test_app.app_context():
        result = _exec_read_document({"user_id": "u", "lang": "en"}, "отчёт")

    assert "Document: отчёт.md (version 3, MD)" in result
    assert "Раздел 1" in result
    assert "truncated" in result


def test_read_document_refusal_is_the_writer_sentence(test_app, monkeypatch):
    from app import documents_write
    from app.tools import _exec_read_document

    def _missing(login, target, limit=20000):
        raise documents_write.DocumentWriteError("not_found", "missing.md")

    monkeypatch.setattr("app.documents_write.read_document_text", _missing)

    with test_app.app_context():
        result = _exec_read_document({"user_id": "u", "lang": "en"}, "missing")

    assert result.startswith("⚠️ ")
    assert "There is no document named missing.md" in result


def test_reading_an_upload_returns_its_text(test_app, monkeypatch):
    """v13.8: an upload is readable, so reading no longer points at rag_search.

    Editing an upload stays refused — that path raises ``not_generated`` from the
    writer, and the test below it pins the sentence.
    """
    from app import documents_write
    from app.tools import _exec_read_document

    def _upload(login, target, limit=20000):
        return documents_write.ReadDocument(
            filename="registry.xlsx", format="xlsx", version=0,
            text="Sheet 1: registry rows", truncated=False,
        )

    monkeypatch.setattr("app.documents_write.read_document_text", _upload)

    with test_app.app_context():
        result = _exec_read_document({"user_id": "u", "lang": "en"}, "registry.xlsx")

    assert "registry rows" in result
    assert "rag_search" not in result


def test_a_document_call_without_content_names_the_wrong_fields(test_app):
    """Measured 2026-11-29 (E05): title/desc instead of content ended in a false blame."""
    from app.tools import _exec_write_document

    with test_app.app_context():
        result = _exec_write_document({"user_id": "u", "lang": "en"}, name="diagram", title="t", desc="d")

    assert result.startswith("⚠️ ")
    assert "title" in result and "desc" in result
    assert "content" in result
