"""Inline markdown stays markup-free in the rendered containers, and ".doc" is Word.

Measured 2026-11-27: a requested ".doc" weather report was saved as ".md" when the
name was the only statement of the format, and the Word file itself showed literal
markdown emphasis because the renderer only understood block markup.
"""

import io

from app import documents_render
from app.documents_write import _resolve_format

TEXT = (
    "# Итоги\n\n"
    "- **Дата:** 27 ноября 2026\n"
    "- *Курсивный* пункт\n\n"
    "Обычный **текст** и `код` в конце."
)


def test_docx_turns_inline_markup_into_runs():
    from docx import Document

    document = Document(io.BytesIO(documents_render.render_docx(TEXT)))

    texts = [p.text for p in document.paragraphs]
    assert "Дата: 27 ноября 2026" in texts
    assert "Курсивный пункт" in texts
    assert "Обычный текст и код в конце." in texts
    assert not any("**" in text or "`" in text for text in texts)

    bullet = next(p for p in document.paragraphs if p.text == "Дата: 27 ноября 2026")
    assert [(r.text, bool(r.bold)) for r in bullet.runs] == [("Дата:", True), (" 27 ноября 2026", False)]

    italic = next(p for p in document.paragraphs if p.text == "Курсивный пункт")
    assert [(r.text, bool(r.italic)) for r in italic.runs] == [("Курсивный", True), (" пункт", False)]

    heading = document.paragraphs[0]
    assert heading.text == "Итоги"
    assert heading.style.name.startswith("Heading") or heading.style.name.startswith("Заголовок")


def test_pdf_keeps_bold_and_drops_inline_markup():
    import pdfplumber

    data = documents_render.render_pdf(TEXT)

    with pdfplumber.open(io.BytesIO(data)) as pdf:
        text = pdf.pages[0].extract_text() or ""

    assert "**" not in text
    assert "`" not in text
    assert "Дата: 27 ноября 2026" in text
    assert "Обычный текст и код в конце." in text


def test_a_legacy_doc_name_is_written_as_docx():
    assert _resolve_format("Нижний Новгород - погода.doc", "") == "docx"
    assert _resolve_format("Нижний Новгород - погода.doc", "doc") == "docx"
    assert _resolve_format("report", "doc") == "docx"


def test_an_unknown_name_suffix_still_falls_back_to_markdown():
    assert _resolve_format("report.xyz", "") == "md"
    # .html became a stored format in v13.9, so it is no longer unknown; a suffix
    # the writer does not know is the only path that still falls back to markdown.
    assert _resolve_format("report.html", "") == "html"


def test_an_unknown_explicit_format_is_left_for_the_caller_to_refuse():
    assert _resolve_format("report", "html") == "html"


def test_a_quoted_suffix_still_resolves():
    """A request written as "… 27.11.2026.doc" reached the writer as ``doc"``."""
    assert _resolve_format('Нижний Новгород - погода 27.11.2026.doc"', "") == "docx"
