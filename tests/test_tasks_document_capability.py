# tests/test_tasks_document_capability.py
"""The `document` capability writes and appends from inside a task step."""

import pytest

from app import db, documents_write

pytestmark = pytest.mark.requires_db

LOGIN = "task_document_test"


@pytest.fixture
def env(test_app, tmp_path, monkeypatch):
    root = tmp_path / "documents"
    monkeypatch.setattr(documents_write, "_documents_root", lambda: str(root))
    with test_app.app_context():
        from app.database import get_db

        def clear():
            with get_db() as conn:
                conn.cursor().execute("DELETE FROM documents WHERE user_id = %s", (LOGIN,))

        clear()
        test_app.config["DOCUMENTS_FOLDER"] = str(root)
        yield test_app
        clear()


def _step(**extra):
    return {"id": "s1", "tool": "document", "goal": "log the sighting", "extra": extra}


def test_a_step_writes_a_document(env):
    from app.tasks import runner

    with env.app_context():
        outcome = runner.run_direct_step(
            env, _step(name="peoples", content="09:00 kitchen", format="txt"),
            "", lambda: False, user_id=LOGIN, verify="off",
        )

    assert outcome["status"] == "passed"
    assert "peoples.txt" in outcome["result"]
    assert [d["filename"] for d in db.get_user_documents(LOGIN)] == ["peoples.txt"]


def test_a_goal_that_names_a_spreadsheet_writes_xlsx(env):
    """Measured 2026-12-06: the planner put `rows` in `extra` but no `name`, the
    goal said "named penalty-fix.xlsx", the name was not extracted and the step
    wrote a .md file — the task ended without the requested spreadsheet."""
    from app.tasks import runner

    step = {
        "id": "s1",
        "tool": "document",
        "goal": "Create an xlsx table named penalty-fix.xlsx summarizing the penalty",
        "extra": {"rows": [["Contract", "Penalty"], ["14-R", "18562.5"]]},
    }
    with env.app_context():
        outcome = runner.run_direct_step(env, step, "", lambda: False, user_id=LOGIN, verify="off")

    assert outcome["status"] == "passed", outcome
    assert "penalty-fix.xlsx" in outcome["result"]
    assert [d["filename"] for d in db.get_user_documents(LOGIN)] == ["penalty-fix.xlsx"]


def test_a_markdown_table_in_content_becomes_rows(env):
    """Measured 2026-12-06: the planner/replanner sometimes sends a markdown table
    in `content` with no `rows`; the writer refused it and the task produced no
    spreadsheet. The step runner parses the table instead."""
    import openpyxl

    from app.tasks import runner

    step = {
        "id": "s1",
        "tool": "document",
        "goal": "Create an xlsx table named penalty.xlsx",
        "extra": {"content": "| Contract | Penalty |\n| --- | --- |\n| 14-R | 18562.5 |"},
    }
    with env.app_context():
        outcome = runner.run_direct_step(env, step, "", lambda: False, user_id=LOGIN, verify="off")

    assert outcome["status"] == "passed", outcome
    docs = db.get_user_documents(LOGIN)
    assert [d["filename"] for d in docs] == ["penalty.xlsx"]
    path = f"{env.config['DOCUMENTS_FOLDER']}/{LOGIN}/{docs[0]['id']}.xlsx"
    sheet = openpyxl.load_workbook(path).active
    assert sheet["A2"].value == "14-R"
    assert sheet["B2"].value == "18562.5"


def test_two_steps_append_to_one_file(env):
    from app.tasks import runner

    with env.app_context():
        for line in ("first", "second"):
            runner.run_direct_step(
                env, _step(name="peoples", content=line, format="txt", append=True),
                "", lambda: False, user_id=LOGIN, verify="off",
            )
        docs = db.get_user_documents(LOGIN)

    assert len(docs) == 1
    path = f"{env.config['DOCUMENTS_FOLDER']}/{LOGIN}/{docs[0]['id']}.txt"
    with open(path, encoding="utf-8") as handle:
        assert handle.read().split() == ["first", "second"]


def test_a_refused_append_fails_the_step(env):
    from app.tasks import runner

    db.save_document(LOGIN, "upload-doc", "peoples.txt", 1, ".txt", f"{LOGIN}/upload-doc.txt")
    with env.app_context():
        outcome = runner.run_direct_step(
            env, _step(name="peoples", content="x", format="txt", append=True),
            "", lambda: False, user_id=LOGIN, verify="off",
        )

    assert outcome["status"] == "error"
    # A person reads this line in the task view: a sentence, not the code `append_target`.
    assert outcome["result"].startswith("⚠️ ")
    assert "загрузку" in outcome["result"]   # a localized sentence, not the code `append_target`

@pytest.mark.unit
def test_a_document_name_is_extracted_from_the_instruction():
    """The planner sometimes puts the whole sentence in extra.name.

    Measured 2026-12-07 (G03/G08): the file became
    "Save the penalty result into penalty.xlsx with rows … .xlsx". The goal's
    file token is the name; the explicit name is the fallback.
    """
    from app.tasks.runner import _document_file_name

    assert (
        _document_file_name(
            "Save the penalty calculation result into штраф.xlsx with rows: 12.5 %",
            "Save the penalty calculation result into штраф.xlsx with rows: 12.5 %",
        )
        == "штраф.xlsx"
    )
    assert (
        _document_file_name(
            "Write ip.txt containing all found IPs and the verification result (5).md",
            "Write ip.txt containing all found IPs and the verification result",
        )
        == "ip.txt"
    )
    assert _document_file_name("Отчёт.md", "edit the report") == "Отчёт.md"
    assert _document_file_name("report", "write the report") == "report"
