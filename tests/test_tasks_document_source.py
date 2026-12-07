"""A document step can save what an earlier step produced.

Measured 2026-11-27: "look at the living room, describe it and save the
description to a file" planned step 3 as `document` with
`source_step: 2` and no content — the planner cannot paste text it has not
produced yet — and the writer refused with "nothing to write", leaving the task
with a failed third step.
"""

import pytest

from app.tasks import runner

pytestmark = pytest.mark.unit

SOURCE_TEXT = "На снимке гостиная: серый угловой диван, два кресла-мешка, круглый стол."


class _Written:
    def __init__(self, filename: str, size: int) -> None:
        self.filename = filename
        self.size = size


def _context(app, step: dict) -> runner.DirectStepContext:
    return runner.DirectStepContext(
        app=app,
        step=step,
        context_digest="",
        cancel_check=lambda: False,
        lang="ru",
        response_style="neutral",
        task_request="посмотри что в гостиной и сохрани описание",
        plan_text="",
        user_answers="",
        user_id="valery",
        doc_ids=None,
    )


@pytest.fixture
def capture(monkeypatch):
    calls: dict = {}

    def fake_write(user_id, name, content, fmt, rows=None, append=False, **kwargs):
        calls.update(name=name, content=content, fmt=fmt)
        if not str(content).strip():
            from app.documents_write import DocumentWriteError

            raise DocumentWriteError("empty", "")
        return _Written(name, len(content))

    monkeypatch.setattr("app.documents_write.write_document_file", fake_write)
    monkeypatch.setattr(
        "app.tasks.executor.get_task_steps",
        lambda task_id: [
            {"seq": 1, "status": "passed", "result": "Снимок с камеры: гостиная"},
            # A composing step: the no-source_step fallback carries its text into
            # the document only when the step above is an llm step (v13.7, G04).
            {"seq": 2, "status": "passed", "tool": "llm", "result": SOURCE_TEXT},
            {"seq": 3, "status": "running", "result": ""},
        ],
    )
    return calls


def test_the_text_comes_from_the_source_step(test_app, capture):
    step = {
        "task_id": "t1",
        "seq": 3,
        "tool": "document",
        "source_step": 2,
        "extra": {"name": "Гостиная.txt", "format": "txt"},
    }

    out = runner._run_document_step(_context(test_app, step))

    assert capture["content"] == SOURCE_TEXT
    assert capture["name"] == "Гостиная.txt"
    assert "Гостиная.txt" in out


def test_an_explicit_content_wins_over_the_source_step(test_app, capture):
    step = {
        "task_id": "t1",
        "seq": 3,
        "tool": "document",
        "source_step": 2,
        "extra": {"name": "note.md", "format": "md", "content": "# Своя заметка"},
    }

    runner._run_document_step(_context(test_app, step))

    assert capture["content"] == "# Своя заметка"


def test_a_source_step_that_produced_nothing_still_refuses(test_app, capture):
    step = {
        "task_id": "t1",
        "seq": 3,
        "tool": "document",
        # The source step has not passed yet: nothing to carry over.
        "source_step": 3,
        "extra": {"name": "empty.txt", "format": "txt"},
    }

    with pytest.raises(ValueError):
        runner._run_document_step(_context(test_app, step))


def test_a_step_without_source_step_uses_the_step_above(test_app, capture):
    """The planner also emits "save the description" with no source_step."""
    step = {
        "task_id": "t1",
        "seq": 3,
        "tool": "document",
        "extra": {"name": "Кабинет.txt", "format": "txt"},
    }

    runner._run_document_step(_context(test_app, step))

    # seq 3 falls back to seq 2, which the fixture reports as passed.
    assert capture["content"] == SOURCE_TEXT


def test_the_step_does_not_force_markdown(test_app, capture):
    """A requested ".txt" became ".md" because the runner passed fmt="md"."""
    step = {
        "task_id": "t1",
        "seq": 3,
        "tool": "document",
        "source_step": 2,
        "extra": {"name": "Кабинет.txt"},
    }

    runner._run_document_step(_context(test_app, step))

    assert capture["name"] == "Кабинет.txt"
    assert capture["fmt"] == ""  # the writer derives it from the name


def test_a_name_is_taken_from_the_request_when_the_plan_omits_it(test_app, capture):
    """Measured 2026-11-27: ``extra`` came empty and the goal became the file name."""
    step = {
        "task_id": "t1",
        "seq": 2,
        "tool": "document",
        "source_step": 1,
        "extra": {},
        "goal": 'Записать полученный прогноз в файл "Нижний Новгород - погода 27.11.2026.doc".',
    }

    runner._run_document_step(_context(test_app, step))

    assert capture["name"] == "Нижний Новгород - погода 27.11.2026.doc"
    assert capture["fmt"] == ""


def test_a_quoted_file_name_is_not_taken_from_prose():
    assert runner._quoted_file_name("сохрани описание в файл") == ""
    assert runner._quoted_file_name('сохрани в файл "отчёт.pdf"') == "отчёт.pdf"


def test_an_unquoted_file_name_after_the_word_file_is_taken():
    """The planner also writes "save to file forecast.docx" without quotes."""
    assert runner._quoted_file_name("Сохрани сводку в файл погода-задача.docx") == "погода-задача.docx"
    assert runner._quoted_file_name("save the summary to file weather.docx") == "weather.docx"
    assert runner._quoted_file_name("сохрани описание в файл") == ""
