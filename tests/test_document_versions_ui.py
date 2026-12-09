# tests/test_document_versions_ui.py
"""The document-versions dialog speaks the reader's language."""

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def test_the_server_notes_are_mapped_to_translated_labels():
    js = _read("app/static/js/chat-documents.js")
    assert "function documentVersionNote(note)" in js
    assert "text === 'created'" in js
    assert "text === 'edited'" in js
    assert "text === 'replaced by a task'" in js
    assert "/^restored from v(\\d+)$/" in js
    assert "escapeHtml(documentVersionNote(v.note))" in js


def test_the_keys_reach_the_page_and_the_russian_catalog():
    html = _read("app/templates/chat.html")
    for key in (
        "documents_version_created",
        "documents_version_edited",
        "documents_version_replaced",
        "documents_version_restored",
    ):
        assert f"'{key}'" in html, key

    catalog = _read("translations/ru/LC_MESSAGES/messages.po")
    assert 'msgstr "создан"' in catalog
    assert 'msgstr "изменён"' in catalog
    assert 'msgstr "заменён задачей"' in catalog
    assert 'msgstr "восстановлен из v{version}"' in catalog
