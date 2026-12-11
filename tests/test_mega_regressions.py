"""Regressions from the 2026-12-03 mega-test sweep.

Each case names the measurement it pins:

- an answer that announces an action instead of performing it (D02 English,
  D05 Russian) is offered one corrective round;
- a user with no permitted camera room gets a refusal status, not 500 (I04);
- a transient search outage answers 503 (A06/B01/B02 that day);
- a markdown table in a generated PDF is a table, not raw pipes (D05).
"""

from __future__ import annotations

import pytest

from app.queue import _promises_action

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "text",
    [
        "I'll ping the first one (203.0.113.42) now.",
        "Теперь создам PDF-документ с штрафом:",
        "Сейчас сохраню отчёт в файл.",
    ],
)
def test_an_announced_action_is_recognised(text):
    """Measured 2026-12-03: the Russian word for "now" was missing from the markers."""
    assert _promises_action(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "Вот что сделано: файл сохранён.",
        "Готово, отчёт в библиотеке документов.",
        "The report is saved as report.md.",
        "",
    ],
)
def test_a_result_is_not_an_announcement(text):
    assert _promises_action(text) is False


def test_the_camera_refusal_names_a_status():
    """Measured: an English request for an unknown room answered 500."""
    from pathlib import Path

    source = Path("app/queue.py").read_text(encoding="utf-8")
    body = source.split("def _process_camera_all_rooms(", 1)[1].split("\n    def ", 1)[0]

    assert '"No cameras are available"' in body
    assert "http_status=403" in body


def test_a_search_outage_answers_503():
    from pathlib import Path

    source = Path("app/queue.py").read_text(encoding="utf-8")
    body = source.split("def _no_search(", 1)[1].split("\n        self.app.logger.info", 1)[0]

    assert "http_status: int = 503" in body
    assert "http_status=http_status" in body


def test_a_markdown_table_in_a_pdf_is_a_table():
    """Measured 2026-12-03: the pipes reached the reader as body text."""
    import io

    import pdfplumber

    from app.documents_render import render_pdf

    data = render_pdf(
        "# Отчёт\n\n"
        "| Параметр | Значение |\n"
        "|---|---|\n"
        "| Договор | 14-Р |\n"
        "| Пеня | 12,5 % |\n"
    )
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        text = pdf.pages[0].extract_text()

    assert "|" not in text
    assert "14-Р" in text
    assert "12,5 %" in text


def test_the_chat_prompt_says_the_network_tools_run_here():
    """Measured 2026-12-03: two of three English runs answered with a PowerShell
    script instead of calling net_ping, believing the assistant was remote."""
    from pathlib import Path

    prompt = Path("prompts/en/chat.template").read_text(encoding="utf-8")

    assert "run on the installation that hosts you" in prompt
    assert "do not answer with commands to run locally" in prompt


def test_the_chat_prompt_delivers_a_page_as_a_block_even_when_it_names_a_file():
    """Measured 2026-12-11: "create it in one HTML file" went to write_document,
    and the finished page was then replaced by a stray tool call."""
    from pathlib import Path

    en = Path("prompts/en/chat.template").read_text(encoding="utf-8")
    ru = Path("prompts/ru/chat.template").read_text(encoding="utf-8")

    assert 'even when the request says "in one HTML file"' in en
    assert "«в одном HTML-файле»" in ru
    assert "three@0.164.0" in en and "three@0.164.0" in ru
    # Only the person names the file; a name the model invents is not a save.
    assert "A name you invent yourself is not such a request" in en
    assert "Имя, которое придумал ты сам, такой просьбой не является" in ru


def test_the_kernel_does_not_treat_an_html_page_as_a_drawing():
    """Measured 2026-12-11: a 3D HTML page request named the svg-graphics skill."""
    from pathlib import Path

    kernel = Path("prompts/en/kernel.template").read_text(encoding="utf-8")

    assert "An HTML page, a web interface or a 3D scene written as code is not a drawing" in kernel
    assert "never name the\n  svg-graphics skill for it" in kernel
