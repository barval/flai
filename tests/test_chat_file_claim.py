# tests/test_chat_file_claim.py
"""A turn that never wrote a file must not say it did.

Measured 2026-11-28: four write_document calls were refused by the SVG validator
and the answer still read "your diagram is saved as …". The library had no such
file, so the check looks at the tool outcomes, not at the wording.
"""

import pytest

pytestmark = pytest.mark.unit

REFUSED = "⚠️ The SVG is not well-formed XML: no element found: line 1, column 0"
SAVED = "Saved as Plan.svg (3 KB) in your documents."
SAVED_RUN = "mean = 3.0\n\nSaved documents: chart.png, totals.xlsx"


def test_every_write_refused_is_a_file_that_was_not_saved():
    from app.queue import _file_not_saved

    calls = [("write_document", REFUSED), ("write_document", REFUSED), ("activate_skill", "instructions")]

    assert _file_not_saved(calls) is True


def test_one_successful_write_is_a_saved_file():
    from app.queue import _file_not_saved

    assert _file_not_saved([("write_document", REFUSED), ("write_document", SAVED)]) is False


def test_a_drawing_pasted_into_the_answer_is_not_a_written_file():
    """A pasted drawing is shown inline and stored nowhere (v13.8), so it can no
    longer make a refused write look successful."""
    from app.queue import _file_not_saved

    assert _file_not_saved([("write_document", REFUSED)]) is True


def test_no_write_attempt_is_not_a_false_claim():
    from app.queue import _file_not_saved

    assert _file_not_saved([("web_search", "three results")]) is False


def test_a_refused_write_gets_one_more_round():
    """The turn owed a retry or a plain "not created", not a dangling promise."""
    from app.queue import _needs_file_round

    calls = [("write_document", REFUSED)]

    assert _needs_file_round(False, ("write_document",), calls) is True
    assert _needs_file_round(False, ("write_document",), [("write_document", SAVED)]) is False
    assert _needs_file_round(False, ("web_search",), [("web_search", "results")]) is False


def test_a_named_file_that_was_never_written_gets_the_round():
    from app.queue import _needs_file_round

    assert _needs_file_round(True, ("web_search",), [("web_search", "results")]) is True
    assert _needs_file_round(True, ("write_document",), [("write_document", SAVED)]) is False


def test_run_python_output_documents_count_as_saved_files():
    from app.queue import _needs_file_round, _turn_saved_any_file

    calls = [("list_documents", "1 document"), ("run_python", SAVED_RUN)]
    assert _turn_saved_any_file(calls) is True
    assert _needs_file_round(True, ("list_documents", "run_python"), calls) is False
    assert _turn_saved_any_file([("run_python", "Saved documents: chart.png")]) is True
    assert _turn_saved_any_file([("run_python", "Сохранённые документы: chart.png")]) is True
    assert _turn_saved_any_file([("run_python", "No output.")]) is False
    assert _needs_file_round(True, ("run_python",), [("run_python", "No output.")]) is True


def test_the_missing_file_round_forces_the_tool_that_matches_what_ran():
    from app.queue import _corrective_file_tool

    both = frozenset({"list_documents", "run_python", "write_document"})
    assert _corrective_file_tool(("list_documents", "run_python"), both) == "run_python"
    assert _corrective_file_tool(("list_documents",), both) == "write_document"
    assert _corrective_file_tool(("run_python",), frozenset({"write_document"})) == "write_document"


def test_run_python_schema_warns_about_the_output_cap():
    """The whole-sheet print reached the 4000-char bound and the model looped."""
    from app.tools import _RUN_PYTHON_DEFINITION

    description = _RUN_PYTHON_DEFINITION["function"]["description"]
    assert "4000" in description
    assert "compact" in description.lower()


def test_a_printed_file_tool_call_is_recognised():
    """Measured 2026-11-28 (E16): 6 466 chars of `write_document(...)` as the answer."""
    from app.queue import _leaked_file_call

    assert _leaked_file_call('write_document(name="Схема", format="svg", content="<svg …')
    assert _leaked_file_call('Some text\n`edit_document(document_id=3, content="…")')
    assert not _leaked_file_call("I used write_document() to save the file.")


