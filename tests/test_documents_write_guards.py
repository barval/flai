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
    """Measured 2026-11-28: "Курс евро / RUB" made openpyxl raise and the write failed."""
    from app.documents_render import _sheet_name

    assert _sheet_name("Курс евро / RUB", "Sheet1") == "Курс евро RUB"
    assert _sheet_name("a:b*c?d[e]f", "Sheet1") == "a b c d e f"
    assert _sheet_name("", "Sheet2") == "Sheet2"
    assert len(_sheet_name("x" * 60, "Sheet1")) == 31
