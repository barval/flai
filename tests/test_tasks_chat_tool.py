# tests/test_tasks_chat_tool.py
"""A task step can call any chat tool, through the same gate the chat uses.

The gate is `execute_tool`, which is what keeps the per-user permission, the rate limit
and the audit single-sourced: a second dispatcher inside the task runner would be a
second place for them to drift.
"""

import pytest

pytestmark = pytest.mark.unit


def _step(tool_name: str, arguments: dict | None = None) -> dict:
    return {
        "id": "s1",
        "tool": "chat_tool",
        "goal": "check the host",
        "extra": {"tool": tool_name, "arguments": arguments or {}},
    }


def test_a_chat_tool_step_runs_through_execute_tool(test_app, monkeypatch):
    from app.tasks import runner

    seen = {}

    def fake_execute(name, arguments, context):
        seen.update(name=name, arguments=arguments, user=context.get("user_id"))
        return "64 bytes from 8.8.8.8"

    monkeypatch.setattr("app.tools.execute_tool", fake_execute)
    with test_app.app_context():
        outcome = runner.run_direct_step(
            test_app, _step("write_document", {"name": "n", "content": "c"}), "", lambda: False,
            user_id="alice", verify="off",
        )

    assert seen == {"name": "write_document", "arguments": {"name": "n", "content": "c"}, "user": "alice"}
    assert outcome["result"].startswith("64 bytes")
    assert outcome["status"] == "passed"


def test_an_invented_tool_is_refused_not_executed(test_app, monkeypatch):
    from app.tasks import runner

    monkeypatch.setattr("app.tools.execute_tool", lambda *a, **k: pytest.fail("must not run"))
    with test_app.app_context():
        outcome = runner.run_direct_step(test_app, _step("rm"), "", lambda: False, user_id="alice", verify="off")

    assert outcome["status"] == "error"
    assert "rm" in outcome["result"]


def test_a_refusal_from_the_tool_fails_the_step(test_app, monkeypatch):
    from app.tasks import runner
    from app.tasks import runner as runner_module

    monkeypatch.setattr("app.tools.execute_tool", lambda *a, **k: "⚠️ Сетевые инструменты Вам недоступны.")
    monkeypatch.setattr(runner_module, "_allowed_chat_tools", lambda: {"net_ping"})
    with test_app.app_context():
        outcome = runner.run_direct_step(
            test_app, _step("net_ping", {"host": "8.8.8.8"}), "", lambda: False, user_id="bob", verify="off"
        )

    assert outcome["status"] == "error"
    assert "недоступны" in outcome["result"]


def test_the_allowed_set_is_the_chat_catalogue(test_app):
    from app.tasks.runner import _allowed_chat_tools

    with test_app.app_context():
        names = _allowed_chat_tools()

    # The catalogue is live: net_* appears only when its sidecar answers, so the
    # always-present tools are what this test pins.
    assert "web_search" in names and "write_document" in names
    assert "python" not in names and "sh" not in names and "activate_skill" not in names


@pytest.mark.requires_db
def test_a_planned_step_keeps_its_extra_all_the_way_to_the_row(test_app):
    """The plan carries `extra`; without it a chat_tool step arrives with no tool name.

    This is the path a real task takes — plan → step row → runner — and the earlier
    tests built the step by hand, which is exactly how a dead feature passed them.
    """
    from app.tasks import executor as ex
    from app.tasks.executor import get_task_steps
    from app.tasks.store import create_task

    plan = ex._parse_plan(
        '{"title": "t", "steps": [{"seq": 1, "goal": "g", "tool": "chat_tool", '
        '"checkpoint_criteria": "c", "extra": {"tool": "write_document", "arguments": {"name": "n"}}}]}'
    )

    with test_app.app_context():
        from app.database import init_db

        init_db()
        task_id = create_task(
            user_id="alice", task_class=5, title="t", lang="en", response_style="neutral"
        )
        executor = ex.TaskExecutor(test_app)
        executor._create_plan_step_rows(task_id, plan["steps"])
        row = get_task_steps(task_id)[0]

    assert row["extra"]["tool"] == "write_document"
    assert row["extra"]["arguments"] == {"name": "n"}


