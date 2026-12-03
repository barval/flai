"""Turn what the model writes into a file format a person expects to open.

The tool's input is text and rows, never a binary blob: a model produces words, not
a zip container. This module does the conversion, so the write path stays the same
for every format — naming, quota and the row are `documents_write`'s business.

Markup is deliberately small: `#`, `##`, `###` headings, `-`/`*` bullets, `**bold**`,
`*italic*` and `code` inside a line, blank lines between paragraphs. Anything else is
text. A file that promises a layout it cannot render is worse than a plain one.

PDF needs a font with Cyrillic; DejaVu ships with the image (and is added explicitly
in the Dockerfile). Without it the renderer refuses instead of producing squares.
"""

from __future__ import annotations

import io
import os
import re
from typing import NamedTuple
from xml.sax.saxutils import escape

MAX_SHEETS = 5
MAX_ROWS = 5000
MAX_COLUMNS = 50

FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
)
BOLD_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
)

HEADING = re.compile(r"^(#{1,3})\s+(.*)$")
BULLET = re.compile(r"^[-*]\s+(.*)$")
INLINE = re.compile(r"\*\*(?P<bold>[^*\n]+)\*\*|\*(?P<italic>[^*\n]+)\*|`(?P<code>[^`\n]+)`")

# A cell that starts with one of these is a formula to a spreadsheet, not text.
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


