"""Docling sidecar client and the extraction hook."""

from __future__ import annotations

import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import docling_client


@pytest.mark.unit
def test_disabled_docling_never_calls_the_network(monkeypatch):
    monkeypatch.setattr(docling_client, "_setting", lambda key, default: default)
    called = []
    monkeypatch.setattr(docling_client.requests, "post", lambda *a, **kw: called.append(1))
    assert docling_client.enabled() is False
    assert docling_client.convert_document("/nonexistent.pdf") is None
    assert called == []


@pytest.mark.unit
def test_convert_document_returns_markdown_with_bearer_token(tmp_path, monkeypatch):
    path = tmp_path / "paper.pdf"
    path.write_bytes(b"%PDF-1.4")

    def setting(key, default):
        return {
            "DOCLING_ENABLED": True,
            "DOCLING_URL": "http://flai-docling:8030",
            "DOCLING_API_TOKEN": "secret",
            "DOCLING_TIMEOUT_S": 30,
        }.get(key, default)

    monkeypatch.setattr(docling_client, "_setting", setting)
    seen = {}

    def fake_post(url, files=None, headers=None, timeout=None):
        seen.update({"url": url, "headers": headers, "timeout": timeout, "name": files["file"][0]})
        return SimpleNamespace(status_code=200, json=lambda: {"ok": True, "markdown": "# Tables\n\n| a | b |"})

    monkeypatch.setattr(docling_client.requests, "post", fake_post)
    result = docling_client.convert_document(str(path))
    assert result == "# Tables\n\n| a | b |"
    assert seen["url"] == "http://flai-docling:8030/convert"
    assert seen["headers"] == {"Authorization": "Bearer secret"}
    assert seen["name"] == "paper.pdf"


@pytest.mark.unit
def test_convert_document_falls_back_on_any_failure(tmp_path, monkeypatch):
    path = tmp_path / "paper.pdf"
    path.write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(
        docling_client,
        "_setting",
        lambda key, default: {"DOCLING_ENABLED": True, "DOCLING_URL": "http://flai-docling:8030"}.get(key, default),
    )

    def fail(*args, **kwargs):
        raise docling_client.requests.ConnectionError("down")

    monkeypatch.setattr(docling_client.requests, "post", fail)
    assert docling_client.convert_document(str(path)) is None


@pytest.mark.unit
def test_extract_text_uses_docling_first(tmp_path, monkeypatch):
    from app import docling_client as client
    from app.utils import extract_text_from_file

    path = tmp_path / "report.docx"
    path.write_bytes(b"not a real docx")
    monkeypatch.setattr(client, "convert_document", lambda file_path: "# Converted\n\n| a | b |")
    assert extract_text_from_file(str(path)) == "# Converted\n\n| a | b |"


@pytest.mark.unit
def test_extract_text_falls_back_to_python_docx_when_docling_is_down(tmp_path, monkeypatch):
    from docx import Document

    from app import docling_client as client
    from app.utils import extract_text_from_file

    path = tmp_path / "report.docx"
    document = Document()
    document.add_heading("Fallback heading", level=1)
    document.add_paragraph("Plain text stays available")
    document.save(path)
    monkeypatch.setattr(client, "convert_document", lambda file_path: None)
    text = extract_text_from_file(str(path)) or ""
    assert "Fallback heading" in text
    assert "Plain text stays available" in text


@pytest.mark.unit
def test_docling_service_rejects_wrong_extension_and_requires_token(monkeypatch):
    monkeypatch.setenv("DOCLING_API_TOKEN", "svc-token")
    spec = importlib.util.spec_from_file_location("docling_service_app", Path("services/docling/app.py"))
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    client = module.app.test_client()
    assert client.get("/health").status_code == 401
    response = client.post(
        "/convert",
        data={"file": (io.BytesIO(b"x"), "notes.txt")},
        headers={"Authorization": "Bearer svc-token"},
        content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert "pdf" in response.get_json()["error"]


@pytest.mark.unit
def test_docling_service_converts_with_an_injected_converter(monkeypatch):
    monkeypatch.setenv("DOCLING_API_TOKEN", "svc-token")
    spec = importlib.util.spec_from_file_location("docling_service_app_2", Path("services/docling/app.py"))
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)

    class FakeDocument:
        def export_to_markdown(self):
            return "# Title\n\n| A | B |"

    class FakeConverter:
        def convert(self, path):
            return SimpleNamespace(document=FakeDocument())

    monkeypatch.setattr(module, "_converter_instance", lambda: FakeConverter())
    response = module.app.test_client().post(
        "/convert",
        data={"file": (io.BytesIO(b"%PDF-1.4"), "paper.pdf")},
        headers={"Authorization": "Bearer svc-token"},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["ok"] is True
    assert payload["markdown"] == "# Title\n\n| A | B |"