def test_a_plan_carries_at_most_two_skills():
    from app.tasks.executor import _parse_plan

    plan = _parse_plan(
        '{"title": "t", "skills": ["a", "b", "c"], "steps": [{"seq": 1, "goal": "g", "tool": "llm"}]}'
    )

    assert plan["skills"] == ["a", "b"]


def test_the_planner_sees_the_live_chat_tool_names(test_app):
    """The capability prose says "exactly as the chat catalogue names them".

    Measured 2026-11-27: the planner never saw a single name, invented
    "network_check", and the step failed on every attempt.
    """
    from app.tasks.executor import _capabilities_section

    section = _capabilities_section(lang="en", app=test_app)

    tool_lines = [line for line in section.splitlines() if "Available tools:" in line]
    assert tool_lines, "chat_tool must list the catalogue"
    line = tool_lines[0]
    assert "web_search" in line
    assert "write_document" in line
    assert "activate_skill" not in line
    # Names alone were not enough: net_ping was called with {"domain": …} while the
    # tool takes "host" (the sidecar is not up in tests, so the pair is checked on
    # a tool the catalogue always carries). The parameters travel with the name.
    assert "rag_search(query" in line
    # "?" marks an optional parameter, so the planner knows what it may omit.
    assert "top_k?" in line


def test_the_invented_tool_is_recovered_from_the_failure(monkeypatch):
    import app.tasks.executor as ex

    executor = ex.TaskExecutor()
    monkeypatch.setattr(
        ex,
        "get_task_steps",
        lambda task_id: [
            {"seq": 1, "status": "failed", "last_error": "tool 'network_check' is not in the chat catalogue; available: …"}
        ],
    )

    assert executor._unknown_tool_from_failure("t1", 1) == "network_check"
    assert executor._unknown_tool_from_failure("t1", 2) == ""


def test_a_question_that_cannot_be_answered_is_recognised(monkeypatch):
    import app.tasks.executor as ex

    executor = ex.TaskExecutor()
    monkeypatch.setattr(
        ex,
        "get_task_steps",
        lambda task_id: [{"seq": 1, "status": "failed", "last_error": "tool 'network_check' is not in the chat catalogue"}],
    )
    question = [{"goal": "How should the report be finished?", "user_input_expected": True}]
    redo = [{"goal": "Ping the host", "tool": "chat_tool", "extra": {"tool": "net_ping"}}]

    assert executor._unanswerable_question_after_unknown_tool("t1", 1, question) is True
    assert executor._unanswerable_question_after_unknown_tool("t1", 1, redo) is False
    assert executor._unanswerable_question_after_unknown_tool("t1", 1, []) is False


def test_the_task_fails_instead_of_waiting_for_an_answer(monkeypatch):
    """A user cannot add a tool to the catalogue, so the question is a dead end."""
    import app.tasks.executor as ex

    executor = ex.TaskExecutor()
    task = {"id": "t1", "lang": "ru", "step_plan": {"steps": [{"goal": "ping", "tool": "chat_tool"}]}}
    failed: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        ex,
        "get_task_steps",
        lambda task_id: [{"seq": 1, "status": "failed", "last_error": "tool 'network_check' is not in the chat catalogue"}],
    )
    monkeypatch.setattr(ex, "get_task", lambda task_id: task)
    monkeypatch.setattr(executor, "_plan_dict", lambda t: t["step_plan"])
    monkeypatch.setattr(executor, "_is_redo_of", lambda prev, cand: False)
    monkeypatch.setattr(executor, "_fail_task", lambda task_id, lang, message: failed.append((task_id, lang, message)))
    monkeypatch.setattr(executor, "_publish_task_update", lambda task_id: None)

    out = executor._apply_replan(
        task, 1, [{"goal": "Как продолжить формирование отчёта?", "tool": "llm", "user_input_expected": True}]
    )

    assert out is task
    assert failed and failed[0][0] == "t1"
    assert "network_check" in failed[0][2]


def test_a_step_without_a_tool_name_says_what_is_missing(test_app):
    from app.tasks import runner

    with test_app.app_context():
        outcome = runner.run_direct_step(test_app, _step(""), "", lambda: False, user_id="alice", verify="off")

    assert outcome["status"] == "error"
    assert "extra.tool is empty" in outcome["result"]
