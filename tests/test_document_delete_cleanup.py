# tests/test_document_delete_cleanup.py
"""Deleting a document removes the text its picture or scan was described into.

``queue`` writes ``<stem>.recognized_text`` beside a document and indexes it as
the readable half of an image or a scanned PDF. Deleting only the main file left
that companion on disk (measured 2026-12-10, two survivors after a mega sweep).
"""

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "app" / "db.py"


def test_the_companion_of_a_deleted_file_is_removed(tmp_path):
    from app.db import remove_recognized_companion

    main = tmp_path / "scan.pdf"
    companion = tmp_path / "scan.recognized_text"
    other = tmp_path / "plan.recognized_text"
    main.write_bytes(b"%PDF-1.4")
    companion.write_text("штраф 12,5 %", encoding="utf-8")
    other.write_text("Кабинет, Кухня, Коридор", encoding="utf-8")

    remove_recognized_companion(str(main))

    assert not companion.exists(), "the companion describes a file that is gone"
    assert other.exists(), "a neighbour's companion is not this document's"
    assert main.exists(), "the caller removes the main file itself"


def test_a_missing_companion_is_not_an_error(tmp_path):
    from app.db import remove_recognized_companion

    main = tmp_path / "notes.md"
    main.write_text("# Отчёт", encoding="utf-8")

    remove_recognized_companion(str(main))
    remove_recognized_companion("")

    assert main.exists()


def test_both_delete_branches_remove_the_companion():
    """The blob branch and the legacy branch each unlink their own file."""
    source = DB.read_text(encoding="utf-8")
    body = source.split("def delete_document_resources(", 1)[1].split("\ndef ", 1)[0]

    assert body.count("remove_recognized_companion(file_path)") == 2
