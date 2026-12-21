"""RAG answers carry clickable source citations tied to retrieved chunks."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.utils import format_chunk_entry, format_rag_context

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.unit
def test_chunk_entry_without_citation_stays_unchanged():
    entry = format_chunk_entry("Source", "report.pdf", "Text")
    assert entry == "[Source: report.pdf]\nText"


@pytest.mark.unit
def test_rag_context_numbers_each_chunk_and_links_to_the_document_preview():
    chunks = [
        {"doc_id": "doc-a", "chunk_index": 2, "filename": "report.pdf", "text": "First"},
        {"doc_id": "doc/b", "chunk_index": 0, "filename": "notes.md", "text": "Second"},
    ]

    context = format_rag_context(chunks, "Source")

    assert context == (
        "[1](/api/documents/doc-a?chunk=2) [Source: report.pdf]\nFirst\n\n"
        "[2](/api/documents/doc%2Fb?chunk=0) [Source: notes.md]\nSecond"
    )


@pytest.mark.unit
def test_rag_context_without_document_identity_keeps_plain_number():
    context = format_rag_context([{"filename": "unknown.txt", "text": "Body"}], "Source")
    assert context == "[1] [Source: unknown.txt]\nBody"


@pytest.mark.parametrize("lang", ["en", "ru"])
@pytest.mark.unit
def test_rag_prompt_asks_to_reuse_the_source_links(lang):
    text = (ROOT / "prompts" / lang / "rag.template").read_text(encoding="utf-8")
    if lang == "en":
        assert "Markdown link" in text
        assert "never invent" in text.lower()
    else:
        assert "Markdown-ссылк" in text
        assert "не выдумывай" in text.lower()


@pytest.mark.unit
def test_chat_client_intercepts_citation_links():
    source = (ROOT / "app" / "static" / "js" / "chat-messages.js").read_text(encoding="utf-8")
    assert "searchParams.has('chunk')" in source
    assert "url.searchParams.get('chunk')" in source
    assert "openDocumentPreview" in source


@pytest.mark.unit
def test_all_rag_builders_use_the_numbered_citation_helper():
    for rel in ("app/queue.py", "modules/rag.py", "app/tasks/runner.py"):
        source = (ROOT / rel).read_text(encoding="utf-8")
        assert "format_rag_context(" in source, rel
