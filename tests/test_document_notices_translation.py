"""The "file was not created" notices must speak the user's language.

A Russian profile received the English sentence "The file was not created: the
write was refused by content validation" after `write_document` refused an HTML
page (measured 2026-12-07). The constants were plain strings, so `pybabel
extract` never saw them; the catalog kept the translations only as obsolete
entries and the runtime fell back to the msgid.
"""

import gettext
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
NOTICES = (
    "The file was not created: the write was refused by content validation. The text above is not saved.",
    "The file was not created: the answer printed the tool call as text. The text above is not a saved document.",
)


@pytest.mark.unit
def test_the_unsaved_document_notices_have_russian_translations():
    catalog = gettext.translation("messages", str(ROOT / "translations"), languages=["ru"])

    for msgid in NOTICES:
        assert catalog.gettext(msgid) != msgid
        assert "Файл не создан" in catalog.gettext(msgid)


@pytest.mark.unit
def test_the_notices_are_marked_for_extraction():
    source = (ROOT / "app" / "queue.py").read_text(encoding="utf-8")

    for msgid in NOTICES:
        assert f'N_(\n    "{msgid}"\n)' in source or f'N_("{msgid}")' in source


@pytest.mark.unit
def test_the_html_refusal_tells_the_model_to_write_the_block():
    catalog = gettext.translation("messages", str(ROOT / "translations"), languages=["ru"])
    msgid = (
        "An HTML page is answered in the chat as a ```html block, not saved as a document. "
        "Write the page now as a ```html block."
    )

    assert "Напиши страницу сейчас" in catalog.gettext(msgid)


@pytest.mark.unit
def test_the_malformed_tool_call_message_names_the_real_cause():
    """The user read a size hint after a raw-newline JSON error (2026-12-07)."""
    catalog = gettext.translation("messages", str(ROOT / "translations"), languages=["ru"])
    msgid = (
        "The model could not form a valid tool call (the arguments were not valid JSON). "
        "The file was not created. Try again; if the request was a large document, one "
        "call holds at most 256 KB of text (5 MB for docx/xlsx/pdf) — ask for a smaller "
        "file or split it."
    )

    assert "аргументы не были корректным JSON" in catalog.gettext(msgid)
