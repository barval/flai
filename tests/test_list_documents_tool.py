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
    assert "list_documents" in narrowed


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