def test_an_invented_file_claim_is_recognised():
    """Measured 2026-11-29 (E07): an answer claimed a saved file that had no row."""
    from app.queue import _answer_claims_file

    assert _answer_claims_file("Я создал файл **таблица (4).xlsx** с двумя листами.")
    assert _answer_claims_file("The report was saved as report.md.")
    assert not _answer_claims_file("В отчёте report.docx сказано, что срок — март.")
    assert not _answer_claims_file("⚠️ Файл не создан: запись отклонила проверка содержимого.")
    assert not _answer_claims_file("The file was not created; nothing was saved.")


def test_a_promised_action_is_recognised():
    """Measured 2026-11-29 (D02): "Now I'll ping the first one" ended the turn."""
    from app.queue import _promises_action

    assert _promises_action("Now I'll ping the first one and save the report.")
    assert _promises_action("I will check the domain next.")
    assert _promises_action("Сейчас проверю пинг и сохраню отчёт.")
    assert not _promises_action("I'll explain the results below.")
    assert not _promises_action("The report was saved as report.md.")
    assert not _promises_action("")


def test_a_request_to_save_a_report_counts_as_a_file_request():
    """Measured 2026-11-29 (D02): "save a report" named no file and nothing was written."""
    from app.queue import _file_asked

    assert _file_asked("Find every IP in the register, ping the first one and save a report")
    assert _file_asked("Сохрани таблицу расходов")
    assert _file_asked("Сделай заметку о встрече")
    assert not _file_asked("What is the weather in Kazan?")
    assert not _file_asked("I'll explain the results below.")


def test_a_refused_html_write_hands_back_the_page_already_written():
    """The arguments held the whole page; retrying the call produced bad JSON."""
    import json

    from app.queue import _refused_html_page

    content = "<!DOCTYPE html>\n<html><body>snow</body></html>"
    call = {"function": {"name": "write_document", "arguments": json.dumps(
        {"name": "snow.html", "format": "html", "content": content}
    )}}

    assert _refused_html_page([call], REFUSED) == content


def test_raw_newlines_in_the_arguments_do_not_lose_the_page():
    from app.queue import _refused_html_page

    content = "<!DOCTYPE html>\n<html><body>cube</body></html>"
    raw = '{"name": "cube.html", "format": "html", "content": "' + content + '"}'

    assert _refused_html_page([{"function": {"name": "write_document", "arguments": raw}}], REFUSED) == content


def test_a_successful_or_non_html_write_is_not_recovered():
    import json

    from app.queue import _refused_html_page

    html_call = {"function": {"name": "write_document", "arguments": json.dumps(
        {"name": "snow.html", "content": "<!DOCTYPE html><html></html>"}
    )}}
    report_call = {"function": {"name": "write_document", "arguments": json.dumps(
        {"name": "report.md", "format": "md", "content": "# Report"}
    )}}

    assert _refused_html_page([html_call], SAVED) == ""
    assert _refused_html_page([report_call], REFUSED) == ""


def test_an_html_page_is_not_a_document_request():
    """A page is answered as a ```html block, so "create it in one HTML file" is
    not a promise of a document. Measured 2026-12-11: the missing-writer round
    demanded write_document for a finished scene and the page was replaced."""
    from app.queue import _file_asked

    assert _file_asked("Создай в одном HTML-файле 3D-анимацию с ёлкой") is False
    assert _file_asked("Make a web page with a clock") is False
    assert _file_asked("Сделай веб-страницу с часами") is False


def test_a_page_asked_to_be_kept_is_still_a_document():
    from app.queue import _file_asked

    assert _file_asked("Сохрани страницу в документы") is True
    assert _file_asked("Save the page as a document") is True


def test_an_ordinary_file_request_is_unchanged():
    from app.queue import _file_asked

    assert _file_asked("Сохрани отчёт в report.pdf") is True
    assert _file_asked("Создай таблицу расходов") is True
    assert _file_asked("Как дела?") is False
