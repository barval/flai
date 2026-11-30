# tests/test_documents_read_upload.py
"""`read_document` reads an uploaded document, not only a generated one.

Measured 2026-11-30: "read the contract and fix clause 3" stopped at the first
step, because the reader accepted only documents this assistant had written.
Reading is not editing: an upload's bytes are never modified, so the text is
readable while every write path keeps refusing it.
"""

import pytest

from app import documents_write
from app.documents_write import DocumentWriteError

pytestmark = pytest.mark.unit

DOC_ID = "d" * 32


def _doc(name, source="upload", **kw):
    import os

    return {
        "id": DOC_ID,
        "filename": name,
        "source": source,
        "file_ext": os.path.splitext(name)[1],
        "file_path": f"_blobs/{DOC_ID}",
        **kw,
    }


def test_an_uploaded_document_is_read_from_its_indexed_chunks(monkeypatch):
    doc = _doc("договор.pdf")
    monkeypatch.setattr("app.documents_write.db.get_user_documents", lambda user_id: [doc])
    monkeypatch.setattr("app.documents_write.db.count_rag_chunks", lambda user, doc_id: 2)
    monkeypatch.setattr(
        "app.documents_write.db.get_rag_chunks",
        lambda user, refs: {
            (DOC_ID, 0): ("Раздел 1. Предмет", "договор.pdf"),
            (DOC_ID, 1): ("Раздел 2. Оплата", "договор.pdf"),
        },
    )

    read = documents_write.read_document_text("u", "договор", limit=1000)

    assert read.filename == "договор.pdf"
    assert read.format == "pdf"
    assert read.version == 0
    assert "Раздел 1" in read.text and "Раздел 2" in read.text
    assert read.truncated is False


def test_an_unindexed_upload_is_extracted_on_demand(monkeypatch, tmp_path, test_app):
    root = tmp_path / "documents"
    (root / "_blobs").mkdir(parents=True)
    (root / "_blobs" / DOC_ID).write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(documents_write, "_documents_root", lambda: str(root))
    doc = _doc("договор.pdf", file_path=f"_blobs/{DOC_ID}")
    monkeypatch.setattr("app.documents_write.db.get_user_documents", lambda user_id: [doc])
    monkeypatch.setattr("app.documents_write.db.count_rag_chunks", lambda user, doc_id: 0)
    monkeypatch.setattr("app.utils.extract_text_from_file", lambda path: "Пункт 3: оплата в течение 10 дней.")

    with test_app.app_context():
        read = documents_write.read_document_text("u", "договор", limit=1000)

    assert "Пункт 3" in read.text
    assert read.version == 0


def test_the_read_is_truncated_and_says_so(monkeypatch):
    doc = _doc("лог.txt")
    monkeypatch.setattr("app.documents_write.db.get_user_documents", lambda user_id: [doc])
    monkeypatch.setattr("app.documents_write.db.count_rag_chunks", lambda user, doc_id: 1)
    monkeypatch.setattr(
        "app.documents_write.db.get_rag_chunks",
        lambda user, refs: {(DOC_ID, 0): ("x" * 1500, "лог.txt")},
    )

    read = documents_write.read_document_text("u", "лог", limit=1000)

    assert len(read.text) == 1000
    assert read.truncated is True


def test_an_upload_without_a_text_layer_is_reported_not_ocred(monkeypatch, tmp_path, test_app):
    root = tmp_path / "documents"
    (root / "_blobs").mkdir(parents=True)
    (root / "_blobs" / DOC_ID).write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(documents_write, "_documents_root", lambda: str(root))
    doc = _doc("скан.pdf", file_path=f"_blobs/{DOC_ID}")
    monkeypatch.setattr("app.documents_write.db.get_user_documents", lambda user_id: [doc])
    monkeypatch.setattr("app.documents_write.db.count_rag_chunks", lambda user, doc_id: 0)
    monkeypatch.setattr("app.utils.extract_text_from_file", lambda path: "")

    with test_app.app_context(), pytest.raises(DocumentWriteError) as excinfo:
        documents_write.read_document_text("u", "скан")

    assert excinfo.value.code == "read_unavailable"


def test_a_shared_upload_is_read_with_the_owners_chunks(monkeypatch):
    doc = _doc("контракт.pdf", shared_by="owner")
    seen = {}

    def _documents(user_id, include_shared=False):
        return [doc] if include_shared else []

    def _count_rag_chunks(user, doc_id):
        seen["owner"] = user
        return 1

    monkeypatch.setattr("app.documents_write.db.get_user_documents", _documents)
    monkeypatch.setattr("app.documents_write.db.count_rag_chunks", _count_rag_chunks)
    monkeypatch.setattr(
        "app.documents_write.db.get_rag_chunks",
        lambda user, refs: {(DOC_ID, 0): ("Текст договора", "контракт.pdf")},
    )

    read = documents_write.read_document_text("u", "контракт", limit=1000)

    assert seen["owner"] == "owner"
    assert "Текст договора" in read.text


def test_two_uploads_with_one_name_are_named_back(monkeypatch):
    first = _doc("реестр.xlsx", id="a" * 32)
    second = _doc("реестр.xlsx", id="b" * 32)
    monkeypatch.setattr("app.documents_write.db.get_user_documents", lambda user_id: [first, second])

    with pytest.raises(DocumentWriteError) as excinfo:
        documents_write.read_document_text("u", "реестр")

    assert excinfo.value.code == "ambiguous"


def test_a_generated_document_still_reads_its_newest_version(monkeypatch):
    doc = _doc("отчёт.md", source="generated")
    monkeypatch.setattr("app.documents_write.db.get_user_documents", lambda user_id: [doc])
    monkeypatch.setattr("app.documents_write.db.get_document_versions", lambda doc_id: [{"version": 3}])
    monkeypatch.setattr(
        "app.documents_write.db.get_document_version",
        lambda doc_id, version: {"version": version, "content": "Раздел 1"},
    )

    read = documents_write.read_document_text("u", "отчёт", limit=1000)

    assert read.version == 3
    assert read.text == "Раздел 1"


def test_the_tool_header_omits_a_version_for_an_upload(monkeypatch, test_app):
    from app.tools import _exec_read_document

    read = documents_write.ReadDocument(
        filename="договор.pdf", format="pdf", version=0, text="Пункт 3", truncated=False
    )
    monkeypatch.setattr("app.documents_write.read_document_text", lambda login, target, limit=20000: read)

    with test_app.app_context():
        result = _exec_read_document({"user_id": "u", "lang": "en"}, "договор")

    assert result.startswith("Document: договор.pdf (PDF)")
    assert "version" not in result
