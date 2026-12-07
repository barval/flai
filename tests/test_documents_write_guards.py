# tests/test_documents_naming.py
"""What a write refuses, and how it says so.

A display name is taken from what the model called the file.

Measured 2026-11-28: the model named a drawing `process_diagram.svg"`, the stray
quote stopped the suffix from looking like one, and the library got
`process_diagram.svg".svg`.
"""

import pytest

from app.documents_write import DocumentWriteError, _display_name

pytestmark = pytest.mark.unit


def test_a_name_wrapped_in_quotes_keeps_one_suffix():
    assert _display_name('process_diagram.svg"', ".svg") == "process_diagram.svg"
    assert _display_name('"plan.csv"', ".csv") == "plan.csv"
    assert _display_name("«Отчёт».pdf", ".pdf") == "Отчёт.pdf"


def test_a_name_without_a_suffix_gets_the_formats():
    assert _display_name("process_diagram", ".svg") == "process_diagram.svg"


def test_a_foreign_suffix_is_replaced_not_doubled():
    assert _display_name("plan.md", ".svg") == "plan.svg"


def test_an_empty_body_is_named_empty_not_malformed():
    """Measured 2026-11-28: an empty SVG body was reported as "not well-formed
    XML: no element found", which names the parser, not the missing content."""
    from app.documents_write import _render

    with pytest.raises(DocumentWriteError) as raised:
        _render("svg", "", None, None)

    assert raised.value.code == "empty"


def test_a_sheet_title_excel_rejects_is_made_acceptable():
    """Measured 2026-11-28: a sheet title with a slash made openpyxl raise and the write failed."""
    from app.documents_render import _sheet_name

    assert _sheet_name("Курс евро / RUB", "Sheet1") == "Курс евро RUB"
    assert _sheet_name("a:b*c?d[e]f", "Sheet1") == "a b c d e f"
    assert _sheet_name("", "Sheet2") == "Sheet2"
    assert len(_sheet_name("x" * 60, "Sheet1")) == 31


def _fake_doc(name: str, source: str = "generated", **kw):
    import os

    return {
        "id": name,
        "filename": name,
        "source": source,
        "file_ext": os.path.splitext(name)[1],
        "file_size": 100,
        "file_path": name,
        "index_status": "indexed",
        **kw,
    }


def test_a_short_document_name_resolves_one_generated_file(monkeypatch):
    """Measured 2026-11-29 (E10): "the report" must resolve a generated copy by its base name."""
    from app import documents_write

    monkeypatch.setattr(
        "app.documents_write.db.get_user_documents", lambda user_id: [_fake_doc("отчёт (2).md")]
    )

    assert documents_write._generated_target("u", "отчёт")["filename"] == "отчёт (2).md"


def test_a_short_name_with_several_matches_names_them(monkeypatch):
    from app import documents_write

    monkeypatch.setattr(
        "app.documents_write.db.get_user_documents",
        lambda user_id: [_fake_doc("отчёт.md"), _fake_doc("отчёт (2).md")],
    )

    with pytest.raises(DocumentWriteError) as excinfo:
        documents_write._generated_target("u", "отчёт")

    assert excinfo.value.code == "ambiguous"
    assert "отчёт.md" in excinfo.value.detail
    assert "отчёт (2).md" in excinfo.value.detail


def test_an_exact_name_still_wins_over_the_base_match(monkeypatch):
    from app import documents_write

    monkeypatch.setattr(
        "app.documents_write.db.get_user_documents",
        lambda user_id: [_fake_doc("отчёт.md"), _fake_doc("отчёт (2).md")],
    )

    assert documents_write._generated_target("u", "отчёт.md")["filename"] == "отчёт.md"


def test_a_short_name_matching_an_upload_is_refused(monkeypatch):
    from app import documents_write

    monkeypatch.setattr(
        "app.documents_write.db.get_user_documents",
        lambda user_id: [_fake_doc("договор.pdf", source="upload")],
    )

    with pytest.raises(DocumentWriteError) as excinfo:
        documents_write._generated_target("u", "договор")

    assert excinfo.value.code == "not_generated"