class RenderError(Exception):
    """A format cannot be produced; the caller turns ``code`` into a sentence."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def blocks(text: str) -> list[tuple[str, str]]:
    """Split the text into (kind, value): headings, bullets, tables and paragraphs."""
    result: list[tuple[str, str]] = []
    paragraph: list[str] = []
    table: list[str] = []

    def flush() -> None:
        if paragraph:
            result.append(("p", " ".join(part.strip() for part in paragraph).strip()))
            paragraph.clear()

    def flush_table() -> None:
        if table:
            result.append(("table", "\n".join(table)))
            table.clear()

    for raw in str(text or "").splitlines():
        line = raw.rstrip()
        if not line.strip():
            flush()
            flush_table()
            continue
        if is_table_line(line):
            flush()
            table.append(line.strip())
            continue
        flush_table()
        heading = HEADING.match(line)
        if heading:
            flush()
            result.append((f"h{len(heading.group(1))}", heading.group(2).strip()))
            continue
        bullet = BULLET.match(line)
        if bullet:
            flush()
            result.append(("li", bullet.group(1).strip()))
            continue
        paragraph.append(line)
    flush()
    flush_table()
    return [item for item in result if item[1]]


def is_table_line(line: str) -> bool:
    """A markdown table row: ``| a | b |`` (the separator row included)."""
    stripped = line.strip()
    return stripped.startswith("|") and stripped.count("|") >= 2


def table_rows(value: str) -> list[list[str]]:
    """Cells of a markdown table, without the ``|---|`` separator row."""
    rows: list[list[str]] = []
    for line in value.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", cell) for cell in cells if cell) and cells:
            continue
        rows.append(cells)
    return [row for row in rows if any(row)]


class Run(NamedTuple):
    """One formatting run of a line: its text and whether it is emphasised."""

    text: str
    bold: bool = False
    italic: bool = False


def inline_runs(value: str) -> list[Run]:
    """Split a line into runs, keeping ``**bold**``, ``*italic*`` and ``code``.

    Inline markup used to reach the reader as literal asterisks: a Word report said
    "**Date:**" (measured 2026-11-27). A code span is rendered as plain text.
    """
    runs: list[Run] = []
    position = 0
    for match in INLINE.finditer(value):
        if match.start() > position:
            runs.append(Run(value[position:match.start()]))
        if match.group("bold") is not None:
            runs.append(Run(match.group("bold"), bold=True))
        elif match.group("italic") is not None:
            runs.append(Run(match.group("italic"), italic=True))
        else:
            runs.append(Run(match.group("code")))
        position = match.end()
    if position < len(value):
        runs.append(Run(value[position:]))
    return [run for run in runs if run.text]


def _fill(paragraph, value: str) -> None:
    """Add ``value`` to a docx paragraph as formatting runs, not literal markup."""
    for run in inline_runs(value):
        item = paragraph.add_run(run.text)
        if run.bold:
            item.bold = True
        if run.italic:
            item.italic = True


def render_docx(text: str) -> bytes:
    from docx import Document

    document = Document()
    for kind, value in blocks(text):
        if kind.startswith("h") and kind[1:].isdigit():
            paragraph = document.add_heading("", level=int(kind[1:]))
        elif kind == "li":
            paragraph = document.add_paragraph(style="List Bullet")
        else:
            paragraph = document.add_paragraph()
        _fill(paragraph, value)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _font_path(candidates: tuple[str, ...]) -> str | None:
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _pdf_styles(font_name: str):
    from reportlab.lib.styles import ParagraphStyle

    base = ParagraphStyle("body", fontName=font_name, fontSize=10.5, leading=15, spaceAfter=6)
    return {
        "body": base,
        "h1": ParagraphStyle("h1", parent=base, fontSize=17, leading=22, spaceBefore=10, spaceAfter=8),
        "h2": ParagraphStyle("h2", parent=base, fontSize=14, leading=19, spaceBefore=8, spaceAfter=6),
        "h3": ParagraphStyle("h3", parent=base, fontSize=12, leading=17, spaceBefore=6, spaceAfter=4),
        "li": ParagraphStyle(
            "li",
            parent=base,
            leftIndent=12,
            bulletIndent=2,
            # The bullet is drawn with the body font: Helvetica has no U+2022 in
            # the embedded subset, and the extracted text came out as (cid:127).
            bulletFontName=font_name,
            bulletFontSize=base.fontSize,
        ),
    }


def _pdf_markup(value: str, bold_available: bool) -> str:
    """Escape a line and keep its bold runs; italic stays plain on purpose.

    The image ships no oblique DejaVu face, and a synthesised slant is worse than
    upright text.
    """
    parts: list[str] = []
    for run in inline_runs(value):
        text = escape(run.text)
        parts.append(f"<b>{text}</b>" if run.bold and bold_available else text)
    return "".join(parts)


def _pdf_table(value: str, styles, width: float, bold_available: bool):
    """A markdown table as a real table; the pipes used to reach the reader raw.

    Measured 2026-12-03: a model that composed a PDF with a table produced
    "| Параметр | Значение | |---| ..." as body text.
    """
    from reportlab.lib import colors
    from reportlab.platypus import Paragraph, Table, TableStyle

    rows = table_rows(value)
    if not rows:
        return Paragraph(_pdf_markup(value, bold_available), styles["body"])
    columns = max(len(row) for row in rows)
    cells = [
        [Paragraph(_pdf_markup(cell, bold_available), styles["body"]) for cell in row]
        + [""] * (columns - len(row))
        for row in rows
    ]
    table = Table(cells, colWidths=[width / columns] * columns, repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
                ("BACKGROUND", (0, 0), (-1, 0), colors.whitesmoke),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    return table


def render_pdf(text: str, title: str = "") -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    regular = _font_path(FONT_CANDIDATES)
    bold = _font_path(BOLD_CANDIDATES)
    if regular is None:
        # Refusing is better than a page of empty boxes: the caller reports it.
        raise RenderError("pdf_font")
    if "FLAIDejaVu" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("FLAIDejaVu", regular))
        if bold:
            pdfmetrics.registerFont(TTFont("FLAIDejaVu-Bold", bold))
            # Bold runs resolve through the family; a registered font alone is not
            # enough for reportlab to render "<b>".
            pdfmetrics.registerFontFamily("FLAIDejaVu", normal="FLAIDejaVu", bold="FLAIDejaVu-Bold")

    styles = _pdf_styles("FLAIDejaVu")
    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=title or None,
    )
    story = []
    for kind, value in blocks(text):
        if kind == "table":
            story.append(_pdf_table(value, styles, document.width, bool(bold)))
            continue
        markup = _pdf_markup(value, bool(bold))
        if kind == "li":
            story.append(Paragraph(markup, styles["li"], bulletText="•"))
        else:
            story.append(Paragraph(markup, styles.get(kind, styles["body"])))
        if kind.startswith("h"):
            story.append(Spacer(1, 2))
    if not story:
        story.append(Paragraph(" ", styles["body"]))
    document.build(story)
    return buffer.getvalue()


def _safe_cell(value: object) -> object:
    """Text that looks like a formula stays text (spreadsheet formula injection)."""
    if isinstance(value, str) and value.startswith(FORMULA_PREFIXES):
        return "'" + value
    return value


def _check_sheet(rows: list) -> None:
    if len(rows) > MAX_ROWS:
        raise RenderError("too_many_rows", str(len(rows)))
    for row in rows:
        if not isinstance(row, (list, tuple)):
            raise RenderError("bad_rows")
        if len(row) > MAX_COLUMNS:
            raise RenderError("too_many_columns", str(len(row)))


_SHEET_NAME_FORBIDDEN = re.compile(r"[\\/?*\[\]:]")


def _sheet_name(value: str, fallback: str) -> str:
    """A sheet title Excel accepts.

    openpyxl raises ValueError on a title with / ? * [ ] : and the whole write
    failed with "The tool could not complete the request" (measured 2026-11-28:
    the model named a sheet after a currency pair). Excel's own limits apply: the
    forbidden characters go, the title is trimmed to 31 characters and cannot
    start or end with an apostrophe.
    """
    name = _SHEET_NAME_FORBIDDEN.sub(" ", str(value or ""))
    name = re.sub(r"\s+", " ", name).strip()[:31].strip().strip("'")
    return name or fallback


def render_xlsx(rows: list | None = None, sheets: list | None = None) -> bytes:
    """One workbook; ``sheets`` wins when both are given."""
    from openpyxl import Workbook

    workbook = Workbook()
    workbook.remove(workbook.active)

    plan: list[tuple[str, list]] = []
    if isinstance(sheets, list) and sheets:
        if len(sheets) > MAX_SHEETS:
            raise RenderError("too_many_sheets", str(len(sheets)))
        for index, sheet in enumerate(sheets, 1):
            if not isinstance(sheet, dict):
                raise RenderError("bad_sheets")
            name = _sheet_name(str(sheet.get("name") or ""), f"Sheet{index}")
            values = sheet.get("rows")
            if not isinstance(values, list) or not values:
                raise RenderError("csv_rows")
            plan.append((name, values))
    else:
        if not isinstance(rows, list) or not rows:
            raise RenderError("csv_rows")
        plan.append(("Sheet1", rows))

    for name, values in plan:
        _check_sheet(values)
        sheet = workbook.create_sheet(title=name)
        for row in values:
            sheet.append([_safe_cell(cell) for cell in row])

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
