"""A scanned PDF read through the tool points at OCR instead of ending the turn.

Measured 2026-12-09: an upload with no text layer raised "The document is empty",
which reads like a broken file and offers no next step, while OCR runs at
indexing time and is exactly that step.
"""

import pytest

from app import documents_write
from app.documents_write import DocumentWriteError

pytestmark = pytest.mark.unit


def _upload(monkeypatch, tmp_path, *, page_count: int):
    monkeypatch.setattr(documents_write, "_documents_root", lambda: str(tmp_path))
    monkeypatch.setattr(documents_write.db, "count_rag_chunks", lambda *args, **kwargs: 0)
    monkeypatch.setattr(documents_write, "_pdf_page_count", lambda path: page_count)
    monkeypatch.setattr("app.utils.extract_text_from_file", lambda path: "")
    (tmp_path / "u").mkdir()
    (tmp_path / "u" / "scan.pdf").write_bytes(b"%PDF-1.4")
    return {"id": "doc-1", "filename": "scan.pdf", "file_path": "u/scan.pdf", "file_ext": "pdf"}


def test_a_scanned_pdf_names_the_ocr_path_and_the_page_count(monkeypatch, tmp_path):
    doc = _upload(monkeypatch, tmp_path, page_count=3)

    with pytest.raises(DocumentWriteError) as excinfo:
        documents_write._uploaded_text(doc, "u")

    assert excinfo.value.code == "scan_no_text"
    assert excinfo.value.detail == "3"


def test_a_scanned_pdf_without_a_page_count_still_points_at_ocr(monkeypatch, tmp_path):
    doc = _upload(monkeypatch, tmp_path, page_count=0)

    with pytest.raises(DocumentWriteError) as excinfo:
        documents_write._uploaded_text(doc, "u")

    assert excinfo.value.code == "scan_no_text_unknown"