def test_append_finds_a_copy_by_base_name(monkeypatch):
    """Measured 2026-11-29 (E12): "the journal" must grow the existing file, not make a new one."""
    from app import documents_write

    monkeypatch.setattr(
        "app.documents_write.db.get_user_documents", lambda user_id: [_fake_doc("журнал (4).txt")]
    )

    assert documents_write._append_target("u", "журнал", ".txt")["filename"] == "журнал (4).txt"


def test_read_document_returns_the_newest_version(monkeypatch):
    from app import documents_write

    monkeypatch.setattr(
        "app.documents_write.db.get_user_documents", lambda user_id: [_fake_doc("отчёт.md")]
    )
    monkeypatch.setattr("app.documents_write.db.get_document_versions", lambda doc_id: [{"version": 2}])
    monkeypatch.setattr(
        "app.documents_write.db.get_document_version",
        lambda doc_id, version: {"version": version, "content": "Раздел 1\nРаздел 2"},
    )

    read = documents_write.read_document_text("u", "отчёт", limit=1000)

    assert read.filename == "отчёт.md"
    assert read.version == 2
    assert read.text.startswith("Раздел 1")
    assert read.truncated is False


def test_read_document_truncates_and_says_so(monkeypatch):
    from app import documents_write

    monkeypatch.setattr(
        "app.documents_write.db.get_user_documents", lambda user_id: [_fake_doc("отчёт.md")]
    )
    monkeypatch.setattr("app.documents_write.db.get_document_versions", lambda doc_id: [{"version": 1}])
    monkeypatch.setattr(
        "app.documents_write.db.get_document_version",
        lambda doc_id, version: {"version": version, "content": "x" * 1500},
    )

    read = documents_write.read_document_text("u", "отчёт", limit=1000)

    assert len(read.text) == 1000
    assert read.truncated is True


def test_read_document_returns_rows_as_text(monkeypatch):
    from app import documents_write

    monkeypatch.setattr(
        "app.documents_write.db.get_user_documents", lambda user_id: [_fake_doc("таблица.csv")]
    )
    monkeypatch.setattr("app.documents_write.db.get_document_versions", lambda doc_id: [{"version": 1}])
    monkeypatch.setattr(
        "app.documents_write.db.get_document_version",
        lambda doc_id, version: {"version": version, "content": "", "rows": [["a", "b"], ["1", "2"]]},
    )

    read = documents_write.read_document_text("u", "таблица", limit=1000)

    assert '"a"' in read.text and '"2"' in read.text


def test_a_rendered_document_without_history_cannot_be_read(monkeypatch):
    from app import documents_write

    monkeypatch.setattr(
        "app.documents_write.db.get_user_documents", lambda user_id: [_fake_doc("scan.pdf")]
    )
    monkeypatch.setattr("app.documents_write.db.get_document_versions", lambda doc_id: [])

    with pytest.raises(DocumentWriteError) as excinfo:
        documents_write.read_document_text("u", "scan", limit=1000)

    assert excinfo.value.code == "read_unavailable"


def test_two_uploads_with_one_name_are_an_upload_refusal(monkeypatch):
    """Measured 2026-11-29: the same register was uploaded twice, and the error
    listed "registry.xlsx, registry.xlsx" instead of saying it is an upload."""
    from app import documents_write

    monkeypatch.setattr(
        "app.documents_write.db.get_user_documents",
        lambda user_id: [_fake_doc("registry.xlsx", source="upload"), _fake_doc("registry.xlsx", source="upload")],
    )

    with pytest.raises(DocumentWriteError) as excinfo:
        documents_write._generated_target("u", "registry.xlsx")

    assert excinfo.value.code == "not_generated"
    assert excinfo.value.detail == "registry.xlsx"


def test_a_generated_file_wins_over_an_upload_of_the_same_name(monkeypatch):
    from app import documents_write

    monkeypatch.setattr(
        "app.documents_write.db.get_user_documents",
        lambda user_id: [
            _fake_doc("report.md", source="upload"),
            _fake_doc("report.md", source="generated"),
        ],
    )

    assert documents_write._generated_target("u", "report.md")["source"] == "generated"
