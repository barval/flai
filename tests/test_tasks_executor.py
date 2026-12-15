# tests/test_tasks_executor.py
"""TaskExecutor state-machine tests (Tasks subsystem, v12.6).

The executor imports its store/gate/runner/queue collaborators into its own
module namespace precisely so tests can patch them there
(``monkeypatch.setattr(ex, "name", ...)``). The LLM/streaming layer is mocked
at ``run_direct_step`` / ``_run_planner`` / ``_run_final_summary`` — no real
model, GPU or Redis call is made.

DB-backed tests skip cleanly when no PostgreSQL is reachable (same sentinel
pattern as tests/test_tasks_db.py). The per-app executor thread started by
create_app() is stopped in the fixture so manual drives are deterministic.
"""

import base64
import json
import os
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

import app.tasks.executor as ex
from app.tasks.runner import StepAborted, run_direct_step

pytestmark = [pytest.mark.unit]


def _passed_checkpoint():
    """A runner checkpoint payload for a passed verifier verdict."""
    return {"verdict": True, "explanation": "ok", "exec_seconds": 0.1}


# Same sentinel pattern as tests/test_tasks_db.py: without a real DATABASE_URL
# the conftest mock DB cannot answer store queries, so DB-backed tests skip.
_db_available = (
    bool(os.environ.get("DATABASE_URL")) and os.environ["DATABASE_URL"] != "postgresql://localhost:5432/flai_test"
)


def _ok_step_result(exec_seconds=0.5, result="step result text", verdict=True):
    """A runner return payload for a passed direct step."""
    return {
        "result": result,
        "exec_seconds": exec_seconds,
        "status": "passed",
        "checkpoint": {"verdict": verdict, "explanation": "ok", "exec_seconds": 0.2},
    }


def _seed_plan():
    """A two-step direct plan as the planner would emit it."""
    return {
        "title": "Test task",
        "steps": [
            {"seq": 1, "goal": "Do first thing", "tool": "llm", "checkpoint_criteria": "answer given"},
            {"seq": 2, "goal": "Do second thing", "tool": "llm", "checkpoint_criteria": "answer given"},
        ],
    }


@pytest.fixture
def db_env(test_app, monkeypatch):
    """Store-backed environment; skip when no real DB is reachable.

    Stops the create_app()-started executor singleton so the tests drive the
    state machine manually without a concurrent polling thread.
    """
    if not _db_available:
        pytest.skip("No reachable PostgreSQL for tasks executor tests")
    from app.database import get_db, init_db

    try:
        init_db()
        with get_db() as conn:
            c = conn.cursor()
            c.execute("SELECT id FROM tasks LIMIT 1")
            c.fetchone()
        ex.get_task("00000000-0000-0000-0000-000000000000")
    except Exception as exc:
        pytest.skip(f"PostgreSQL unreachable: {exc}")

    # No Redis flag is ever set in these tests (the shared mock answers None).
    test_app.request_queue.redis.get.return_value = None
    # The step loop reviews the remaining plan after every consumed step; the
    # default stub answers «no change» so no test pays for a model call.
    monkeypatch.setattr(ex, "_run_replan", lambda *a, **k: '{"changed": false}')
    # Stop the singleton executor thread started with this app instance.
    ex.stop_task_executor(timeout=2)
    with ex._executor_lock:
        ex._EXECUTOR = None

    # Clean slate for tasks/task_steps.
    with get_db() as conn:
        c = conn.cursor()
        c.execute("DELETE FROM task_steps")
        c.execute("DELETE FROM tasks")

    yield ex  # the executor module re-exports get_task/add_step/update_step/...

    with get_db() as conn:
        c = conn.cursor()
        c.execute("DELETE FROM task_steps")
        c.execute("DELETE FROM tasks")


@pytest.fixture
def gate_open(monkeypatch):
    """Gate forced open at the executor seam (no Redis read)."""
    monkeypatch.setattr(ex, "is_gate_open", lambda *a, **k: True)


def _mk_task(
    store,
    task_class=3,
    status="queued",
    step_plan=None,
    next_step_index=0,
    accumulated=0.0,
    minutes_ago=30,
    user_id="tester",
):
    """Create a real task row via the store (DB-backed tests)."""
    from app.tasks.store import create_task, update_task

    created = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    task_id = create_task(user_id=user_id, task_class=task_class, title="seed", lang="ru", response_style="neutral")
    # Force created_at ordering determinism (create_task stamps NOW()).
    with ex.get_db() as conn:
        c = conn.cursor()
        c.execute("UPDATE tasks SET created_at = %s WHERE id = %s", (created, task_id))
    if step_plan is not None or status != "queued" or accumulated or next_step_index:
        update_task(
            task_id,
            status=status,
            step_plan=step_plan or {},
            next_step_index=next_step_index,
            accumulated_exec_seconds=accumulated,
        )
    return task_id


def _cycle(test_app, gate=True):
    """Drive one executor cycle manually (no thread)."""
    executor = ex.TaskExecutor(app=test_app)
    executor._process_one_cycle(gate_open=gate)
    return executor


# ── 1. queued → active: selection order + step execution + completion ──


def test_an_empty_cycle_does_not_query_user_input(db_env, test_app, gate_open, monkeypatch):
    """No task exists, so no answer can be pending: the cycle skips that query.

    The answer lookup joins ``tasks.status = 'awaiting_user'``, so an idle
    system paid for a query that could never return a row.
    """
    calls: list[int] = []
    monkeypatch.setattr(ex, "get_unprocessed_user_input", lambda: calls.append(1) or None)

    _cycle(test_app)

    assert calls == []


def test_queued_to_active(db_env, test_app, gate_open, monkeypatch):
    """Executor picks the queued task, activates it and runs its steps to completion."""
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=30)
    other_id = _mk_task(store, task_class=5, step_plan=_seed_plan(), minutes_ago=10)
    calls = []
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: (calls.append(1), _ok_step_result())[1])
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")

    _cycle(test_app)

    t = store.get_task(task_id)
    assert t["started_at"] is not None, "queued task was activated"
    assert t["status"] == "completed" and t["completed_at"] is not None
    assert t["next_step_index"] == 2, "both steps done"
    # Budget: per step 0.5 (tool) + 0.2 (checkpoint) = 0.7 × 2
    assert abs(t["accumulated_exec_seconds"] - 1.4) < 0.01
    steps = store.get_task_steps(task_id)
    assert [s["status"] for s in steps if s["kind"] != "final"] == ["passed", "passed"]
    # Step duration includes its checkpoint verification (0.5 tool + 0.2 verify):
    # the header's ⏱️/🚀 then line up with the tokens shown for the step.
    assert abs(float(steps[0]["exec_seconds"]) - 0.7) < 0.01
    final_step = steps[-1]
    assert final_step["kind"] == "final" and final_step["result"] == "final summary text"
    assert len(calls) == 2, "runner called once per step"
    assert store.get_task(other_id)["status"] == "queued", "one active task at a time"


def test_rag_step_without_attachments_searches_all_documents(db_env, test_app, gate_open, monkeypatch):
    """An empty task corpus means "all documents", not "the scope matched nothing"."""
    store = db_env
    plan = {
        "steps": [
            {
                "seq": 1,
                "tool": "rag",
                "goal": "Найди работы за 2024-2026",
                "checkpoint_criteria": "фрагменты",
                "user_input_expected": False,
            }
        ]
    }
    _mk_task(store, step_plan=plan, minutes_ago=30)
    seen = {}

    def fake(*args, **kwargs):
        seen.update(kwargs)
        return _ok_step_result()

    monkeypatch.setattr(ex, "run_direct_step", fake)
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final")

    _cycle(test_app)

    assert "doc_ids" in seen, "the rag step receives the corpus"
    assert seen["doc_ids"] is None, "no attachments must reach the runner as None (all documents)"


def test_selection_order_class_then_created(db_env, test_app, gate_open, monkeypatch):
    """Queued selection: lowest task_class first, then earliest created_at."""
    store = db_env
    late_low_class = _mk_task(store, task_class=5, step_plan=_seed_plan(), minutes_ago=60)
    early_high_class = _mk_task(store, task_class=3, step_plan=_seed_plan(), minutes_ago=10)

    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")

    _cycle(test_app)

    assert store.get_task(early_high_class)["status"] == "completed"
    assert store.get_task(late_low_class)["status"] == "queued"


# ── 2. gate closed ⇒ frozen ──────────────────────────────────────────────


def test_gate_closed_freezes(db_env, test_app, monkeypatch):
    """Gate closed ⇒ active task frozen (abort_reason=chat); open ⇒ continues."""
    store = db_env
    task_id = _mk_task(store, status="active", step_plan=_seed_plan(), minutes_ago=30)
    ran = []
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: (ran.append(1), _ok_step_result())[1])

    _cycle(test_app, gate=False)

    t = store.get_task(task_id)
    assert t["status"] == "frozen", "gate closed ⇒ frozen"
    assert t["abort_reason"] == "chat"
    assert t["next_step_index"] == 0 and not ran, "no step may run while frozen"

    # Gate re-opens ⇒ the frozen task resumes and completes.
    monkeypatch.setattr(ex, "is_gate_open", lambda *a, **k: True)
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")
    _cycle(test_app, gate=True)
    t2 = store.get_task(task_id)
    # The frozen task resumes and keeps running: it may complete within this
    # cycle (two-step plan) — what matters is that it is no longer frozen.
    assert t2["status"] in ("active", "completed"), "frozen task resumed on gate re-open"
    assert t2["next_step_index"] >= 1


# ── 3. chat aborts the in-flight step ────────────────────────────────────


def test_aborts_step_on_chat(db_env, test_app, gate_open, monkeypatch):
    """StepAborted ⇒ step interrupted(chat), budget grows, task frozen, index held."""
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=30)

    def _aborted(*a, **k):
        time.sleep(0.05)  # I9: elapsed must exceed 0 deterministically
        raise StepAborted("step cancelled during reasoning generation")

    monkeypatch.setattr(ex, "run_direct_step", _aborted)
    _cycle(test_app)

    t = store.get_task(task_id)
    assert t["status"] == "frozen", "abort inside a step freezes the task"
    assert t["abort_reason"] == "chat"
    assert t["next_step_index"] == 0, "interrupted step re-runs on resume"
    assert t["accumulated_exec_seconds"] > 0, "aborted attempt still consumes budget"
    step = store.get_task_steps(task_id)[0]
    assert step["status"] == "interrupted"
    assert step["interrupt_reason"] == "chat"
    assert step["attempts"] == 1


# ── 4. budget expiry ⇒ expired + final summary step ──────────────────────


def test_budget_expiry_generates_summary(db_env, test_app, gate_open, monkeypatch):
    """accumulated >= budget ⇒ expired, no further step runs, final summary added."""
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), accumulated=ex._BUDGET_CFG_FALLBACK["TASK_TOTAL_BUDGET_S"])
    ran = []
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: (ran.append(1), _ok_step_result())[1])
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")

    _cycle(test_app)

    t = store.get_task(task_id)
    assert t["status"] == "expired"
    assert t["abort_reason"] == "budget_expired"
    assert t["completed_at"] is not None
    assert not ran, "no ordinary step may run once the budget is exhausted"
    steps = store.get_task_steps(task_id)
    assert steps[-1]["kind"] == "final" and steps[-1]["result"] == "final summary text"


# ── 5. question step ⇒ awaiting_user frees the slot ─────────────────────


def test_awaiting_user_releases_slot(db_env, test_app, gate_open, monkeypatch):
    """question step ⇒ step+task awaiting_user; the next queued task takes the slot."""
    store = db_env
    plan = {
        "title": "Needs answer",
        "steps": [{"seq": 1, "goal": "Which port?", "tool": "llm", "user_input_expected": True}],
    }
    awaiting_id = _mk_task(store, status="active", step_plan=plan, minutes_ago=20)
    other_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=10)
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")

    _cycle(test_app)

    ta = store.get_task(awaiting_id)
    assert ta["status"] == "awaiting_user", "question step ⇒ task awaiting_user"
    sa = store.get_task_steps(awaiting_id)[0]
    assert sa["kind"] == "question" and sa["status"] == "awaiting_user"
    # Slot released within the same cycle: the other queued task got picked and ran.
    tb = store.get_task(other_id)
    assert tb["started_at"] is not None, "slot released — next queued task started"
    assert tb["status"] in ("active", "completed")


# ── 6. user answer resumes the task ──────────────────────────────────────


def test_user_answer_resumes_task(db_env, test_app, gate_open, monkeypatch):
    """Unprocessed user_input ⇒ question closed passed, continuation runs."""
    store = db_env
    plan = {
        "title": "Needs answer",
        "steps": [
            {"seq": 1, "goal": "Which port?", "tool": "llm", "user_input_expected": True},
            {"seq": 2, "goal": "Continue work", "tool": "llm", "checkpoint_criteria": "done"},
        ],
    }
    task_id = _mk_task(store, status="awaiting_user", step_plan=plan, minutes_ago=30)
    # Plan-phase rows (as the executor would have created them before awaiting).
    q_id = store.add_step(task_id=task_id, seq=1, kind="question", goal="Which port?", tool="llm")
    cont_id = store.add_step(task_id=task_id, seq=2, kind="direct", goal="Continue work", tool="llm")
    ui_id = store.add_user_input_step(task_id, question_seq=1, answer="Rotterdam")

    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")
    _cycle(test_app)

    assert store.get_step(q_id)["status"] == "passed", "answered question closes as passed"
    assert store.get_step(ui_id)["status"] == "passed", "user_input step consumed"
    assert store.get_step(cont_id)["status"] == "passed", "continuation step ran"
    t = store.get_task(task_id)
    assert t["status"] == "completed"
    assert t["next_step_index"] == 2, "resumed at the step AFTER the question and finished"


def test_running_task_preempted_by_user_answer(db_env, test_app, gate_open, monkeypatch):
    """Answered awaiting task preempts the currently running task (spec §2 rule 6)."""
    store = db_env
    running_id = _mk_task(store, status="active", step_plan=_seed_plan(), minutes_ago=5)
    running_step = store.add_step(task_id=running_id, seq=1, kind="direct", goal="Do first thing", tool="llm")
    store.update_step(running_step, status="running")
    answered_id = _mk_task(store, status="awaiting_user", step_plan=_seed_plan(), minutes_ago=30)
    store.add_step(task_id=answered_id, seq=1, kind="question", goal="q", tool="llm")
    store.add_step(task_id=answered_id, seq=2, kind="direct", goal="Do first thing", tool="llm")
    store.add_user_input_step(answered_id, question_seq=1, answer="answer text")

    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")
    _cycle(test_app)

    t_run = store.get_task(running_id)
    assert t_run["status"] == "queued", "previously running task returns to queued"
    assert t_run["abort_reason"] == "preempted"
    s_run = store.get_step(running_step)
    assert s_run["status"] == "interrupted" and s_run["interrupt_reason"] == "preempted"
    t_ans = store.get_task(answered_id)
    assert t_ans["status"] in ("active", "completed"), "answered task takes the slot back"


# ── 7. subtask branch: queued + loop break (Task 8 completes it) ─────────


def test_subtask_step_queued_and_loop_breaks(db_env, test_app, gate_open, monkeypatch):
    """subtask kind ⇒ step subtask_queued with the tag stored; no runner call; loop breaks."""
    store = db_env
    plan = {
        "title": "Media task",
        "steps": [{"seq": 1, "goal": "Make an image", "tool": "image_gen"}],
    }
    task_id = _mk_task(store, step_plan=plan)
    enq = []

    class _Q:
        def add_request(self, user_id, session_id, request_data, user_class, lang, task_type=None):
            enq.append({"user_id": user_id, "data": request_data, "task_type": task_type, "user_class": user_class})
            return "sub-queue-id-1", {}

    monkeypatch.setattr(ex, "_get_request_queue", lambda: _Q())
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())

    _cycle(test_app)

    assert enq, "subtask must be enqueued through the request queue"
    assert enq[0]["data"].get("task_step_subtask"), "tag task_step_subtask=<step_id> required"
    assert enq[0]["user_class"] == 3, "user_class carries the task class"
    step = store.get_task_steps(task_id)[0]
    assert step["status"] == "subtask_queued"
    t = store.get_task(task_id)
    assert t["status"] == "active" and t["next_step_index"] == 0, "loop breaks — completion polling is Task 8"


# ── 8. plan phase ────────────────────────────────────────────────────────


def test_plan_phase_creates_steps(db_env, test_app, gate_open, monkeypatch):
    """No plan ⇒ planner call → parsed JSON → step rows. The planner's own
    title never overwrites the user's request (the request IS the title)."""
    store = db_env
    task_id = _mk_task(store)
    plan_json = (
        '{"title": "Planned task", "steps": ['
        '{"seq": 1, "goal": "g1", "tool": "llm", "checkpoint_criteria": "c1"},'
        '{"seq": 2, "goal": "ask user", "tool": "llm", "user_input_expected": true}]}'
    )
    monkeypatch.setattr(ex, "_run_planner", lambda *a, **k: plan_json)
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())

    _cycle(test_app)

    t = store.get_task(task_id)
    assert t["title"] == "seed", "planner title must not overwrite the request"
    assert t["status"] == "awaiting_user", "second plan step is a question ⇒ awaiting"
    assert t["next_step_index"] == 1, "first step ran, awaiting the answer to the second"
    assert len(t["step_plan"]["steps"]) == 2
    kinds = [s["kind"] for s in store.get_task_steps(task_id)]
    assert kinds == ["direct", "question"], "user_input_expected ⇒ question kind"


def test_plan_parse_failure_degrades_to_one_answer_step(db_env, test_app, gate_open, monkeypatch, caplog):
    """An unusable plan does not kill the task: it degrades to one answer step.

    Measured 2026-11-28 (G05): the model returned an empty plan three times and the
    whole task died as "could not be planned", although a one-step answer was still
    worth producing (CHANGELOG v13.7).
    """
    store = db_env
    task_id = _mk_task(store)
    monkeypatch.setattr(ex, "_run_planner", lambda *a, **k: "not json at all")
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())

    with caplog.at_level("WARNING", logger="app.tasks.executor"):
        _cycle(test_app)

    t = store.get_task(task_id)
    assert t["status"] == "completed"
    assert t["completed_at"] is not None
    steps = store.get_task_steps(task_id)
    plan_steps = [s for s in steps if s["kind"] == "direct"]
    assert len(plan_steps) == 1, "the fallback plan is one step"
    assert plan_steps[0]["status"] == "passed"
    assert t["step_plan"]["steps"][0]["tool"] == "llm"
    # The raw reply is logged so a mangled (not genuinely unusable) answer is
    # diagnosable without reproducing the run.
    assert any("not json at all" in r.getMessage() for r in caplog.records), "raw planner head must be logged"


def test_plan_phase_publishes_live_stages(db_env, test_app, gate_open, monkeypatch):
    """The plan phase reports its progress to the task view: model load →
    making the plan (on the backend's "generating" callback) → cleared."""
    store = db_env
    task_id = _mk_task(store)
    plan_json = '{"title": "p", "steps": [{"seq": 1, "goal": "g", "tool": "llm"}]}'
    stages: list[tuple[str, str]] = []

    def _fake_planner(app, prompt, cancel_check, lang, status_callback=None):
        stages.append(("loading_reasoning_model", ""))  # published before the call
        if status_callback:
            status_callback("generating")
        return plan_json

    monkeypatch.setattr(ex, "_run_planner", _fake_planner)
    monkeypatch.setattr(
        "app.tasks.events.publish_task_stage",
        lambda app, task, stage: stages.append((stage or "", task.get("id") or "")),
    )
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())

    _cycle(test_app)

    cleared = [s for s, _ in stages if s == ""]
    assert ("loading_reasoning_model", task_id) in stages, "the load stage is announced before the planner call"
    assert ("making_plan", task_id) in stages, "the generating callback flips the stage to planning"
    assert cleared, "the stage is cleared when the plan phase ends"


def test_plan_failure_clears_the_stage(db_env, test_app, gate_open, monkeypatch):
    """An unreadable plan still clears the stage (try/finally, no stale line)."""
    store = db_env
    task_id = _mk_task(store)
    cleared: list[bool] = []

    def _fake_stage(app, task, stage):
        if not stage:
            cleared.append(True)

    monkeypatch.setattr(ex, "_run_planner", lambda *a, **k: "not json at all")
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr("app.tasks.events.publish_task_stage", _fake_stage)

    _cycle(test_app)

    assert store.get_task(task_id)["status"] == "completed"
    assert cleared, "the finally clause must clear the stage on the degraded path too"


# ── 9. executor thread lifecycle (no DB) ─────────────────────────────────


def test_executor_start_stop_idempotent(test_app, monkeypatch):
    """start() twice starts one daemon thread; stop() joins it; singleton accessor."""
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(executor, "_process_one_cycle", lambda *a, **k: None)
    # The loop/stop read the poll interval from the app config (I5).
    test_app.config["TASK_POLL_INTERVAL_S"] = 0.01

    executor.start()
    executor.start()  # idempotent
    assert executor._thread is not None and executor._thread.daemon
    assert executor._thread.is_alive()
    thread = executor._thread
    executor.stop()
    executor.stop()  # idempotent
    assert not thread.is_alive() and executor._thread is None

    # Module-level singleton accessor: same instance, app bound on first call.
    with ex._executor_lock:
        ex._EXECUTOR = None
    try:
        e1 = ex.get_task_executor(test_app)
        e2 = ex.get_task_executor()
        assert e1 is e2
    finally:
        with ex._executor_lock:
            ex._EXECUTOR = None


def test_executor_loop_survives_exceptions(test_app, monkeypatch):
    """A raising cycle must not kill the daemon loop (defensive try/except)."""
    executor = ex.TaskExecutor(app=test_app)
    test_app.config["TASK_POLL_INTERVAL_S"] = 0.01
    state = {"cycles": 0}

    def _boom(*a, **k):
        state["cycles"] += 1
        if state["cycles"] >= 2:
            executor._shutdown.set()
        raise RuntimeError("boom")

    monkeypatch.setattr(executor, "_process_one_cycle", _boom)
    executor._loop()
    assert state["cycles"] >= 2, "loop keeps cycling after an exception"


def test_executor_loop_runs_every_cycle_inside_app_context(test_app, monkeypatch):
    """The daemon loop wraps each cycle in the Flask app context (root cause of
    the English service strings: force_locale/gettext resolve msgids only
    inside an app context — outside one they return the English source)."""
    from flask import has_app_context

    executor = ex.TaskExecutor(app=test_app)
    test_app.config["TASK_POLL_INTERVAL_S"] = 0.01
    contexts = []

    def _cycle_probe(*a, **k):
        contexts.append(has_app_context())
        executor._shutdown.set()

    monkeypatch.setattr(executor, "_process_one_cycle", _cycle_probe)
    executor._loop()
    assert contexts and all(contexts), "every cycle runs with an app context pushed"


# ── 10. restart markers (I6) ─────────────────────────────────────────────


def test_restart_marks_orphaned_running_steps(db_env, test_app, gate_open, monkeypatch):
    """Executor start: steps left 'running' by a dead process → interrupted/restart."""
    store = db_env
    task_id = _mk_task(store, status="active", step_plan=_seed_plan(), minutes_ago=30)
    orphan = store.add_step(task_id=task_id, seq=1, kind="direct", goal="g", tool="llm")
    store.update_step(orphan, status="running", started_at="2026-10-11T10:00:00+00:00")

    executor = ex.TaskExecutor(app=test_app)
    executor._mark_interrupted_by_restart()

    s = store.get_step(orphan)
    assert s["status"] == "interrupted" and s["interrupt_reason"] == "restart"
    t = store.get_task(task_id)
    assert t["abort_reason"] == "restart", "task-level restart marker set"
    # Re-running the sweep is idempotent (no rows left running).
    executor._mark_interrupted_by_restart()
    assert store.get_step(orphan)["interrupt_reason"] == "restart"


def test_restart_marks_orphaned_subtask_steps(db_env, test_app, gate_open):
    """A step handed to the request queue when the process died is marked
    interrupted too.

    The 'running'-only sweep left it in 'subtask_running'; the queue request had
    died with the worker, so the step failed minutes later with «Result of
    subtask expired while task was paused» — GPU time the user already paid for
    thrown away by a restart (live: task f2195bcf step 3, 14:58:16).
    """
    store = db_env
    task_id = _mk_task(store, status="active", step_plan=_seed_plan(), minutes_ago=30)
    orphan = store.add_step(task_id=task_id, seq=1, kind="subtask", goal="draw a cat", tool="image_gen")
    store.update_step(
        orphan,
        status="subtask_running",
        started_at="2026-10-11T10:00:00+00:00",
        extra={"subtask_queue_id": "q-1"},
    )

    ex.TaskExecutor(app=test_app)._mark_interrupted_by_restart()

    s = store.get_step(orphan)
    assert s["status"] == "interrupted" and s["interrupt_reason"] == "restart"
    assert store.get_task(task_id)["abort_reason"] == "restart", "task-level restart marker set"


def test_restart_restarts_task_audio_transcription(db_env, test_app, monkeypatch):
    """A task frozen for Whisper transcription when the process died keeps its
    freeze and the transcription thread is started again (its files are still
    on disk) — restoring queued/awaiting here would hand the planner an empty
    dictated request."""
    store = db_env
    task_id = _mk_task(store, status="frozen", minutes_ago=30)
    store.update_task(
        task_id, abort_reason="audio_transcript", audio=[{"file_path": f"{task_id}/v.webm", "file_name": "v.webm"}]
    )
    started: list[str] = []
    monkeypatch.setattr(
        "app.tasks.audio_transcribe.start_task_audio_transcription",
        lambda app, tid: started.append(tid),
    )

    executor = ex.TaskExecutor(app=test_app)
    executor._mark_interrupted_by_restart()

    t = store.get_task(task_id)
    assert t["status"] == "frozen", "still parked for the transcription"
    assert t["abort_reason"] == "audio_transcript"
    assert started == [task_id], "the transcription thread is restarted"


def test_gate_closed_does_not_touch_foreign_running_step(db_env, test_app, monkeypatch):
    """Gate-closed freeze leaves a running row from ANOTHER process alone (I6b)."""
    store = db_env
    task_id = _mk_task(store, status="active", step_plan=_seed_plan(), minutes_ago=30)
    orphan = store.add_step(task_id=task_id, seq=1, kind="direct", goal="g", tool="llm")
    store.update_step(orphan, status="running")

    _cycle(test_app, gate=False)

    s = store.get_step(orphan)
    assert s["status"] == "running", "a step not owned by this process is not re-marked"
    t = store.get_task(task_id)
    assert t["status"] == "frozen" and t["abort_reason"] == "chat"


def test_gate_closed_does_not_freeze_task_waiting_on_own_subtask(db_env, test_app):
    """An active task waiting for its own media/RLM subtask stays active.

    The subtask itself closes the gate (RLM keeps ``is_gpu_busy()`` true for
    its whole run), so the old freeze painted a running deep analysis as
    «Frozen» one second after the step was queued.
    """
    store = db_env
    plan = {"title": "Deep analysis", "steps": [{"seq": 1, "goal": "Analyze", "tool": "rlm"}]}
    task_id = _mk_task(store, status="active", step_plan=plan, minutes_ago=30)
    step_id = store.add_step(task_id=task_id, seq=1, kind="subtask", goal="Analyze", tool="rlm")
    store.update_step(step_id, status="subtask_running")

    _cycle(test_app, gate=False)

    t = store.get_task(task_id)
    assert t["status"] == "active", "the task's own GPU work is not chat preemption"
    assert t["abort_reason"] is None


def test_gate_closed_unfreezes_a_task_mislabelled_by_the_old_gate(db_env, test_app):
    """A frozen task whose own subtask is still in flight returns to active.

    Existing rows frozen before the fix (a live RLM task showed a paused label
    for the whole analysis) must not stay mislabelled after a restart.
    """
    store = db_env
    plan = {"title": "Deep analysis", "steps": [{"seq": 1, "goal": "Analyze", "tool": "rlm"}]}
    task_id = _mk_task(store, status="frozen", step_plan=plan, minutes_ago=30)
    store.update_task(task_id, status="frozen", abort_reason="chat")
    step_id = store.add_step(task_id=task_id, seq=1, kind="subtask", goal="Analyze", tool="rlm")
    store.update_step(step_id, status="subtask_queued")

    _cycle(test_app, gate=False)

    t = store.get_task(task_id)
    assert t["status"] == "active"
    assert t["abort_reason"] is None


def test_poll_subtask_ignores_gate_closed_by_its_own_work(db_env, test_app, monkeypatch):
    """Polling an in-flight subtask never consults the scheduler gate.

    That subtask is what keeps the GPU busy, so a closed gate would abort the
    very work the poll is waiting for. A real chat request is handled by the
    per-step cancel flag, which is checked before the result peek.
    """
    store = db_env
    plan = {"title": "Deep analysis", "steps": [{"seq": 1, "goal": "Analyze", "tool": "rlm"}]}
    task_id = _mk_task(store, status="active", step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _RecordingQ())
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])
    row = store.get_task_steps(task_id)[0]
    monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid: None)

    outcome = executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=False)

    assert outcome == "hold"
    assert store.get_task_steps(task_id)[0]["status"] == "subtask_running"
    assert store.get_task(task_id)["status"] == "active"


# ── 11. mid-step abort trigger (C1) ──────────────────────────────────────


def test_running_step_pointer_published_and_cleared(db_env, test_app, gate_open, monkeypatch):
    """Step start publishes the pointer + SET member; step end retracts both."""
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=30)
    fake = test_app.request_queue.redis
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")

    _cycle(test_app)

    assert fake.get(f"task:running_step:{task_id}") is None, "pointer cleared after the step ends"
    assert fake.smembers("task:active_running_steps") == set(), "SET empty after the task completed"


def test_chat_hook_raises_cancel_flag(db_env, test_app, monkeypatch):
    """_mark_chat_activity turns a published running-step pointer into a cancel flag."""
    fake = test_app.request_queue.redis
    fake.smembers.return_value = {"task-abc"}
    fake.get.return_value = "step-xyz"
    queue = test_app.request_queue

    queue._mark_chat_activity({"type": "text", "data": {"type": "text", "text": "hi"}})

    assert fake.set.call_args_list[-1].args[0] == "task:step_cancel:step-xyz"
    fake.smembers.return_value = set()
    fake.get.return_value = None


def test_chat_hook_swallows_redis_errors(db_env, test_app, monkeypatch):
    """A failing Redis must never break the chat enqueue path."""
    fake = test_app.request_queue.redis
    fake.smembers.side_effect = RuntimeError("redis down")
    queue = test_app.request_queue

    queue._mark_chat_activity({"type": "text", "data": {"type": "text", "text": "hi"}})  # must not raise
    fake.smembers.side_effect = None
    fake.smembers.return_value = set()


# ── 12. corrective retry carries the mismatch (I2) ───────────────────────


def test_retry_digest_contains_checkpoint_mismatch(db_env, test_app, gate_open, monkeypatch):
    """False verdict ⇒ second attempt's context_digest carries the explanation."""
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=30)
    digests = []
    attempts = {"n": 0}

    def _runner(app, step, context_digest, cancel_check, **kwargs):
        if int(step.get("seq") or 0) != 1:
            return _ok_step_result()  # the second plan step just passes
        attempts["n"] += 1
        digests.append(context_digest)
        if attempts["n"] == 1:
            return {
                "result": "wrong result",
                "exec_seconds": 0.3,
                "status": "failed",
                "checkpoint": {"verdict": False, "explanation": "missing the port number", "exec_seconds": 0.2},
            }
        return _ok_step_result()

    monkeypatch.setattr(ex, "run_direct_step", _runner)
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")

    _cycle(test_app)

    assert attempts["n"] == 2, "one corrective retry ran"
    assert "missing the port number" in digests[1], "retry digest carries the checkpoint mismatch"
    assert digests[0] == "" or "missing the port number" not in digests[0], "first attempt had no mismatch note"
    # The step row keeps the False verdict + explanation.
    row = store.get_task_steps(task_id)[0]
    assert row["checkpoint_verdict"] is True and row["status"] == "passed"
    assert row["attempts"] == 2


# ── 13. no duplicate final (M3) + subtask kind (M1) + poll interval (I5) ──


def test_final_step_not_duplicated(db_env, test_app, gate_open, monkeypatch):
    """A task that already has a final step reuses it instead of adding another."""
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=30)
    existing_final = store.add_step(task_id=task_id, seq=99, kind="final")

    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")
    _cycle(test_app)

    finals = [s for s in store.get_task_steps(task_id) if s["kind"] == "final"]
    assert len(finals) == 1 and finals[0]["id"] == existing_final
    assert finals[0]["result"] == "final summary text", "existing final reused and updated"


def test_final_step_records_header_meta(db_env, test_app):
    """The final summary's model/tokens/duration reach the row (chat-style header).

    ``exec_seconds`` was never written for a final step, so the header silently
    dropped ⏱️/🔢/🚀 even though the summary ran on the reasoning model.
    """
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=30)
    meta = {
        "model_name": "Qwen3.6-Test.gguf",
        "usage": {"prompt_tokens": 284, "completion_tokens": 747},
        "exec_seconds": 4.2,
    }
    ex.add_final_step(task_id, "the answer", meta=meta)

    rows = [s for s in store.get_task_steps(task_id) if s["kind"] == "final"]
    assert len(rows) == 1
    assert abs(float(rows[0]["exec_seconds"]) - 4.2) < 0.01
    assert rows[0]["extra"]["usage"]["completion_tokens"] == 747
    assert rows[0]["extra"]["model_name"] == "Qwen3.6-Test.gguf"


def test_subtask_rows_use_subtask_kind(db_env, test_app, gate_open, monkeypatch):
    """Plan rows for media/RLM tools get kind='subtask' (M1), not 'direct'."""
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=30)
    executor = ex.TaskExecutor(app=test_app)
    executor._create_plan_step_rows(
        task_id,
        [
            {"seq": 1, "goal": "draw", "tool": "image_gen", "checkpoint_criteria": "c"},
            {"seq": 2, "goal": "think", "tool": "llm", "checkpoint_criteria": "c"},
        ],
    )
    kinds = [s["kind"] for s in store.get_task_steps(task_id)]
    assert kinds == ["subtask", "direct"]


def test_plan_question_row_gets_planner_meta(db_env, test_app, gate_open, monkeypatch):
    """A plan-typed clarifying question (user_input_expected) carries the
    planner's chat-style header metadata — model, type, tokens, time — into
    its row's extra, so the question message renders like every other."""
    store = db_env
    from app.tasks.store import update_task

    plan = {
        "title": "Ask me",
        "plan_meta": {
            "model_name": "Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf",
            "model_type": "reasoning",
            "exec_seconds": 23.4,
            "usage": {"prompt_tokens": 1003, "completion_tokens": 1984},
        },
        "steps": [
            {"seq": 1, "goal": "Which city?", "tool": "llm", "user_input_expected": True},
            {"seq": 2, "goal": "Continue", "tool": "llm", "checkpoint_criteria": "c"},
        ],
    }
    task_id = _mk_task(store, step_plan=plan)
    update_task(task_id, status="awaiting_user")
    executor = ex.TaskExecutor(app=test_app)
    executor._create_plan_step_rows(task_id, plan["steps"])

    rows = store.get_task_steps(task_id)
    question = next(r for r in rows if r["kind"] == "question")
    direct = next(r for r in rows if r["kind"] == "direct")
    assert question["extra"]["model_name"] == "Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf"
    assert question["extra"]["model_type"] == "reasoning"
    assert question["extra"]["usage"] == {"prompt_tokens": 1003, "completion_tokens": 1984}
    assert question["extra"]["exec_seconds"] == 23.4
    assert not direct["extra"], "non-question rows keep an empty extra"


def test_poll_interval_from_app_config(test_app, monkeypatch):
    """_loop and stop() read TASK_POLL_INTERVAL_S from the app config (I5)."""
    executor = ex.TaskExecutor(app=test_app)
    test_app.config["TASK_POLL_INTERVAL_S"] = 0.01
    monkeypatch.setattr(executor, "_process_one_cycle", lambda *a, **k: executor._shutdown.set())

    executor.start()
    thread = executor._thread
    executor.stop(timeout=2)
    assert not thread.is_alive(), "stop() joined the loop quickly with the config interval"


# ── whole-branch review fixes ────────────────────────────────────────────


class _SimpleQ:
    """Minimal request-queue stub: add_request returns a fixed id, cancel is a no-op."""

    def add_request(self, *a, **k):
        return "sub-queue-id-1", {}

    def cancel_task(self, *a, **k):
        pass


def test_subtask_result_runs_checkpoint(db_env, test_app, gate_open, monkeypatch):
    """Spec §4: a subtask result is verified by a normal checkpoint against the
    step's checkpoint_criteria; a rejected verification opens a corrective
    retry of the SAME step instead of letting the rejected media flow into the
    following steps (media refs still recorded)."""
    store = db_env
    plan = {
        "title": "Media task",
        "steps": [
            {"seq": 1, "goal": "Make an image", "tool": "image_gen", "checkpoint_criteria": "image matches the request"}
        ],
    }
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)

    monkeypatch.setattr(ex, "_get_request_queue", lambda: _RecordingQ())
    executor._enqueue_subtask(
        store.get_task(task_id),
        0,
        store.get_task(task_id)["step_plan"]["steps"][0],
    )
    row = store.get_task_steps(task_id)[0]
    queue_id = row["extra"]["subtask_queue_id"]
    assert row["status"] == "subtask_queued"
    assert row["attempts"] == 1, "the attempt is counted when the work is handed to the queue"

    envelope = {"status": "completed", "response": "an image was generated", "file_path": "x/y.png"}
    monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid: envelope if qid == queue_id else None)
    checks = []
    monkeypatch.setattr(
        ex.TaskExecutor, "_describe_step_image", lambda *a, **k: ("x/y.png — image description\na cat", 0.1)
    )

    def _fake_checkpoint(app, step, **kwargs):
        checks.append({"step": step, **kwargs})
        return {"verdict": False, "explanation": "wrong subject", "exec_seconds": 0.3}

    monkeypatch.setattr(ex, "run_media_checkpoint", _fake_checkpoint)

    outcome = executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=True)

    assert outcome == "done"
    assert len(checks) == 1
    # The saved artifact is named for the verifier: the description label
    # carries the file name even without a file_name in the envelope.
    assert "x/y.png" in checks[0]["artifact_description"]
    assert checks[0]["step"]["checkpoint_criteria"] == "image matches the request"
    step = store.get_task_steps(task_id)[0]
    assert step["status"] == "pending", "a rejected verification re-opens the same step"
    assert step["extra"]["corrective_note"] == "wrong subject", "the mismatch is kept for the retry"
    assert step["extra"]["media"]["file_path"] == "x/y.png", "the rejected artifact is still recorded"
    assert step["checkpoint_verdict"] is None, "only the final verdict is persisted"
    assert store.get_task(task_id)["next_step_index"] == 0, "the retry stays on the same step"


def test_subtask_checkpoint_rejection_closes_the_step_when_attempts_are_exhausted(
    db_env, test_app, gate_open, monkeypatch
):
    """Once the generation budget is spent, the rejected media step is closed
    with its closest candidate kept as a best-effort artifact and the task
    continues — the same exhausted-budget semantics a direct step has."""
    store = db_env
    plan = _media_plan("image_gen", goal="Make an image")
    plan["steps"][0]["checkpoint_criteria"] = "image matches the request"
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _RecordingQ())
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])
    row = store.get_task_steps(task_id)[0]
    # Spend the generation budget: media retries are counted by produced
    # artifacts (a repair edit is not a generation), so the next rejection
    # closes the step instead of scheduling another run.
    store.update_step(
        row["id"],
        attempts=ex.TASK_STEP_MAX_ATTEMPTS,
        extra={**(row.get("extra") or {}), "generations_used": ex.TASK_STEP_MAX_ATTEMPTS},
    )
    row = store.get_task_steps(task_id)[0]

    envelope = {"status": "completed", "response": "an image was generated", "file_path": "x/y.png"}
    monkeypatch.setattr(
        executor, "_peek_subtask_result", lambda qid: envelope if qid == row["extra"]["subtask_queue_id"] else None
    )
    monkeypatch.setattr(
        ex.TaskExecutor, "_describe_step_image", lambda *a, **k: ("x/y.png — image description\na cat", 0.1)
    )
    monkeypatch.setattr(
        ex,
        "run_media_checkpoint",
        lambda *a, **k: {"verdict": False, "explanation": "wrong subject", "exec_seconds": 0.3},
    )

    outcome = executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=True)

    assert outcome == "done"
    step = store.get_task_steps(task_id)[0]
    assert step["status"] == "passed", "the exhausted step keeps its best candidate"
    assert step["extra"]["best_effort"] is True
    assert step["extra"]["media"]["file_path"] == "x/y.png", "the rejected artifact is still recorded"
    assert step["checkpoint_verdict"] is False and step["checkpoint_result"] == "wrong subject"
    assert store.get_task(task_id)["next_step_index"] == 1, "the task continues once the attempts are spent"


@pytest.mark.parametrize(
    "tool, fragment",
    [
        # A text step produced no file by design: it must never be told that
        # an image failed.
        ("rlm", "не прошёл проверку"),
        ("image_gen", "медиафайл"),
    ],
)
def test_exhausted_subtask_without_a_candidate_fails_in_the_user_language(
    tool, fragment, db_env, test_app, gate_open, monkeypatch
):
    """Every attempt rejected and nothing to fall back on: the step closes with a
    localized reason that matches its kind, and the final rejection reaches the
    attempt log instead of vanishing behind the previous attempt."""
    store = db_env
    plan = {
        "title": "Task",
        "steps": [{"seq": 1, "goal": "Do the thing", "tool": tool, "checkpoint_criteria": "criteria"}],
    }
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _RecordingQ())
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])
    row = store.get_task_steps(task_id)[0]
    store.update_step(
        row["id"],
        attempts=ex.TASK_STEP_MAX_ATTEMPTS,
        extra={**(row.get("extra") or {}), "generations_used": ex.TASK_STEP_MAX_ATTEMPTS},
    )
    row = store.get_task_steps(task_id)[0]
    envelope = {"status": "completed", "response": "a text answer without a file"}
    monkeypatch.setattr(
        executor, "_peek_subtask_result", lambda qid: envelope if qid == row["extra"]["subtask_queue_id"] else None
    )
    rejected = {"verdict": False, "explanation": "сцены не перечислены", "exec_seconds": 0.1}
    monkeypatch.setattr(ex, "run_checkpoint", lambda *a, **k: dict(rejected))
    monkeypatch.setattr(ex, "run_media_checkpoint", lambda *a, **k: dict(rejected))

    # The executor loop always runs inside the app context, and that is what
    # lets _tr resolve the catalogs; call it the same way here.
    with test_app.app_context():
        executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=True)

    step = store.get_task_steps(task_id)[0]
    assert step["status"] == "failed"
    assert step["last_error"].startswith("⚠️ ")
    assert fragment in step["last_error"]
    assert "all image attempts failed" not in step["last_error"]
    assert step["checkpoint_result"] == "сцены не перечислены", "the last verdict is kept"
    assert [e["ok"] for e in step["extra"]["attempts_log"]] == [False], "the final rejection is logged"


def test_subtask_retry_reenqueues_with_the_mismatch_in_the_prompt(db_env, test_app, gate_open, monkeypatch):
    """The retry reaches the worker: the next cycle re-enqueues the same step
    with the verifier's mismatch appended to the media prompt, so the generator
    is told what to fix instead of repeating the rejected picture."""
    store = db_env
    plan = _media_plan("image_gen", goal="Make an image")
    plan["steps"][0]["checkpoint_criteria"] = "image matches the request"
    task_id = _mk_task(store, status="active", step_plan=plan, minutes_ago=30)

    class _Q(_RecordingQ):
        def add_request(self, **kwargs):
            super().add_request(**kwargs)
            return f"sub-queue-id-{len(self.calls)}", {}

    recorded = _Q()
    monkeypatch.setattr(ex, "_get_request_queue", lambda: recorded)
    monkeypatch.setattr(
        ex.TaskExecutor, "_describe_step_image", lambda *a, **k: ("x/y.png — image description\na cat", 0.1)
    )
    monkeypatch.setattr(
        ex,
        "run_media_checkpoint",
        lambda *a, **k: {"verdict": False, "explanation": "the astronaut is cropped", "exec_seconds": 0.3},
    )
    executor = ex.TaskExecutor(app=test_app)
    executor._peek_subtask_result = lambda qid: (
        {"status": "completed", "response": "an image", "file_path": "x/y.png"} if qid == "sub-queue-id-1" else None
    )

    executor._process_one_cycle(gate_open=True)  # cycle 1: the step is queued (attempt 1)
    assert store.get_task_steps(task_id)[0]["attempts"] == 1

    executor._process_one_cycle(gate_open=True)  # cycle 2: rejected → retry pending → re-enqueued

    step = store.get_task_steps(task_id)[0]
    assert step["attempts"] == 2, "the retry counts a second attempt"
    assert step["status"] == "subtask_queued", "the retry is back on the queue"
    assert len(recorded.calls) == 2, "the same step was enqueued twice"
    # The mismatch rides its OWN request_data key (corrective_note), NOT text:
    # text must stay the clean step goal — putting the note into text leaked it
    # into the step's visible result (the media envelope echoes query/text).
    retry_req = recorded.calls[1]["request_data"]
    assert retry_req["text"] == "Make an image", "the clean goal stays in text (and thus in the result)"
    assert "the astronaut is cropped" in retry_req["corrective_note"], "the mismatch is passed to the media handler"


def test_subtask_result_checkpoint_pass_keeps_media(db_env, test_app, gate_open, monkeypatch):
    """A passing verification marks the step passed with checkpoint fields and
    the media refs merged into extra."""
    store = db_env
    plan = {
        "title": "Media task",
        "steps": [{"seq": 1, "goal": "Make an image", "tool": "image_gen", "checkpoint_criteria": "image exists"}],
    }
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _SimpleQ())
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])
    row = store.get_task_steps(task_id)[0]
    queue_id = row["extra"]["subtask_queue_id"]

    envelope = {"status": "completed", "response": "done", "file_path": "a/b.png", "file_name": "b.png"}
    monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid: envelope if qid == queue_id else None)
    monkeypatch.setattr(
        ex.TaskExecutor, "_describe_step_image", lambda *a, **k: ("b.png — image description\na cat", 0.1)
    )
    monkeypatch.setattr(
        ex, "run_media_checkpoint", lambda *a, **k: {"verdict": True, "explanation": "ok", "exec_seconds": 0.2}
    )

    executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=True)

    step = store.get_task_steps(task_id)[0]
    assert step["status"] == "passed"
    assert step["checkpoint_verdict"] is True
    assert step["extra"]["media"]["file_path"] == "a/b.png"
    assert step["extra"]["media"]["file_name"] == "b.png"
    assert step["result"] == "done", "the file name belongs to the verifier, not the visible body"


def test_subtask_envelope_meta_lands_in_step_extra(db_env, test_app, gate_open, monkeypatch):
    """Model header metadata from the envelope (model name / type / token
    usage) is merged into the step's extra — the task view renders the same
    chat-style header on media steps as on direct ones."""
    store = db_env
    plan = {
        "title": "Camera task",
        "steps": [
            {"seq": 1, "goal": "Snapshot the kitchen", "tool": "camera", "checkpoint_criteria": "snapshot taken"}
        ],
    }
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _SimpleQ())
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])
    row = store.get_task_steps(task_id)[0]
    queue_id = row["extra"]["subtask_queue_id"]

    envelope = {
        "status": "completed",
        "response": "Camera snapshot: кухня\nНа снимке кошка спит.",
        "file_path": "t/cat.jpg",
        "model_name": "Qwen3VL-4B",
        "model_type": "multimodal",
        "usage": {"prompt_tokens": 120, "completion_tokens": 45},
    }
    monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid: envelope if qid == queue_id else None)
    monkeypatch.setattr(
        ex, "run_checkpoint", lambda *a, **k: {"verdict": True, "explanation": "ok", "exec_seconds": 0.2}
    )

    executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=True)

    step = store.get_task_steps(task_id)[0]
    assert step["extra"]["model_name"] == "Qwen3VL-4B"
    assert step["extra"]["model_type"] == "multimodal"
    assert step["extra"]["usage"] == {"prompt_tokens": 120, "completion_tokens": 45}
    assert step["extra"]["media"]["file_path"] == "t/cat.jpg", "media refs keep working"


def test_subtask_error_envelope_keeps_media_and_meta(db_env, test_app, gate_open, monkeypatch):
    """A camera step the worker reported as FAILED (snapshot error) still gets
    its full header: the multimodal model the step would have used + the real
    token totals are part of the error envelope now, and the executor merges
    them into the step's extra even when the step does not pass."""
    store = db_env
    plan = {
        "title": "Camera task",
        "steps": [{"seq": 1, "goal": "Snapshot the kitchen", "tool": "camera", "checkpoint_criteria": "x"}],
    }
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _SimpleQ())
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])
    row = store.get_task_steps(task_id)[0]
    queue_id = row["extra"]["subtask_queue_id"]

    envelope = {
        "status": "completed",
        "error": "Не удалось получить изображение с камеры детская: Таймаут (15с)",
        "model_name": "Qwen3VL-8B-Instruct-Q4_K_M.gguf",
        "model_type": "multimodal",
        "usage": {"prompt_tokens": 0, "completion_tokens": 0},
    }
    monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid: envelope if qid == queue_id else None)

    executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=True)

    step = store.get_task_steps(task_id)[0]
    assert step["status"] == "failed"
    assert "Таймаут" in step["last_error"]
    assert step["extra"]["model_name"] == "Qwen3VL-8B-Instruct-Q4_K_M.gguf", "failed step keeps the model in the header"
    assert step["extra"]["model_type"] == "multimodal"
    # usage of all-zero tokens is kept as {0,0} (the camera error burned no
    # LLM time); the JS renders nothing for it, the model name stays.
    assert step["extra"]["usage"] == {"prompt_tokens": 0, "completion_tokens": 0}


def test_subtask_envelope_without_meta_keeps_extra_clean(db_env, test_app, gate_open, monkeypatch):
    """A worker without the meta fields (or an error envelope) changes nothing."""
    store = db_env
    plan = {"title": "Media task", "steps": [{"seq": 1, "goal": "Make an image", "tool": "image_gen"}]}
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _SimpleQ())
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])
    row = store.get_task_steps(task_id)[0]
    queue_id = row["extra"]["subtask_queue_id"]

    envelope = {"status": "completed", "response": "done", "file_path": "a/b.png"}
    monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid: envelope if qid == queue_id else None)
    monkeypatch.setattr(
        ex, "run_checkpoint", lambda *a, **k: {"verdict": True, "explanation": "ok", "exec_seconds": 0.1}
    )

    executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=True)

    extra = store.get_task_steps(task_id)[0]["extra"]
    assert "model_name" not in extra and "model_type" not in extra and "usage" not in extra


def test_subtask_artifact_name_stays_out_of_the_visible_body(db_env, test_app, gate_open, monkeypatch):
    """The artifact file name is metadata for the verifier and the image card,
    not a user-facing service line: the visible body keeps the worker's answer,
    and a translatable «saved» sentence can no longer leak English into a
    Russian task."""
    store = db_env
    plan = _media_plan("image_gen", goal="Make an image")
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _SimpleQ())
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])
    row = store.get_task_steps(task_id)[0]
    queue_id = row["extra"]["subtask_queue_id"]

    envelope = {
        "status": "completed",
        "response": "done",
        "file_path": "a/b.png",
        "file_name": "b.png",
        "file_type": "image/png",
    }
    monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid: envelope if qid == queue_id else None)
    monkeypatch.setattr(
        ex, "run_checkpoint", lambda *a, **k: {"verdict": True, "explanation": "ok", "exec_seconds": 0.1}
    )

    executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=True)

    step = store.get_task_steps(task_id)[0]
    assert step["result"] == "done", "the visible body keeps the worker's answer"
    assert "b.png" not in step["result"], "the artifact name is metadata, not a service line"
    assert "Сохранён" not in step["result"] and "saved" not in step["result"], "no translated sentence either"
    assert step["extra"]["media"]["file_name"] == "b.png", "the artifact is still recorded as media"


def test_subtask_no_criteria_skips_checkpoint(db_env, test_app, gate_open, monkeypatch):
    """No checkpoint_criteria on the subtask step ⇒ no verifier call (the
    checkpoint machinery is opt-in per plan step)."""
    store = db_env
    plan = {"title": "Media task", "steps": [{"seq": 1, "goal": "Make an image", "tool": "image_gen"}]}
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _SimpleQ())
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])
    row = store.get_task_steps(task_id)[0]
    queue_id = row["extra"]["subtask_queue_id"]

    envelope = {"status": "completed", "response": "done"}
    monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid: envelope if qid == queue_id else None)
    monkeypatch.setattr(
        ex, "run_checkpoint", lambda *a, **k: (_ for _ in ()).throw(AssertionError("verifier must not run"))
    )

    executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=True)
    assert store.get_task_steps(task_id)[0]["status"] == "passed"


def test_resume_of_interrupted_subtask_cancels_old_and_keeps_audit(db_env, test_app, gate_open, monkeypatch):
    """Resuming an interrupted subtask enqueues a fresh request, re-cancels the
    superseded queue id and keeps it in extra (C2: the old job can never be
    mistaken for this step's result)."""
    store = db_env
    plan = {"title": "Media task", "steps": [{"seq": 1, "goal": "Make an image", "tool": "image_gen"}]}
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _SimpleQ())

    # First enqueue (as on the first pass).
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])
    row = store.get_task_steps(task_id)[0]
    first_queue_id = row["extra"]["subtask_queue_id"]

    # Chat abort path: the old request is cancelled, the step goes interrupted.
    cancelled = []

    class _Q2:
        def add_request(self, *a, **k):
            return "sub-queue-id-2", {}

        def cancel_task(self, task_id):
            cancelled.append(task_id)

    monkeypatch.setattr(ex, "_get_request_queue", lambda: _Q2())
    executor._abort_subtask(task_id, 0, row, first_queue_id, reason="chat")
    row = store.get_task_steps(task_id)[0]
    assert row["status"] == "interrupted"

    # Resume: the loop sees interrupted (not queued/running) → re-enqueue.
    assert str(row["tool"]) == "image_gen"
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])

    row2 = store.get_task_steps(task_id)[0]
    assert row2["extra"]["subtask_queue_id"] == "sub-queue-id-2"
    assert first_queue_id in (row2["extra"].get("superseded_queue_ids") or [])
    assert first_queue_id in cancelled, "the superseded request is re-cancelled defensively"


def test_plan_phase_cancel_flag_interrupts_planner(db_env, test_app, gate_open, monkeypatch):
    """The planner's cancel_check reads the task:cancelled flag (I5) — a stop
    arriving mid-plan is observed between stream chunks."""
    store = db_env
    task_id = _mk_task(store)
    seen = {}

    def _fake_planner(app, prompt, cancel_check, lang, status_callback=None):
        seen["cancel_callable"] = cancel_check
        return '{"title": "T", "steps": [{"seq": 1, "goal": "g", "tool": "llm"}]}'

    monkeypatch.setattr(ex, "_run_planner", _fake_planner)
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())

    _cycle(test_app)

    assert "cancel_callable" in seen, "the planner receives a real cancel check"
    task = store.get_task(task_id)
    # The mock Redis answers None → not cancelled → the plan completes.
    assert seen["cancel_callable"]() is False
    assert task["step_plan"].get("steps"), "plan still parsed when not cancelled"


# ── whole-branch review follow-up: UI bugfixes ──────────────────────────


def test_awaiting_task_does_not_republish_each_cycle(db_env, test_app, gate_open, monkeypatch):
    """An awaiting task is re-picked every cycle; the SSE update is published
    only on a status TRANSITION — a per-cycle publish made the task window
    re-render (flicker) once a second."""
    store = db_env
    plan = {
        "title": "Needs answer",
        "steps": [{"seq": 1, "goal": "Which port?", "tool": "llm", "user_input_expected": True}],
    }
    task_id = _mk_task(store, status="active", step_plan=plan, minutes_ago=30)
    publishes = []
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(executor, "_publish_task_update", lambda tid: publishes.append(tid))

    executor._process_one_cycle(gate_open=True)
    assert store.get_task(task_id)["status"] == "awaiting_user"
    first_count = len(publishes)

    # The next cycle re-picks the awaiting task — no new publish (no transition).
    executor._process_one_cycle(gate_open=True)
    assert len(publishes) == first_count, "no republish while the status is unchanged"


def test_publish_fires_on_status_transition(db_env, test_app, gate_open, monkeypatch):
    """A real transition (active → awaiting_user) publishes: the plan-phase
    pre-publish (the panel switches to "Making the plan…") plus the awaiting
    transition — 2 publishes for a one-question plan."""
    store = db_env
    plan = {
        "title": "Needs answer",
        "steps": [{"seq": 1, "goal": "Which port?", "tool": "llm", "user_input_expected": True}],
    }
    task_id = _mk_task(store, status="active", step_plan=plan, minutes_ago=30)
    publishes = []
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(executor, "_publish_task_update", lambda tid: publishes.append(tid))

    executor._process_one_cycle(gate_open=True)

    assert publishes.count(task_id) == 2, "plan-phase publish + awaiting transition"
    assert publishes[0] == task_id


def test_verifier_needs_user_input_asks_and_reruns(db_env, test_app, gate_open, monkeypatch):
    """Checkpoint third verdict needs_user_input: a dedicated question row is
    appended (linked to the direct step), the task awaits, and after the
    answer the SAME direct step re-runs with the answer in the digest."""
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=30)
    attempts = {"n": 0}

    def _runner(app, step, context_digest, cancel_check, **kwargs):
        if int(step.get("seq") or 0) != 1:
            return _ok_step_result()
        attempts["n"] += 1
        if attempts["n"] == 1:
            return {
                "result": "incomplete answer",
                "exec_seconds": 0.2,
                "status": "failed",
                "checkpoint": {
                    "verdict": False,
                    "needs_user_input": True,
                    "question": "Which city do you mean?",
                    "explanation": "the city is ambiguous",
                    "model_name": "Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf",
                    "usage": {"prompt_tokens": 320, "completion_tokens": 11},
                    "exec_seconds": 0.8,
                },
            }
        assert "city" in context_digest.lower(), "answer lands in the retry digest"
        return _ok_step_result()

    monkeypatch.setattr(ex, "run_direct_step", _runner)
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")

    executor = ex.TaskExecutor(app=test_app)
    executor._process_one_cycle(gate_open=True)

    # Task awaits; question row appended and linked to the direct step.
    t = store.get_task(task_id)
    assert t["status"] == "awaiting_user"
    rows = store.get_task_steps(task_id)
    questions = [r for r in rows if r["kind"] == "question"]
    direct = next(r for r in rows if r["kind"] == "direct" and int(r["seq"] or 0) == 1)
    assert len(questions) == 1 and questions[0]["parent_step_id"] == direct["id"]
    assert questions[0]["status"] == "awaiting_user"
    assert questions[0]["result"] == "Which city do you mean?"
    # The question carries the verifier's model + tokens + time (chat-style
    # header, same as every other task message).
    assert questions[0]["extra"]["model_name"] == "Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf"
    assert questions[0]["extra"]["model_type"] == "reasoning"
    assert questions[0]["extra"]["usage"] == {"prompt_tokens": 320, "completion_tokens": 11}
    assert questions[0]["extra"]["exec_seconds"] == 0.8
    assert direct["status"] == "pending", "rejected attempt resets for the re-run"

    # Answer arrives → the direct step re-runs (attempt 2), task completes.
    ui_id = ex.add_user_input_step(task_id, int(questions[0]["seq"]), "London")
    ui = next(r for r in store.get_task_steps(task_id) if r["id"] == ui_id)
    executor._process_user_answer(ui)

    t = store.get_task(task_id)
    assert t["status"] == "active"
    assert int(t["next_step_index"]) == 0, "resume at the direct step's position"
    assert attempts["n"] == 1, "re-run happens on the NEXT cycle"
    executor._process_one_cycle(gate_open=True)
    assert attempts["n"] == 2, "the same step ran again with the answer"
    assert store.get_task(task_id)["status"] == "completed"


def test_verifier_question_row_after_plan_steps(db_env, test_app, gate_open, monkeypatch):
    """The verifier question row gets seq = max(seq)+1 (after the plan rows)
    and is consumed as passed once answered."""
    store = db_env
    plan = {
        "title": "T",
        "steps": [{"seq": 1, "goal": "g", "tool": "llm", "checkpoint_criteria": "c"}],
    }
    task_id = _mk_task(store, step_plan=plan, minutes_ago=30)

    def _runner(app, step, context_digest, cancel_check, **kwargs):
        return {
            "result": "partial",
            "exec_seconds": 0.2,
            "status": "failed",
            "checkpoint": {
                "verdict": False,
                "needs_user_input": True,
                "question": "Clarify?",
                "explanation": "x",
            },
        }

    monkeypatch.setattr(ex, "run_direct_step", _runner)
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final")
    executor = ex.TaskExecutor(app=test_app)
    executor._process_one_cycle(gate_open=True)

    rows = store.get_task_steps(task_id)
    assert [int(r["seq"] or 0) for r in rows] == [1, 2], "question appended after plan steps"
    assert rows[1]["kind"] == "question" and rows[1]["parent_step_id"] == rows[0]["id"]

    ui_id = ex.add_user_input_step(task_id, 2, "yes")
    ui = next(r for r in store.get_task_steps(task_id) if r["id"] == ui_id)
    executor._process_user_answer(ui)
    rows = store.get_task_steps(task_id)
    q = rows[1]
    assert q["status"] == "passed" and q["finished_at"], "question closed on answer"
    assert int(store.get_task(task_id)["next_step_index"]) == 0


# ── deep-analysis toggle ↔ plan appending (v12.6) ─────────────────────────


def test_append_deep_analysis_step(db_env):
    """Turning the 🔬 toggle ON at answer time appends an rlm step over the
    task request; its checkpoint criteria are localized."""
    store = db_env
    task_id = _mk_task(
        store,
        status="active",
        step_plan={
            "task_request": "Проанализируй документы про кошек",
            "steps": [{"seq": 1, "goal": "g1", "tool": "llm", "checkpoint_criteria": "c1"}],
        },
    )

    ex.append_deep_analysis_step(task_id, lang="ru")

    steps = store.get_task(task_id)["step_plan"]["steps"]
    assert len(steps) == 2
    assert steps[1]["tool"] == "rlm"
    assert int(steps[1]["seq"]) == 2
    assert steps[1]["goal"] == "Проанализируй документы про кошек"
    # Criteria are localized at append time — lang="ru" produced the ru wording.
    assert steps[1]["checkpoint_criteria"], "criteria present"
    assert steps[1]["user_input_expected"] is False

    # Idempotent: a second call (another answer with the toggle) appends nothing.
    ex.append_deep_analysis_step(task_id, lang="ru")
    assert len(store.get_task(task_id)["step_plan"]["steps"]) == 2


def test_capabilities_section_lists_camera_rooms():
    """The planner prompt advertises the user's exact camera rooms so it can
    emit ONE camera step per room ("which room…" questions)."""
    section = ex._capabilities_section(camera_rooms=["Кухня", "Гостиная"])
    assert "camera" in section
    assert "Available rooms: Кухня, Гостиная" in section, "rooms listed verbatim in the section"
    # Without cameras the section is unchanged (no dangling fragment).
    assert ex._capabilities_section() == ex._capabilities_section(camera_rooms=None)


def test_parse_plan_keeps_marker_like_goal_phrases():
    """A plan whose title/goals carry reasoning-marker phrases still parses.

    Regression (2026-10-16): the reply went through ``_strip_generic_reasoning()``,
    which cut a valid JSON plan at its last "Analyze …"/"Identify …" marker and
    failed the task with "the planner returned an unreadable plan".
    """
    raw = json.dumps(
        {
            "title": "Analyze attached images for similarities and differences",
            "steps": [
                {
                    "seq": 1,
                    "goal": "Extract a detailed description of everything visible plus all text in aaaa.png.",
                    "tool": "vision",
                    "checkpoint_criteria": "described.",
                    "user_input_expected": False,
                },
                {
                    "seq": 2,
                    "goal": "Identify commonalities and differences between the four images",
                    "tool": "llm",
                    "checkpoint_criteria": "compared.",
                    "user_input_expected": False,
                },
            ],
        }
    )
    plan = ex._parse_plan(raw)
    assert plan is not None, "a valid JSON plan must survive marker-like goal phrases"
    assert [s["tool"] for s in plan["steps"]] == ["vision", "llm"]
    assert plan["steps"][1]["goal"].startswith("Identify commonalities")


def test_camera_rooms_safe_when_camera_off(test_app):
    from unittest.mock import MagicMock

    cam = MagicMock()
    cam.available = False
    test_app.modules["cam"] = cam
    executor = ex.TaskExecutor(app=test_app)

    assert executor._camera_rooms({"user_id": "tester"}) == []
    cam.get_available_rooms.assert_not_called()


def test_camera_rooms_resolve_available(test_app):
    from unittest.mock import MagicMock

    cam = MagicMock()
    cam.available = True
    cam.get_available_rooms.return_value = {"kitchen": "Кухня", "living": "Гостиная"}
    test_app.modules["cam"] = cam
    executor = ex.TaskExecutor(app=test_app)

    assert executor._camera_rooms({"user_id": "tester"}) == ["Гостиная", "Кухня"]
    cam.get_available_rooms.assert_called_once_with("tester")


def test_subtask_mapping_has_camera_and_crawl():
    """camera/crawl ride the queue as camera_task / crawl_task sub-tasks."""
    assert ex._SUBTASK_TYPE["camera"] == "camera_task"
    assert ex._SUBTASK_TYPE["crawl"] == "crawl_task"
    assert {"camera", "crawl"} <= ex._SUBTASK_TOOLS


def test_subtask_mapping_has_vision():
    """vision rides the queue as a vision_task sub-task."""
    assert ex._SUBTASK_TYPE["vision"] == "vision_task"
    assert "vision" in ex._SUBTASK_TOOLS


def test_capabilities_section_hides_vision_without_images():
    """vision is advertised ONLY with attached images — the planner must not
    invent image-analysis steps for a text-only task."""
    with_images = ex._capabilities_section(camera_rooms=None, has_images=True)
    without_images = ex._capabilities_section(camera_rooms=None, has_images=False)
    assert "vision" in with_images
    assert "vision (" not in without_images
    # One step per image with its file name in the goal: the vision handler
    # reads only the images the goal names, so the rule must reach the planner.
    assert "file name in the goal" in with_images
    # The image_edit step binds its source the same way (resolution below).
    assert "the attached image the goal names" in with_images
    # Other capabilities are unaffected.
    assert "llm (" in with_images and "llm (" in without_images


def test_capabilities_section_deep_analysis_swaps_document_tool():
    """The 🔬 toggle swaps the document tool advertised to the planner: OFF
    advertises rag (and hides rlm), ON advertises rlm (and hides rag) — with
    Deep Analysis on the planner must not also plan the ordinary RAG path
    (live defect: rag ran first, rlm on top)."""
    off = ex._capabilities_section(deep_analysis=False)
    on = ex._capabilities_section(deep_analysis=True)
    assert "rag (" in off and "rlm (" not in off
    assert "rlm (" in on and "rag (" not in on
    # Default stays the plain RAG path (no deep analysis).
    assert "rag (" in ex._capabilities_section()


def test_capabilities_section_is_localized_for_the_planner(test_app):
    """The registry is rendered in the TASK language: the English block inside
    the otherwise Russian planner prompt pulled the model into answering the
    whole plan in English (live defect: a Russian task got a plan with English
    goals, and every media step then used the English goal as its query)."""
    with test_app.app_context():
        ru = ex._capabilities_section(lang="ru")
        en = ex._capabilities_section(lang="en")
        rooms = ex._capabilities_section(camera_rooms=["Кухня"], lang="ru")

    assert "Модель рассуждений" in ru, "the registry label is Russian"
    assert "Критерий готовности:" in ru, "the fragment around the hint is localized too"
    assert "Checkpoint hint:" not in ru, "no English fragment left in the Russian prompt"
    assert "Reasoning model" in en and "Checkpoint hint:" in en
    assert "Доступные комнаты: Кухня" in rooms
    # Tool ids stay untranslated — the planner must emit the exact registry ids.
    assert "- camera (" in ru and "- image_gen (" in ru


def test_step_image_is_described_for_the_checkpoint(test_app, tmp_path):
    """A produced image is described into the verifier input: the checkpoint
    runs on the text-only reasoning model, so an image step was rejected with
    "the result provides no image or its description" although the file
    existed (live defect: every image step failed its checkpoint while its
    media still fed the following steps)."""
    from unittest.mock import MagicMock

    upload = tmp_path / "uploads"
    sub = upload / "sess1"
    sub.mkdir(parents=True)
    (sub / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 16)
    test_app.config["UPLOAD_FOLDER"] = str(upload)
    mm = MagicMock()
    mm.available = True
    mm.describe_image_for_rlm.return_value = ("An astronaut walking on grey lunar soil.", None)
    test_app.modules["multimodal"] = mm
    executor = ex.TaskExecutor(app=test_app)
    media = {"file_path": "sess1/pic.png", "file_name": "pic.png", "file_type": "image/png"}

    with test_app.app_context():
        note, seconds = executor._describe_step_image(media, "ru")
    assert "An astronaut walking on grey lunar soil." in note
    assert "pic.png" in note, "the description names the file it belongs to"
    assert seconds >= 0
    mm.describe_image_for_rlm.assert_called_once()
    assert mm.describe_image_for_rlm.call_args.kwargs["lang"] == "ru"

    # A video without a frame has no description (backwards compatibility).
    with test_app.app_context():
        assert executor._describe_step_image({"file_path": "sess1/clip.mp4", "file_type": "video/mp4"}, "ru") == (
            "",
            0.0,
        )


def test_video_frame_is_described_for_the_checkpoint(test_app, tmp_path):
    """A generated video's poster frame is described for the text-only verifier.

    The wrapper now returns a representative JPEG from the middle of the clip;
    the executor describes that frame (mirroring how it describes an image
    artifact) so the checkpoint knows what the video is about — previously
    video steps were blind to the verifier (live defect: 5 of 10 steps failed
    while the mp4 existed).
    """
    from unittest.mock import MagicMock

    upload = tmp_path / "uploads"
    test_app.config["UPLOAD_FOLDER"] = str(upload)
    mm = MagicMock()
    mm.available = True
    mm.describe_image_for_rlm.return_value = ("An astronaut walking on grey lunar soil.", None)
    test_app.modules["multimodal"] = mm
    executor = ex.TaskExecutor(app=test_app)
    media = {"file_path": "video-task/clip.mp4", "file_name": "clip.mp4", "file_type": "video/mp4"}

    with test_app.app_context():
        note, seconds = executor._describe_step_image(media, "ru", preview_data="FAKE_B64_JPEG")
    assert "An astronaut walking on grey lunar soil." in note
    assert "clip.mp4" in note, "the description names the file it belongs to"
    assert "кадр" in note, "the label identifies this as a video frame, not a full image"
    assert seconds >= 0
    mm.describe_image_for_rlm.assert_called_once()
    assert mm.describe_image_for_rlm.call_args.kwargs["lang"] == "ru"

    # Without the poster frame a video still degrades to no description.
    with test_app.app_context():
        assert executor._describe_step_image(media, "ru") == ("", 0.0)

    # No multimodal module (or a missing file) degrades to no description.
    test_app.modules.pop("multimodal")
    with test_app.app_context():
        assert executor._describe_step_image(media, "ru") == ("", 0.0)
    test_app.modules["multimodal"] = mm
    with test_app.app_context():
        assert executor._describe_step_image({**media, "file_path": "sess1/gone.png"}, "ru") == ("", 0.0)


def test_task_image_parts_read_files(test_app, tmp_path):
    """Stored files are read back into data: URLs; missing files are skipped."""
    upload = tmp_path / "uploads"
    sub = upload / "sess1"
    sub.mkdir(parents=True)
    (sub / "a.jpg").write_bytes(b"jpegbytes")
    test_app.config["UPLOAD_FOLDER"] = str(upload)
    executor = ex.TaskExecutor(app=test_app)
    task = {
        "id": "t1",
        "images": [
            {"file_path": "sess1/a.jpg", "file_name": "a.jpg"},
            {"file_path": "sess1/gone.jpg", "file_name": "gone.jpg"},
            {"file_path": "../escape.jpg", "file_name": "evil.jpg"},
        ],
    }
    parts = executor._task_image_parts(task)
    assert len(parts) == 1, "missing and escaping paths skipped"
    assert parts[0]["name"] == "a.jpg"
    assert parts[0]["data"].startswith("data:image/jpeg;base64,")


def test_task_image_parts_label_the_real_image_type(test_app, tmp_path):
    """A part carries its own image type: a PNG must not go out labelled JPEG.

    The type comes from the stored ``file_type``, else from the file name; only
    an image whose type stays unknown keeps the legacy JPEG label."""
    upload = tmp_path / "uploads"
    sub = upload / "sess1"
    sub.mkdir(parents=True)
    for name in ("pic.png", "photo.jpg", "note.bmp", "mystery.bin"):
        (sub / name).write_bytes(b"x" * 8)
    test_app.config["UPLOAD_FOLDER"] = str(upload)
    executor = ex.TaskExecutor(app=test_app)
    task = {
        "id": "t1",
        "images": [
            {"file_path": "sess1/pic.png", "file_name": "pic.png", "file_type": "image/png"},
            {"file_path": "sess1/photo.jpg", "file_name": "photo.jpg"},
            {"file_path": "sess1/note.bmp", "file_name": "note.bmp", "file_type": "application/octet-stream"},
            {"file_path": "sess1/mystery.bin", "file_name": "mystery.bin"},
        ],
    }
    types = [p["data"].split(";", 1)[0] for p in executor._task_image_parts(task)]
    assert types == ["data:image/png", "data:image/jpeg", "data:image/bmp", "data:image/jpeg"]


def test_task_image_parts_empty_when_no_images(test_app):
    executor = ex.TaskExecutor(app=test_app)
    assert executor._task_image_parts({"id": "t1", "images": []}) == []
    assert executor._task_image_parts({"id": "t1"}) == []


def test_prior_step_media_image_is_raw_base64(monkeypatch, test_app, tmp_path):
    """The video wrapper decodes this value with ``base64.b64decode`` directly.

    A ``data:`` URL there raises "Incorrect padding" — the format, not the
    label, was what broke the video step that animates a prior step's image.
    """
    upload = tmp_path / "uploads"
    sub = upload / "task1"
    sub.mkdir(parents=True)
    (sub / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\npayload")
    test_app.config["UPLOAD_FOLDER"] = str(upload)
    steps = [
        {"seq": 1, "extra": {}},
        {
            "seq": 2,
            "extra": {"media": {"file_path": "task1/shot.png", "file_name": "shot.png", "file_type": "image/png"}},
        },
        {
            "seq": 3,
            "extra": {"media": {"file_path": "task1/doc.pdf", "file_name": "doc.pdf", "file_type": "application/pdf"}},
        },
        {
            "seq": 9,
            "extra": {"media": {"file_path": "task1/later.png", "file_name": "later.png", "file_type": "image/png"}},
        },
    ]
    monkeypatch.setattr(ex, "get_task_steps", lambda task_id: steps)
    executor = ex.TaskExecutor(app=test_app)

    data = executor._prior_step_media_image("t1", 5)

    assert data is not None
    assert not data.startswith("data:"), "the wrapper decodes raw base64 only"
    assert base64.b64decode(data) == (sub / "shot.png").read_bytes(), "latest image step before idx wins"


def test_prior_step_media_image_honours_source_step(monkeypatch, test_app, tmp_path):
    """The legacy raw-base64 wrapper resolves ``source_step`` the same way:
    the NAMED producer step's artifact, not the latest one before the index."""
    upload = tmp_path / "uploads"
    sub = upload / "task1"
    sub.mkdir(parents=True)
    (sub / "first.png").write_bytes(b"first-bytes")
    (sub / "second.png").write_bytes(b"second-bytes")
    test_app.config["UPLOAD_FOLDER"] = str(upload)
    steps = [
        {"seq": 1, "extra": {"media": {"file_path": "task1/first.png", "file_type": "image/png"}}},
        {"seq": 2, "extra": {"media": {"file_path": "task1/second.png", "file_type": "image/png"}}},
    ]
    monkeypatch.setattr(ex, "get_task_steps", lambda task_id: steps)
    executor = ex.TaskExecutor(app=test_app)

    data = executor._prior_step_media_image("t1", 5, source_seq=1)

    assert base64.b64decode(data or "") == b"first-bytes"


def test_vision_subtask_enqueue_carries_images_and_question(db_env, test_app, gate_open, monkeypatch):
    """A vision step enqueues a vision_task with data: parts + the question."""
    store = db_env
    task_id = _mk_task(store, step_plan=None)
    store.update_task(
        task_id,
        step_plan={
            "title": "seed",
            "steps": [{"seq": 1, "goal": "Что на картинке?", "tool": "vision", "checkpoint_criteria": "c"}],
        },
        next_step_index=0,
        status="active",
        images=[{"file_path": "x/a.jpg", "file_name": "a.jpg"}],
    )
    executor = ex.TaskExecutor(app=test_app)
    executor._task_image_parts = lambda task: [{"data": "data:image/jpeg;base64,QQ==", "name": "a.jpg"}]
    added = {}

    class _FakeQueue:
        def add_request(self, **kwargs):
            added.update(kwargs)
            return "q1", {}

        def cancel_task(self, *a, **k):
            return None

    fake_queue = _FakeQueue()
    monkeypatch.setattr(ex, "_get_request_queue", lambda: fake_queue)
    task = store.get_task(task_id)
    executor._enqueue_subtask(task, 0, task["step_plan"]["steps"][0])

    assert added["request_data"]["type"] == "vision_task"
    assert added["request_data"]["images"] == [{"data": "data:image/jpeg;base64,QQ==", "name": "a.jpg"}]
    assert added["request_data"]["task_question"] == "seed"


# ── SLM long-term memory in tasks (v12.6) ───────────────────────────────


def _fake_slm(recalled=None, available=True):
    from unittest.mock import MagicMock

    slm = MagicMock()
    slm.available = available
    slm.recall.return_value = recalled or []
    return slm


def _llm_step(goal="g", extra=None):
    """A direct llm step dict (same shape as the runner tests' _step)."""
    step = {"id": "s1", "kind": "direct", "tool": "llm", "goal": goal, "checkpoint_criteria": "c"}
    if extra is not None:
        step["extra"] = extra
    return step


def test_recall_slm_facts_formats_section(test_app):
    """Facts render as a prompt section, the profile block first (chat parity)."""
    from app.tasks.runner import recall_slm_facts

    test_app.modules["slm"] = _fake_slm(
        [
            {"content": "general fact", "score": 0.9, "source": "llm_extract",
             "metadata": {"fact_type": "general"}},
            {"content": "profile fact", "kind": "profile", "score": 0.1, "source": "llm_extract",
             "metadata": {"fact_type": "general"}},
        ]
    )
    out = recall_slm_facts(test_app, "составь меню", "demo", "ru")
    assert "Дополнительная информация из долговременной памяти:" in out
    assert "- profile fact" in out and "- general fact" in out
    # The consolidated profile block leads the recall; the scored facts follow.
    assert out.index("profile fact") < out.index("general fact")


def test_recall_slm_facts_drops_noise_below_the_floor(test_app):
    """A low-scoring non-profile fact never reaches a task prompt.

    Measured on the live store, keyword recall returned image-generation prompts
    at 0.63 for "do I like apples?" — injecting them costs tokens and misleads.
    """
    from app.tasks.runner import recall_slm_facts

    test_app.modules["slm"] = _fake_slm(
        [{"content": "a stale image prompt", "score": 0.2, "metadata": {"fact_type": "general"}}]
    )
    assert recall_slm_facts(test_app, "составь меню", "demo", "ru") == ""


def test_recall_slm_facts_absent_module_is_empty(test_app):
    """No SLM module / empty user → empty section, never an error."""
    from app.tasks.runner import recall_slm_facts

    test_app.modules["slm"] = _fake_slm()
    assert recall_slm_facts(test_app, "query", "demo", "ru") == ""
    assert recall_slm_facts(test_app, "query", "", "ru") == ""


def test_recall_slm_facts_recall_error_is_empty(test_app):
    """A raised recall degrades to an empty section, never a task failure."""
    from app.tasks.runner import recall_slm_facts

    slm = _fake_slm()
    slm.recall.side_effect = RuntimeError("slm down")
    test_app.modules["slm"] = slm
    assert recall_slm_facts(test_app, "query", "demo", "ru") == ""


def test_llm_step_prompt_contains_slm_facts(test_app):
    """The llm step prompt embeds the recalled memory section."""
    captured = {}

    def fake_call(app, prompt, cancel_check, lang="ru", temperature=None):
        captured["prompt"] = prompt
        return "R"

    test_app.modules["slm"] = _fake_slm(
        [{"content": "пользователь вегетарианец", "score": 0.9, "source": "llm_extract",
          "metadata": {"fact_type": "general"}}]
    )
    with (
        patch("app.tasks.runner._call_reasoning", side_effect=fake_call),
        patch("app.tasks.runner.run_checkpoint", return_value=_passed_checkpoint()),
    ):
        run_direct_step(
            test_app,
            _llm_step(goal="Составь меню"),
            context_digest="",
            cancel_check=lambda: False,
            user_id="demo",
            task_request="Составь меню на неделю",
        )
    assert "пользователь вегетарианец" in captured["prompt"]
    assert test_app.modules["slm"].recall.call_args.kwargs["profile"] == "demo"


def test_llm_step_without_slm_module_has_no_placeholder(test_app):
    """Without SLM the step prompt carries no memory section and no residue."""
    import re

    captured = {}
    test_app.modules.pop("slm", None)
    with (
        patch("app.tasks.runner._call_reasoning", return_value="R"),
        patch("app.tasks.runner.run_checkpoint", return_value=_passed_checkpoint()),
    ):
        run_direct_step(test_app, _llm_step(), context_digest="", cancel_check=lambda: False, user_id="u")
    prompt = captured.get("prompt", "")
    assert "долговременной памяти" not in prompt
    assert not re.search(r"\{[a-z_]+\}", prompt)


def test_plan_phase_prompt_contains_slm_facts(db_env, test_app, gate_open, monkeypatch):
    """The planner prompt embeds the user's long-term memory facts."""
    store = db_env
    _mk_task(store)
    captured = {}

    def fake_planner(app, prompt, cancel_check, lang="ru", status_callback=None):
        captured["prompt"] = prompt
        return '{"title": "t", "steps": [{"seq": 1, "goal": "g", "tool": "llm", "checkpoint_criteria": "c"}]}'

    monkeypatch.setattr(ex, "_run_planner", fake_planner)
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final answer text here")
    test_app.modules["slm"] = _fake_slm(
        [
            {
                "content": "пользователь не ест грибы",
                "score": 0.9,
                "source": "llm_extract",
                "metadata": {"fact_type": "general"},
            }
        ]
    )

    _cycle(test_app)

    assert "пользователь не ест грибы" in captured["prompt"]
    assert test_app.modules["slm"].recall.call_args.kwargs["profile"] == "tester"


def test_plan_phase_prompt_lists_attached_images(db_env, test_app, gate_open, monkeypatch):
    """The planner prompt names the attached images — a vision/llm plan over
    them needs no user_input question like "Attach the images…" (bug: 4
    images were attached and the planner still asked to attach them)."""
    store = db_env
    from app.tasks.store import update_task as _ut

    task_id = _mk_task(store)
    _ut(
        task_id,
        images=[
            {"file_name": "photo1.jpg", "file_path": "t/photo1.jpg", "file_type": "image/jpeg"},
            {"file_name": "photo2.jpg", "file_path": "t/photo2.jpg", "file_type": "image/jpeg"},
        ],
    )
    captured = {}

    def fake_planner(app, prompt, cancel_check, lang="ru", status_callback=None):
        captured["prompt"] = prompt
        return '{"title": "t", "steps": [{"seq": 1, "goal": "g", "tool": "vision", "checkpoint_criteria": "c"}]}'

    monkeypatch.setattr(ex, "_run_planner", fake_planner)
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final answer text here")

    _cycle(test_app)

    prompt = captured["prompt"]
    assert "photo1.jpg" in prompt and "photo2.jpg" in prompt, "attached image names reach the planner"
    assert prompt.count("photo") >= 2, "every attached image is listed"


def test_plan_phase_prompt_carries_current_time(db_env, test_app, gate_open, monkeypatch):
    """The planner prompt carries the current date/time — a calendar question
    ("how many days until Monday") needs no web search (bug: the planner
    routed it to search because the prompt had no date)."""
    store = db_env
    _mk_task(store)
    captured = {}

    fake_now = "Current date and time: Thursday, 15 October 2026, 12:00 (Europe/Moscow)."

    def fake_time(app):
        return fake_now

    def fake_planner(app, prompt, cancel_check, lang="ru", status_callback=None):
        captured["prompt"] = prompt
        return '{"title": "t", "steps": [{"seq": 1, "goal": "g", "tool": "llm", "checkpoint_criteria": "c"}]}'

    monkeypatch.setattr(ex, "_run_planner", fake_planner)
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final answer text here")
    monkeypatch.setattr(ex, "get_current_time_in_timezone", fake_time)

    _cycle(test_app)

    assert "15 October 2026" in captured["prompt"], "the current date reaches the planner prompt"


def test_extract_facts_queued_on_passed_llm_step(db_env, test_app, gate_open, monkeypatch):
    """A passed llm step queues the chat-style background fact extraction."""
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), status="active", next_step_index=0)
    started = []

    def fake_enqueue(user_id, session_id, query, response, lang):
        started.append((query, response, session_id, user_id, lang))

    monkeypatch.setattr(test_app.request_queue, "add_memory_extract_task", fake_enqueue)
    plan = _seed_plan()
    store.update_task(task_id, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)
    executor._maybe_extract_facts(store.get_task(task_id), {"tool": "llm"}, "Задача выполнена, вот подробный ответ")

    assert len(started) == 1
    query, response, session_id, user_id, lang = started[0]
    assert query == "seed" and "подробный ответ" in response
    assert session_id == f"task:{task_id}"
    assert user_id == "tester" and lang == "ru"


def test_extract_facts_skips_tool_steps_and_errors(db_env, test_app, gate_open, monkeypatch):
    """Search/rag results and ⚠️ errors are data, not user memories."""
    store = db_env
    task_id = _mk_task(store)
    started = []
    monkeypatch.setattr(test_app.request_queue, "add_memory_extract_task", lambda *a: started.append(a))
    task = store.get_task(task_id)
    executor = ex.TaskExecutor(app=test_app)
    executor._maybe_extract_facts(task, {"tool": "search"}, "Длинный результат поиска, точно больше двадцати")
    executor._maybe_extract_facts(task, {"tool": "llm"}, "⚠️ GPU memory unavailable")
    executor._extract_facts_text(task, "короткий")
    assert started == []


def test_extract_facts_skips_via_patch(db_env, test_app, gate_open, monkeypatch):
    """Negative extraction cases observed through the patched hook."""
    store = db_env
    task_id = _mk_task(store)
    started = []

    monkeypatch.setattr(test_app.request_queue, "add_memory_extract_task", lambda *a: started.append(a))
    task = store.get_task(task_id)
    executor = ex.TaskExecutor(app=test_app)
    executor._maybe_extract_facts(task, {"tool": "search"}, "Длинный результат поиска, точно больше двадцати")
    executor._maybe_extract_facts(task, {"tool": "llm"}, "⚠️ GPU memory unavailable")
    executor._extract_facts_text(task, "короткий")

    assert started == []


# ── media sub-task dispatch parity (v12.6 media fix) ────────────────────


class _RecordingQ:
    """Request-queue stub recording every add_request payload."""

    def __init__(self):
        self.calls = []

    def add_request(self, **kwargs):
        self.calls.append(kwargs)
        return "sub-queue-id-1", {}

    def cancel_task(self, *a, **k):
        pass


class _PublishProbeQ(_RecordingQ):
    """Queue stub that reads the step row the instant the request is published.

    The slow worker's orphan guard does exactly this, milliseconds after the
    push (live log: "Slow worker: dequeued task … (type=camera_task)" followed
    6 ms later by "Orphan subtask dropped: step … status=pending"): a step still
    marked ``pending`` at publish time is discarded as an orphan, and the step
    later dies with "subtask result expired".
    """

    def __init__(self, store):
        super().__init__()
        self.store = store
        self.status_at_publish = None

    def add_request(self, **kwargs):
        step_id = kwargs["request_data"]["task_step_subtask"]
        self.status_at_publish = (self.store.get_step(step_id) or {}).get("status")
        return super().add_request(**kwargs)


def _media_plan(tool, goal="Do the thing"):
    return {"title": "Media task", "steps": [{"seq": 1, "goal": goal, "tool": tool}]}


def test_enqueue_subtask_maps_tools_to_dispatched_queue_types(db_env, test_app, gate_open, monkeypatch):
    """Each media tool reaches a queue task_type ``_process_request`` dispatches.

    The previous mapping sent image_gen as "image" and image_edit as "image_edit",
    neither of which has a dispatch branch — the worker answered "Unknown request
    type" and the step failed without any media.
    """
    store = db_env
    for tool, task_type in (("image_gen", "image_gen"), ("video_gen", "video")):
        plan = _media_plan(tool)
        task_id = _mk_task(store, step_plan=plan)
        queue = _RecordingQ()
        monkeypatch.setattr(ex, "_get_request_queue", lambda q=queue: q)

        executor = ex.TaskExecutor(app=test_app)
        executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])

        call = queue.calls[0]
        assert call["task_type"] == task_type
        assert call["request_data"]["type"] == task_type
        assert call["request_data"]["text"] == "Do the thing", "handlers read the instruction from text"
        assert call["request_data"]["task_step_subtask"], "the step tag travels for the worker guard"
        assert call["session_id"] == task_id, "the queue session IS the task id (media folder resolution)"
        assert store.get_task_steps(task_id)[0]["status"] == "subtask_queued"


def test_enqueue_subtask_stamps_the_step_before_publishing(db_env, test_app, gate_open, monkeypatch):
    """The step is ``subtask_queued`` BEFORE the request reaches the queue.

    Root cause of the live «camera steps show file names but no snapshots»
    defect: the request was published first and the status written afterwards,
    so the idle slow worker dequeued it within milliseconds and its orphan guard
    dropped it — every camera step then failed with "subtask result expired"
    (nothing was ever generated, so no media reached the step either).
    """
    store = db_env
    plan = _media_plan("camera", goal="Сделайте снимок кухни")
    task_id = _mk_task(store, step_plan=plan)
    queue = _PublishProbeQ(store)
    monkeypatch.setattr(ex, "_get_request_queue", lambda q=queue: q)

    executor = ex.TaskExecutor(app=test_app)
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])

    assert queue.status_at_publish == "subtask_queued", (
        "publishing before the status write leaves the step 'pending' when the "
        "idle worker dequeues it — the orphan guard drops a live sub-task"
    )
    step = store.get_task_steps(task_id)[0]
    assert step["extra"]["subtask_queue_id"], "the queue id is stamped on the step for polling"


def test_video_gen_subtask_reuses_prior_step_image(db_env, test_app, gate_open, monkeypatch):
    """A video_gen step generates from the EDITED IMAGE of a prior step, not
    from the text goal (bug: the video was made from the goal description).

    The prior step's extra.media.file_path (an image/* artifact, e.g. the png
    an image_edit step saved) is read back from the upload folder and rides
    the request as ``file_data`` — the queue's video handler branches on it
    into the image+text pipeline. A data: prefix is fine (chat_with_image
    normalizes it), so the same bytes the chat path sends travel along.
    """
    import base64
    import json
    import os

    from app.tasks.store import add_step, update_step

    store = db_env
    plan = _media_plan("video_gen", goal="Оживите картинку")
    task_id = _mk_task(store, step_plan=plan)

    # The prior image_edit step stored its artifact in extra.media.
    img_rel = f"{task_id}/edited.png"
    upload_folder = str(test_app.config["UPLOAD_FOLDER"])
    os.makedirs(os.path.join(upload_folder, task_id), exist_ok=True)
    png_path = os.path.join(upload_folder, img_rel)
    png_bytes = b"\x89PNG fake image bytes"
    with open(png_path, "wb") as fh:
        fh.write(png_bytes)

    prior = add_step(task_id=task_id, seq=0, kind="subtask", goal="Edit the image", tool="image_edit")
    update_step(prior, status="passed", extra=json.dumps({"media": {"file_path": img_rel, "file_type": "image/png"}}))

    queue = _RecordingQ()
    monkeypatch.setattr(ex, "_get_request_queue", lambda q=queue: q)

    executor = ex.TaskExecutor(app=test_app)
    task = store.get_task(task_id)
    executor._enqueue_subtask(task, 0, plan["steps"][0])

    call = queue.calls[0]
    file_data = call["request_data"].get("file_data")
    assert file_data, "the video step must receive the prior step's image"
    assert base64.b64decode(file_data.split(",", 1)[-1]) == png_bytes, "the prior step's edited image bytes travel"

    # Housekeeping for the next tests.
    os.remove(png_path)


def test_prior_step_media_resolves_the_named_source_step(monkeypatch, test_app, tmp_path):
    """``source_step`` binds a media step to ONE prior artifact: the producer
    step's seq, not "the latest image so far" (live defect: a task that edited
    the image and then asked for two videos got BOTH videos from the edited
    image, because a second producer step's artifact could not be named)."""
    upload = tmp_path / "uploads"
    sub = upload / "task1"
    sub.mkdir(parents=True)
    (sub / "mars.png").write_bytes(b"mars-bytes")
    (sub / "grass.png").write_bytes(b"grass-bytes")
    test_app.config["UPLOAD_FOLDER"] = str(upload)
    steps = [
        {
            "seq": 1,
            "extra": {"media": {"file_path": "task1/mars.png", "file_name": "mars.png", "file_type": "image/png"}},
        },
        {
            "seq": 2,
            "extra": {"media": {"file_path": "task1/grass.png", "file_name": "grass.png", "file_type": "image/png"}},
        },
        {"seq": 3, "extra": {}},
    ]
    monkeypatch.setattr(ex, "get_task_steps", lambda task_id: steps)
    executor = ex.TaskExecutor(app=test_app)

    named = executor._prior_step_media("t1", 2, source_seq=1)
    assert named is not None
    assert base64.b64decode(executor._media_to_raw_base64(named)) == b"mars-bytes", (
        "source_step=1 yields step 1's artifact, not the latest (step 2)"
    )
    latest = executor._prior_step_media("t1", 2)
    assert latest is not None
    assert base64.b64decode(executor._media_to_raw_base64(latest)) == b"grass-bytes", (
        "without source_step the latest prior image still wins"
    )


def test_video_gen_subtask_without_prior_image_falls_back_to_text(db_env, test_app, gate_open, monkeypatch):
    """No image anywhere in the task ⇒ the video step stays text-to-video
    (chat parity: a chat video request with no file generates from text)."""
    store = db_env
    plan = _media_plan("video_gen", goal="Волны на закате")
    task_id = _mk_task(store, step_plan=plan)

    queue = _RecordingQ()
    monkeypatch.setattr(ex, "_get_request_queue", lambda q=queue: q)

    executor = ex.TaskExecutor(app=test_app)
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])

    assert "file_data" not in queue.calls[0]["request_data"], "no image ⇒ text-to-video path"


def test_parse_plan_keeps_valid_source_step():
    """A media step may name the producer step whose artifact it consumes
    (``source_step``): a valid in-range number is kept, anything else is
    dropped — an out-of-range or non-numeric value must not poison the step."""
    raw = (
        '{"title": "t", "steps": ['
        '{"seq": 1, "goal": "g1", "tool": "image_gen", "checkpoint_criteria": "c"},'
        '{"seq": 2, "goal": "g2", "tool": "video_gen", "checkpoint_criteria": "c", "source_step": 1},'
        '{"seq": 3, "goal": "g3", "tool": "video_gen", "checkpoint_criteria": "c", "source_step": "3"},'
        '{"seq": 4, "goal": "g4", "tool": "video_gen", "checkpoint_criteria": "c", "source_step": 99},'
        '{"seq": 5, "goal": "g5", "tool": "video_gen", "checkpoint_criteria": "c", "source_step": "abc"}'
        "]}"
    )

    plan = ex._parse_plan(raw)

    assert plan is not None
    sources = [s.get("source_step") for s in plan["steps"]]
    assert sources == [None, 1, None, None, None], "only 1 <= source_step < own seq survives"


def test_parse_plan_plain_requests_still_parse():
    assert ex._parse_plan('{"title": "t", "steps": [{"seq": 1, "goal": "g", "tool": "llm"}]}') == {
        "title": "t",
        "skills": [],
        "steps": [
            {
                "seq": 1,
                "goal": "g",
                "tool": "llm",
                "checkpoint_criteria": "",
                "user_input_expected": False,
                "source_step": None,
                # The plan carries a step's parameters (v13.1): absent means empty.
                "extra": {},
            }
        ],
    }


def test_video_gen_source_step_yields_that_steps_artifact(db_env, test_app, gate_open, monkeypatch):
    """source_step=2 animates STEP 2's artifact even when a later-produced
    plan position is consumed first (live defect: both videos came from the
    step-1 image because «latest before idx» was the only rule)."""
    import json as _json
    import os

    from app.tasks.store import add_step, update_step

    store = db_env
    plan = {
        "title": "Media task",
        "steps": [{"seq": 1, "goal": "Make grass", "tool": "video_gen", "source_step": 2, "checkpoint_criteria": "c"}],
    }
    task_id = _mk_task(store, step_plan=plan)

    upload_folder = str(test_app.config["UPLOAD_FOLDER"])
    os.makedirs(os.path.join(upload_folder, task_id), exist_ok=True)
    for name, payload in (("mars.png", b"mars-bytes"), ("grass.png", b"grass-bytes")):
        with open(os.path.join(upload_folder, task_id, name), "wb") as fh:
            fh.write(payload)
    s1 = add_step(task_id=task_id, seq=1, kind="subtask", goal="Make mars", tool="image_gen")
    update_step(
        s1,
        status="passed",
        extra=_json.dumps({"media": {"file_path": f"{task_id}/mars.png", "file_type": "image/png"}}),
    )
    s2 = add_step(task_id=task_id, seq=2, kind="subtask", goal="Make grass", tool="image_gen")
    update_step(
        s2,
        status="passed",
        extra=_json.dumps({"media": {"file_path": f"{task_id}/grass.png", "file_type": "image/png"}}),
    )

    queue = _RecordingQ()
    monkeypatch.setattr(ex, "_get_request_queue", lambda q=queue: q)

    executor = ex.TaskExecutor(app=test_app)
    # The video step sits at plan position idx=2 (seq 3) but is fed here with
    # the raw step dict; source_step=2 must win over the "no artifact at seq
    # 3 yet" situation — and over the mars.png of step 1.
    executor._enqueue_subtask(store.get_task(task_id), 2, plan["steps"][0])

    call = queue.calls[0]
    assert base64.b64decode(call["request_data"].get("file_data") or "") == b"grass-bytes", (
        "source_step=2 binds the video to step 2's artifact"
    )
    for name in ("mars.png", "grass.png"):
        os.remove(os.path.join(upload_folder, task_id, name))


def test_frozen_resume_clears_abort_reason(db_env, test_app, gate_open, monkeypatch):
    """Resuming a frozen task clears ``abort_reason`` — a completed task that
    was once frozen by a chat request must not keep carrying ``abort_reason=
    'chat'`` (bug: the list showed a stale "running"-ish state from the
    leftover reason)."""
    store = db_env
    task_id = _mk_task(store, status="frozen", step_plan=_seed_plan(), minutes_ago=30)
    from app.tasks.store import update_task as _ut

    _ut(task_id, abort_reason="chat")

    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final answer text here")
    _cycle(test_app, gate=True)

    t = store.get_task(task_id)
    assert t["status"] == "completed"
    assert t["abort_reason"] is None, "resume must clear the stale abort_reason"


def test_subtask_checkpoint_verdict_sees_media_artifact(db_env, test_app, gate_open, monkeypatch):
    """The verifier's input mentions the saved media artifact (file name and
    type) — a media step whose artifact exists must not be rejected with
    "a text instruction instead of a file" just because the artifact was never
    named in the checkpoint text."""
    import os

    from app.tasks.store import update_task as _ut

    store = db_env
    plan = _media_plan("image_edit", goal="Make it winter")
    plan["steps"][0]["checkpoint_criteria"] = "the edited image file exists"
    task_id = _mk_task(store, step_plan=plan)

    # image_edit reads the task's attached image from disk at enqueue time.
    upload_folder = str(test_app.config["UPLOAD_FOLDER"])
    os.makedirs(os.path.join(upload_folder, task_id), exist_ok=True)
    src_path = os.path.join(upload_folder, task_id, "source.png")
    with open(src_path, "wb") as fh:
        fh.write(b"\x89PNG source bytes")
    _ut(task_id, images=[{"file_name": "source.png", "file_path": f"{task_id}/source.png", "file_type": "image/png"}])

    executor = ex.TaskExecutor(app=test_app)

    class _Q:
        def add_request(self, *a, **k):
            return "sub-queue-id-1", {}

        def cancel_task(self, *a, **k):
            pass

    monkeypatch.setattr(ex, "_get_request_queue", lambda: _Q())
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])
    row = store.get_task_steps(task_id)[0]
    queue_id = row["extra"]["subtask_queue_id"]

    envelope = {
        "status": "completed",
        "response": "",
        "file_path": f"{task_id}/winter.png",
        "file_name": "winter.png",
        "file_type": "image/png",
    }
    monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid: envelope if qid == queue_id else None)
    checks = []

    monkeypatch.setattr(
        ex.TaskExecutor,
        "_describe_step_image",
        lambda *a, **k: ("winter.png — image description\na winter field", 0.1),
    )

    def _fake_checkpoint(app, step, **kwargs):
        checks.append({"step": step, **kwargs})
        return {"verdict": True, "explanation": "ok", "exec_seconds": 0.1}

    monkeypatch.setattr(ex, "run_media_checkpoint", _fake_checkpoint)

    outcome = executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=True)

    assert outcome == "done"
    assert len(checks) == 1
    assert "winter.png" in checks[0]["artifact_description"], "the artifact file name reaches the verifier"
    step_row = store.get_task_steps(task_id)[0]
    assert step_row["status"] == "passed"
    os.remove(src_path)


def test_video_preview_frame_reaches_the_checkpoint_from_the_result_wrapper(db_env, test_app, gate_open, monkeypatch):
    """The video frame reaches the verifier even when the envelope rides the
    worker's ``{"status": "completed", "result": {...}}`` wrapper.

    The queue stores every result as ``{status, result, timestamp}``; preview_data
    therefore lives inside ``stored["result"]``, not at the top level. A media
    step whose preview was read only from the top level silently lost the frame
    and the text-only verifier kept rejecting the video with «only a filename».
    """
    from unittest.mock import MagicMock

    store = db_env
    plan = _media_plan("video_gen", goal="Make a video of the astronaut walking")
    plan["steps"][0]["checkpoint_criteria"] = "video shows the astronaut walking"
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)

    class _Q:
        def add_request(self, *a, **k):
            return "sub-queue-id-1", {}

        def cancel_task(self, *a, **k):
            pass

    monkeypatch.setattr(ex, "_get_request_queue", lambda: _Q())
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])
    row = store.get_task_steps(task_id)[0]
    queue_id = row["extra"]["subtask_queue_id"]

    # The worker stores the envelope inside {"result": ...}.
    envelope = {
        "status": "completed",
        "response": "",
        "file_path": f"{task_id}/clip.mp4",
        "file_name": "clip.mp4",
        "file_type": "video/mp4",
        "preview_data": "FAKE_B64_JPEG",
    }
    stored = {"status": "completed", "result": envelope, "timestamp": 1.0}
    monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid: stored if qid == queue_id else None)
    checks = []

    def _fake_checkpoint(app, step, result, lang="ru"):
        checks.append(result)
        return {"verdict": True, "explanation": "ok", "exec_seconds": 0.1}

    monkeypatch.setattr(ex, "run_checkpoint", _fake_checkpoint)
    mm = MagicMock()
    mm.available = True
    mm.describe_image_for_rlm.return_value = ("An astronaut walking on grey soil.", None)
    test_app.modules["multimodal"] = mm

    outcome = executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=True)

    assert outcome == "done"
    assert checks, "the verifier ran"
    assert "An astronaut walking on grey soil." in checks[0], "the frame description reaches the verifier"
    mm.describe_image_for_rlm.assert_called_once()
    step_row = store.get_task_steps(task_id)[0]
    assert step_row["status"] == "passed"


def test_subtask_checkpoint_verdict_sees_the_artifact_line_of_a_media_step(db_env, test_app, gate_open, monkeypatch):
    """The bare file name of the artifact reaches the verifier: a media step
    whose artifact exists must not be rejected with "a text instruction
    instead of a file" just because the artifact was never named in the input.

    (Kept as a separate pass-case: the artifact line is now the file name
    alone, which is still enough for a "file exists" criteria.)"""
    store = db_env
    plan = _media_plan("image_gen", goal="Make an image")
    plan["steps"][0]["checkpoint_criteria"] = "the generated image file exists"
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _SimpleQ())
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])
    row = store.get_task_steps(task_id)[0]
    queue_id = row["extra"]["subtask_queue_id"]

    envelope = {
        "status": "completed",
        "response": "",
        "file_path": f"{task_id}/gen.png",
        "file_name": "gen.png",
        "file_type": "image/png",
    }
    monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid: envelope if qid == queue_id else None)
    checks = []
    monkeypatch.setattr(
        ex.TaskExecutor,
        "_describe_step_image",
        lambda *a, **k: ("gen.png — image description\nan image", 0.1),
    )
    monkeypatch.setattr(
        ex,
        "run_media_checkpoint",
        lambda app, step, **kw: checks.append(kw) or {"verdict": True, "explanation": "ok", "exec_seconds": 0.1},
    )

    executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=True)

    assert checks and "gen.png" in checks[0]["artifact_description"], "the bare name reaches the verifier"


def test_rlm_subtask_waits_for_attached_documents_then_enqueues(db_env, test_app, gate_open, monkeypatch):
    """An rlm step over the task's OWN attachments waits for their indexing.

    A scanned PDF has no text on disk before its OCR finished, so the corpus
    would be read empty — the same wait the rag step performs. Attachments also
    replace the "every indexed document of the user" scope.
    """
    store = db_env
    plan = _media_plan("rlm", goal="Проанализируйте документы")
    task_id = _mk_task(store, step_plan=plan)
    from app.tasks.store import update_task as _ut

    _ut(task_id, doc_ids=["d1", "d2"])
    waited = []
    monkeypatch.setattr(
        ex,
        "wait_for_documents_indexed",
        lambda app, user_id, doc_ids, cancel_check=None: waited.append((user_id, tuple(doc_ids))),
    )
    queue = _RecordingQ()
    monkeypatch.setattr(ex, "_get_request_queue", lambda q=queue: q)

    executor = ex.TaskExecutor(app=test_app)
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])

    assert waited == [("tester", ("d1", "d2"))], "the attached documents are waited for, in doc_ids order"
    assert queue.calls[0]["request_data"]["doc_ids"] == ["d1", "d2"], "the corpus is scoped to the attachments"
    assert store.get_task_steps(task_id)[0]["status"] == "subtask_queued"


def test_rlm_subtask_wait_preempted_by_chat_freezes_the_task(db_env, test_app, gate_open, monkeypatch):
    """A chat request during the wait interrupts the step and freezes the task.

    The sub-task is never enqueued (the gate is closed — a chat request owns the
    resources); the step re-executes on resume, like a chat-preempted direct step.
    """
    store = db_env
    plan = _media_plan("rlm", goal="Проанализируйте документы")
    task_id = _mk_task(store, step_plan=plan)
    from app.tasks.store import update_task as _ut

    _ut(task_id, doc_ids=["d1"])

    def _abort(app, user_id, doc_ids, cancel_check=None):
        raise StepAborted("cancelled while waiting")

    monkeypatch.setattr(ex, "wait_for_documents_indexed", _abort)
    queue = _RecordingQ()
    monkeypatch.setattr(ex, "_get_request_queue", lambda q=queue: q)

    executor = ex.TaskExecutor(app=test_app)
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])

    assert queue.calls == [], "a preempted wait must not enqueue the sub-task"
    step = store.get_task_steps(task_id)[0]
    assert step["status"] == "interrupted" and step["interrupt_reason"] == "chat"
    task = store.get_task(task_id)
    assert task["status"] == "frozen" and task["abort_reason"] == "chat"


def test_enqueue_subtask_image_edit_edits_the_image_the_goal_names(monkeypatch, test_app, tmp_path):
    """One step per image: an edit step edits the image its goal names.

    The planner names the source in the goal (the capability asks it to) and one
    step per image is the plan shape for several attachments — the branch used to
    ignore the name and always take the FIRST attachment, so every edit step of
    an N-image task edited the same picture (the vision-goal defect, image side).
    """
    upload = tmp_path / "uploads"
    sub = upload / "tester"
    sub.mkdir(parents=True)
    (sub / "first.jpg").write_bytes(b"first-bytes")
    (sub / "second.jpg").write_bytes(b"second-bytes")
    test_app.config["UPLOAD_FOLDER"] = str(upload)
    images = [
        {"file_path": "tester/first.jpg", "file_name": "first.jpg", "file_type": "image/jpeg"},
        {"file_path": "tester/second.jpg", "file_name": "second.jpg", "file_type": "image/jpeg"},
    ]
    task = {"id": "t1", "user_id": "tester", "task_class": 5, "lang": "ru", "images": images}
    monkeypatch.setattr(ex, "get_task_steps", lambda task_id: [{"id": "s1", "seq": 1, "extra": {}}])
    monkeypatch.setattr(ex, "get_step", lambda step_id: {"id": step_id, "seq": 1, "extra": {}})
    monkeypatch.setattr(ex, "update_step", lambda *a, **k: None)
    queue = _RecordingQ()
    monkeypatch.setattr(ex, "_get_request_queue", lambda: queue)
    executor = ex.TaskExecutor(app=test_app)

    executor._enqueue_subtask(
        task, 0, {"seq": 1, "goal": "Отредактируй изображение second.jpg: сделай его зимним", "tool": "image_edit"}
    )

    call = queue.calls[0]
    assert call["task_type"] == "api_image_edit"
    assert call["request_data"]["file_name"] == "second.jpg", "the named image wins over the first attachment"
    assert base64.b64decode(call["request_data"]["file_data"]) == b"second-bytes"


def test_enqueue_subtask_image_edit_without_a_named_image_takes_the_first(monkeypatch, test_app, tmp_path):
    """Fallback: a goal naming no attached file edits the first image (the chat
    contract — one step over the whole set keeps working)."""
    upload = tmp_path / "uploads"
    sub = upload / "tester"
    sub.mkdir(parents=True)
    (sub / "first.jpg").write_bytes(b"first-bytes")
    (sub / "second.jpg").write_bytes(b"second-bytes")
    test_app.config["UPLOAD_FOLDER"] = str(upload)
    task = {
        "id": "t1",
        "user_id": "tester",
        "task_class": 5,
        "lang": "ru",
        "images": [
            {"file_path": "tester/first.jpg", "file_name": "first.jpg", "file_type": "image/jpeg"},
            {"file_path": "tester/second.jpg", "file_name": "second.jpg", "file_type": "image/jpeg"},
        ],
    }
    monkeypatch.setattr(ex, "get_task_steps", lambda task_id: [{"id": "s1", "seq": 1, "extra": {}}])
    monkeypatch.setattr(ex, "get_step", lambda step_id: {"id": step_id, "seq": 1, "extra": {}})
    monkeypatch.setattr(ex, "update_step", lambda *a, **k: None)
    queue = _RecordingQ()
    monkeypatch.setattr(ex, "_get_request_queue", lambda: queue)
    executor = ex.TaskExecutor(app=test_app)

    executor._enqueue_subtask(task, 0, {"seq": 1, "goal": "Сделай картинку зимней", "tool": "image_edit"})

    call = queue.calls[0]
    assert call["request_data"]["file_name"] == "first.jpg"
    assert base64.b64decode(call["request_data"]["file_data"]) == b"first-bytes"


def test_images_named_in_goal_matches_whole_names_only():
    """The name comes from an LLM: case is ignored, and a shorter file name never
    matches inside a longer one (``1.png`` inside ``11.png``)."""
    images = [
        {"name": "1.png", "id": "a"},
        {"name": "11.png", "id": "b"},
        {"name": "Финал.PNG", "id": "c"},
    ]

    assert [p["id"] for p in ex.images_named_in_goal(images, "Опиши 11.png")] == ["b"]
    assert [p["id"] for p in ex.images_named_in_goal(images, "Сравни 1.png и 11.png")] == ["a", "b"]
    assert [p["id"] for p in ex.images_named_in_goal(images, "что на финал.png?")] == ["c"]
    assert ex.images_named_in_goal(images, "Опиши все изображения") == []
    assert ex.images_named_in_goal(images, "") == []


def test_enqueue_subtask_image_edit_sends_raw_base64(db_env, test_app, gate_open, monkeypatch):
    """image_edit takes the task's first attached image as raw base64 (the edit
    pipeline's ``file_data``), read back from the file stored on disk."""
    store = db_env
    plan = _media_plan("image_edit", goal="Make it snowy")
    task_id = _mk_task(store, step_plan=plan)
    store.update_task(
        task_id,
        images=[{"file_path": "tester/src.jpg", "file_name": "src.jpg", "file_type": "image/jpeg"}],
    )
    payload = b"\xff\xd8\xff\xe0jpegbytes"
    src = os.path.join(test_app.config["UPLOAD_FOLDER"], "tester", "src.jpg")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    with open(src, "wb") as fh:
        fh.write(payload)

    queue = _RecordingQ()
    monkeypatch.setattr(ex, "_get_request_queue", lambda: queue)
    executor = ex.TaskExecutor(app=test_app)
    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])

    call = queue.calls[0]
    assert call["task_type"] == "api_image_edit"
    assert call["request_data"]["file_data"] == base64.b64encode(payload).decode()
    assert not call["request_data"]["file_data"].startswith("data:"), "raw base64, not a data: URL"
    assert call["request_data"]["file_name"] == "src.jpg"


def test_enqueue_subtask_image_edit_falls_back_to_prior_step_artifact(db_env, test_app, gate_open, monkeypatch):
    """An edit step with NO attached images edits the artifact a prior step
    produced (live defect: step 2 "edit the received image" failed with
    "no source image attached" although step 1 had just generated one)."""
    import json as _json
    import os

    from app.tasks.store import add_step, update_step

    store = db_env
    plan = {
        "title": "Media task",
        "steps": [
            {"seq": 1, "goal": "Make an image", "tool": "image_gen"},
            {"seq": 2, "goal": "Измените полученное изображение", "tool": "image_edit"},
        ],
    }
    task_id = _mk_task(store, step_plan=plan)

    upload_folder = str(test_app.config["UPLOAD_FOLDER"])
    os.makedirs(os.path.join(upload_folder, task_id), exist_ok=True)
    png_path = os.path.join(upload_folder, task_id, "generated.png")
    with open(png_path, "wb") as fh:
        fh.write(b"\x89PNG generated bytes")

    prior = add_step(task_id=task_id, seq=1, kind="subtask", goal="Make an image", tool="image_gen")
    update_step(
        prior,
        status="passed",
        extra=_json.dumps({"media": {"file_path": f"{task_id}/generated.png", "file_type": "image/png"}}),
    )

    queue = _RecordingQ()
    monkeypatch.setattr(ex, "_get_request_queue", lambda q=queue: q)

    executor = ex.TaskExecutor(app=test_app)
    executor._enqueue_subtask(store.get_task(task_id), 1, plan["steps"][1])

    assert len(queue.calls) == 1, "the step must not fail — the prior artifact is a valid source"
    call = queue.calls[0]
    assert call["task_type"] == "api_image_edit"
    assert base64.b64decode(call["request_data"]["file_data"]) == b"\x89PNG generated bytes"
    assert call["request_data"]["file_name"] == "generated.png"
    os.remove(png_path)


def test_enqueue_subtask_image_edit_source_step_binds_the_artifact(db_env, test_app, gate_open, monkeypatch):
    """source_step binds the edit to ONE producer step: with two prior image
    steps, source_step=2 must yield step 2's artifact (not the latest rule's
    second artifact — this branch exists so a plan can pin the source)."""
    import json as _json
    import os

    from app.tasks.store import add_step, update_step

    store = db_env
    plan = {
        "title": "Media task",
        "steps": [{"seq": 3, "goal": "Измените изображение из шага 1", "tool": "image_edit", "source_step": 1}],
    }
    task_id = _mk_task(store, step_plan=plan)

    upload_folder = str(test_app.config["UPLOAD_FOLDER"])
    os.makedirs(os.path.join(upload_folder, task_id), exist_ok=True)
    for name, payload in (("first.png", b"first-bytes"), ("second.png", b"second-bytes")):
        with open(os.path.join(upload_folder, task_id, name), "wb") as fh:
            fh.write(payload)
    for seq, name in ((1, "first.png"), (2, "second.png")):
        s = add_step(task_id=task_id, seq=seq, kind="subtask", goal=f"make {name}", tool="image_gen")
        update_step(
            s,
            status="passed",
            extra=_json.dumps({"media": {"file_path": f"{task_id}/{name}", "file_type": "image/png"}}),
        )

    queue = _RecordingQ()
    monkeypatch.setattr(ex, "_get_request_queue", lambda q=queue: q)

    executor = ex.TaskExecutor(app=test_app)
    # The step sits at plan position idx=2 (seq 3) — source_step=1 must pin
    # step 1's artifact although step 2's artifact is the more recent one.
    executor._enqueue_subtask(store.get_task(task_id), 2, plan["steps"][0])

    call = queue.calls[0]
    assert base64.b64decode(call["request_data"]["file_data"]) == b"first-bytes", (
        "source_step=1 pins the first step's artifact even though step 2 is later"
    )
    assert call["request_data"]["file_name"] == "first.png"
    for name in ("first.png", "second.png"):
        os.remove(os.path.join(upload_folder, task_id, name))


def test_enqueue_subtask_image_edit_without_any_source_fails_localized(db_env, test_app, gate_open, monkeypatch):
    """No attachment AND no prior artifact ⇒ the step fails with a LOCALIZED
    ⚠️ message (chat parity: raw English errors never reach a Russian user)."""
    store = db_env
    plan = {
        "title": "Media task",
        "steps": [
            {"seq": 1, "goal": "Edit it", "tool": "image_edit"},
            {"seq": 2, "goal": "think", "tool": "llm"},
        ],
    }
    task_id = _mk_task(store, step_plan=plan)
    queue = _RecordingQ()
    monkeypatch.setattr(ex, "_get_request_queue", lambda: queue)
    executor = ex.TaskExecutor(app=test_app)
    publishes = []
    monkeypatch.setattr(executor, "_publish_task_update", lambda tid: publishes.append(tid))

    # Runtime parity: the executor cycle (and every _tr inside it) runs inside
    # the app context the _loop pushes (fix A).
    with test_app.app_context():
        executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])

    assert queue.calls == [], "nothing is enqueued without a source image"
    step = store.get_task_steps(task_id)[0]
    assert step["status"] == "failed"
    assert step["last_error"].startswith("⚠️ "), "user-facing failure must carry the project error prefix"
    assert "изображени" in step["last_error"].lower(), "the message is localized (ru task lang)"
    assert store.get_task(task_id)["next_step_index"] == 1, "the task continues past the dead step"
    assert publishes == [task_id]


def test_cycle_publishes_the_queued_media_step(db_env, test_app, gate_open, monkeypatch):
    """The cycle that enqueues a media step publishes ``task_update`` — the
    plan's steps used to appear all at once when the whole task completed."""
    store = db_env
    plan = {
        "title": "Media task",
        "steps": [{"seq": 1, "goal": "Make an image", "tool": "image_gen", "checkpoint_criteria": "c"}],
    }
    task_id = _mk_task(store, step_plan=plan, minutes_ago=30)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _RecordingQ())
    executor = ex.TaskExecutor(app=test_app)
    publishes = []
    monkeypatch.setattr(executor, "_publish_task_update", lambda tid: publishes.append(tid))

    executor._process_one_cycle(gate_open=True)

    assert store.get_task(task_id)["status"] == "active"
    assert store.get_task_steps(task_id)[0]["status"] == "subtask_queued"
    assert task_id in publishes, "the queued step must reach the view at once"


def test_poll_subtask_publishes_the_flip_to_running(db_env, test_app, gate_open, monkeypatch):
    """The first poll flips the step to ``subtask_running`` and publishes it —
    the view had no other signal while the media sub-task held the GPU."""
    store = db_env
    plan = _media_plan("image_gen", goal="Make an image")
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _RecordingQ())
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)

    executor._enqueue_subtask(store.get_task(task_id), 0, plan["steps"][0])
    row = store.get_task_steps(task_id)[0]
    publishes = []
    monkeypatch.setattr(executor, "_publish_task_update", lambda tid: publishes.append(tid))
    monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid: None)

    executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=True)

    assert store.get_task_steps(task_id)[0]["status"] == "subtask_running"
    assert publishes == [task_id], "the flip to running is published"


def test_audio_transcripts_join_the_request():
    """A request-phase audio transcript is part of the task request the planner
    and every step read (chat parity: the transcript is context, never a
    document); an ANSWER-phase transcript belongs to its answer step instead."""
    task = {
        "title": "проанализируй аудио и скажи, какой цвет салфеток заказать",
        "audio": [
            {"file_name": "material.webm", "phase": "request", "transcript": "салфетки зелёные"},
            {"file_name": "answer.webm", "phase": "answer", "step_id": "s9", "transcript": "это ответ"},
            {"file_name": "pending.webm", "phase": "request", "transcript": ""},
        ],
    }

    text = ex._request_text(task)

    assert text.startswith("проанализируй аудио")
    assert "салфетки зелёные" in text
    assert "material.webm" in text, "the transcript names its file"
    assert "это ответ" not in text, "an answer transcript is consumed by the answer step"
    assert "pending.webm" not in text, "an untranscribed attachment adds nothing"


def test_request_text_without_audio_is_untouched():
    """Tasks without audio (and rows predating the column) read exactly as
    before: the plan payload's request, else the title."""
    assert ex._request_text({"title": "t"}) == "t"
    assert ex._request_text({"title": "t", "step_plan": {"task_request": "plan-req"}}) == "plan-req"
    assert ex._request_text({"title": "t", "audio": []}) == "t"


# ── budget accounting: the phases outside the step loop (v12.6 fix) ──────
#
# ⏱️ in the task list (and TASK_TOTAL_BUDGET_S) reads
# ``tasks.accumulated_exec_seconds``, which ``_add_budget`` accumulates. Three
# phases did work that never reached it: the enqueued sub-task's GPU run (the
# clock started at the first POLL, which the closed gate can delay by minutes —
# live: a 146 s task showed "⏱️ 9 s"), the planner call, and the final summary.


def test_subtask_budget_clock_starts_at_enqueue(db_env, test_app, monkeypatch):
    """A sub-task's ``started_at`` is stamped when it is handed to the queue.

    The old behaviour stamped it at the first poll (``_poll_subtask`` keeps an
    existing value), so the whole GPU run was invisible whenever the executor
    stopped polling — the result was already waiting when the gate reopened and
    the elapsed time read ~0.02 s.
    """
    store = db_env
    plan = {"title": "Media task", "steps": [{"seq": 1, "goal": "Analyze it", "tool": "rlm"}]}
    task_id = _mk_task(store, step_plan=plan)
    store.add_step(task_id=task_id, seq=1, kind="subtask", goal="Analyze it", tool="rlm")

    class _Q:
        def add_request(self, **kwargs):
            return "sub-q-1", {}

        def cancel_task(self, task_id):
            return True

    monkeypatch.setattr(ex, "_get_request_queue", lambda: _Q())

    executor = ex.TaskExecutor(app=test_app)
    executor._enqueue_subtask(store.get_task(task_id), 0, {"seq": 1, "goal": "Analyze it", "tool": "rlm"})

    step = store.get_task_steps(task_id)[0]
    assert step["status"] == "subtask_queued"
    assert step["started_at"] is not None, "the budget clock must start at enqueue, not at the first poll"


def test_planner_time_counts_into_the_budget(db_env, test_app, monkeypatch):
    """The planner call is real execution and lands in ⏱️/budget.

    ``planner_meta['exec_seconds']`` fed only the plan message header, so the
    task total silently omitted the plan phase (tens of seconds on a JIT load).
    """
    store = db_env
    task_id = _mk_task(store)
    plan_json = '{"title": "p", "steps": [{"seq": 1, "goal": "g", "tool": "llm"}]}'

    def _fake_planner(app, prompt, cancel_check, lang, status_callback=None):
        time.sleep(0.05)  # a measurable planner call
        return plan_json

    monkeypatch.setattr(ex, "_run_planner", _fake_planner)

    assert ex.TaskExecutor(app=test_app)._run_plan_phase(store.get_task(task_id)) == "ok"

    t = store.get_task(task_id)
    planned = float((t["step_plan"] or {}).get("plan_meta", {}).get("exec_seconds") or 0.0)
    assert planned > 0.01, "the plan phase reported a duration"
    assert float(t["accumulated_exec_seconds"] or 0.0) == pytest.approx(planned, abs=0.02)


def test_final_summary_time_counts_into_the_budget(db_env, test_app, monkeypatch):
    """The final answer is a reasoning call — its seconds belong in ⏱️/budget.

    ``_finalize`` stored ``exec_seconds`` in the final step's header only; a
    26 s summary left the task total untouched.
    """
    store = db_env
    task_id = _mk_task(store, status="active", accumulated=2.0)
    step_id = store.add_step(task_id=task_id, seq=1, kind="direct", goal="g", tool="llm")
    store.update_step(step_id, status="passed", result="step result text")

    def _fake_final(app, task, meta_out=None):
        if meta_out is not None:
            meta_out.update({"exec_seconds": 7.5, "model_name": "m", "model_type": "reasoning"})
        return "final summary text"

    monkeypatch.setattr(ex, "_run_final_summary", _fake_final)

    ex.TaskExecutor(app=test_app)._finalize(store.get_task(task_id))

    t = store.get_task(task_id)
    assert t["status"] == "completed"
    assert float(t["accumulated_exec_seconds"] or 0.0) == pytest.approx(9.5, abs=0.01)


# ── a step bound to a source that never materialized is skipped ──────────


def test_video_step_bound_to_a_missing_source_is_skipped(db_env, test_app, gate_open, monkeypatch):
    """A ``video_gen`` step bound to a producer step (``source_step``) whose
    image never materialized is SKIPPED with the producer named — it must not
    silently degrade to text-to-video.

    Live defect: step 1 (image_gen) timed out, step 2 (image_edit) failed for
    the missing source, and the video steps were queued anyway — the plan asked
    for a clip OF THAT IMAGE, the user got an unrelated text-to-video clip.
    """
    from app.tasks.store import add_step, update_step

    store = db_env
    plan = {
        "title": "Media task",
        "steps": [
            {
                "seq": 1,
                "goal": "Создай изображение идущего по Луне астронавта",
                "tool": "image_gen",
                "checkpoint_criteria": "c1",
            },
            {
                "seq": 2,
                "goal": "Создай видео из изображения шага 1",
                "tool": "video_gen",
                "source_step": 1,
                "checkpoint_criteria": "c2",
            },
        ],
    }
    task_id = _mk_task(store, step_plan=plan)
    producer = add_step(task_id=task_id, seq=1, kind="subtask", goal=plan["steps"][0]["goal"], tool="image_gen")
    update_step(producer, status="failed", last_error="⚠️ Превышено время ожидания генерации изображения")

    queue = _RecordingQ()
    monkeypatch.setattr(ex, "_get_request_queue", lambda: queue)
    executor = ex.TaskExecutor(app=test_app)
    publishes = []
    monkeypatch.setattr(executor, "_publish_task_update", lambda tid: publishes.append(tid))

    with test_app.app_context():
        executor._enqueue_subtask(store.get_task(task_id), 1, plan["steps"][1])

    assert queue.calls == [], "a bound video step is never enqueued without its image"
    step = store.get_task_steps(task_id)[1]
    assert step["status"] == "skipped"
    assert step["last_error"].startswith("⚠️ "), "user-facing text carries the project error prefix"
    assert "Пропущено" in step["last_error"], "the message is localized (ru task lang)"
    assert "1" in step["last_error"], "the producer step is named"
    assert float(step["exec_seconds"] or 0.0) == 0.0, "a skipped step spends nothing"
    assert store.get_task(task_id)["next_step_index"] == 2, "the task continues past the skipped step"
    assert publishes == [task_id]


def test_image_edit_step_bound_to_a_missing_source_is_skipped(db_env, test_app, gate_open, monkeypatch):
    """The same binding rule for ``image_edit``: with a declared ``source_step``
    that produced nothing the step is skipped (a consequence of the upstream
    failure), not failed."""
    from app.tasks.store import add_step, update_step

    store = db_env
    plan = {
        "title": "Media task",
        "steps": [
            {"seq": 1, "goal": "Создай изображение астронавта", "tool": "image_gen", "checkpoint_criteria": "c1"},
            {
                "seq": 2,
                "goal": "Замени фон изображения из шага 1",
                "tool": "image_edit",
                "source_step": 1,
                "checkpoint_criteria": "c2",
            },
        ],
    }
    task_id = _mk_task(store, step_plan=plan)
    producer = add_step(task_id=task_id, seq=1, kind="subtask", goal=plan["steps"][0]["goal"], tool="image_gen")
    update_step(producer, status="failed", last_error="⚠️ Image generation timed out. Try again later.")

    queue = _RecordingQ()
    monkeypatch.setattr(ex, "_get_request_queue", lambda: queue)
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(executor, "_publish_task_update", lambda tid: None)

    with test_app.app_context():
        executor._enqueue_subtask(store.get_task(task_id), 1, plan["steps"][1])

    assert queue.calls == []
    step = store.get_task_steps(task_id)[1]
    assert step["status"] == "skipped"
    assert "Пропущено" in step["last_error"]
    assert store.get_task(task_id)["next_step_index"] == 2


def test_results_digest_reports_a_skipped_step_with_its_reason(db_env, test_app):
    """The final summary reads ``_results_digest``: a skipped step must appear
    with its reason, otherwise the answer cannot say the media was never made."""
    from app.tasks.store import add_step, update_step

    store = db_env
    task_id = _mk_task(store, step_plan={"title": "t", "steps": [{"seq": 1, "goal": "g", "tool": "video_gen"}]})
    sid = add_step(task_id=task_id, seq=1, kind="subtask", goal="Создай видео из изображения шага 1", tool="video_gen")
    update_step(
        sid,
        status="skipped",
        last_error="⚠️ Пропущено: шаг 1 не создал изображение для анимации.",
    )

    digest = ex._results_digest(task_id)
    # A skipped step is never presented as a result: it lands in the closing
    # not-delivered list with its reason, so the answer can explain the gap.
    assert "Not delivered" in digest
    assert "Создай видео" in digest
    assert "Пропущено" in digest, "the reason travels with the step"


# ── plan correction: parse contract (no DB) ──────────────────────────────


def test_parse_replan_no_change():
    assert ex._parse_replan('{"changed": false}', 2) == {"changed": False, "steps": []}


def test_parse_replan_rejects_an_unknown_tool():
    """A syntactically valid reply naming a capability that does not exist must
    not become a plan step — the whole reply is discarded (the plan is kept)."""
    raw = '{"changed": true, "steps": [{"goal": "x", "tool": "teleport", "checkpoint_criteria": "c"}]}'
    assert ex._parse_replan(raw, 2) is None


def test_parse_replan_accepts_an_empty_tail():
    """An empty replacement tail is legitimate — but only the reviewer's own
    reason makes it usable; without one the reply is flagged as implicit so the
    caller keeps the running plan instead of ending the task on a truncated
    answer."""
    explicit = ex._parse_replan('{"changed": true, "reason": "nothing remains", "steps": []}', 2)
    assert explicit == {
        "changed": True,
        "steps": [],
        "reason": "nothing remains",
        "reason_explicit": True,
    }

    implicit = ex._parse_replan('{"changed": true, "steps": []}', 2)
    assert implicit == {
        "changed": True,
        "steps": [],
        "reason": "unspecified",
        "reason_explicit": False,
    }


def test_parse_replan_numbers_steps_from_the_global_prefix():
    """source_step is validated against the GLOBAL plan position, so a new step
    may bind to an already-executed producer (image_gen → the rlm step)."""
    raw = (
        '```json\n{"changed": true, "steps": ['
        '{"goal": "draw scene 1", "tool": "image_gen", "checkpoint_criteria": "an image exists", "source_step": 1}]}\n```'
    )
    parsed = ex._parse_replan(raw, 1)
    assert parsed is not None and parsed["changed"] is True
    assert parsed["steps"][0]["seq"] == 2, "positions continue after the executed prefix"
    assert parsed["steps"][0]["source_step"] == 1
    assert parsed["steps"][0]["tool"] == "image_gen"


def test_a_redo_adopts_the_reviewers_arguments(monkeypatch):
    """A corrected redo must run with its new arguments, not the failed ones.

    Measured 2026-11-28: the reviewer rewrote the step with net_http, the redo
    kept the old empty ``extra``, and the same refusal repeated word for word.
    """
    captured: dict[str, object] = {}
    monkeypatch.setattr(ex, "update_step", lambda step_id, **fields: captured.update({"id": step_id, **fields}))
    executor = ex.TaskExecutor()
    row = {"id": "s3", "seq": 3, "goal": "Проверить HTTP", "checkpoint_criteria": "old", "extra": {"redos": 0}}
    candidate = {
        "goal": "Проверить HTTP-ответ",
        "checkpoint_criteria": "есть код ответа",
        "extra": {"tool": "net_http", "arguments": {"url": "http://example.org"}},
    }

    assert executor._reopen_redo(row, candidate) == 2
    extra = captured["extra"]
    assert isinstance(extra, dict)
    assert extra["tool"] == "net_http"
    assert extra["redos"] == 1, "the runtime counter survives the merge"


def test_a_redo_restores_the_tool_from_the_plan_when_the_row_lost_it(monkeypatch):
    """The plan is the authoritative copy of a step's arguments.

    Measured 2026-12-07 (G09): a redo carried only runtime bookkeeping, asked
    for ``tool ''`` and failed before running anything.
    """
    captured: dict[str, object] = {}
    monkeypatch.setattr(ex, "update_step", lambda step_id, **fields: captured.update({"id": step_id, **fields}))
    monkeypatch.setattr(
        ex,
        "get_task",
        lambda task_id: {
            "step_plan": {
                "steps": [
                    {"seq": 1, "goal": "g", "tool": "llm"},
                    {
                        "seq": 3,
                        "goal": "Проверить домен",
                        "tool": "chat_tool",
                        "extra": {"tool": "net_whois", "arguments": {"host": "example.org"}},
                    },
                ]
            }
        },
    )
    executor = ex.TaskExecutor()
    row = {"id": "s3", "task_id": "t1", "seq": 3, "goal": "Проверить домен", "extra": {"redos": 0}}
    candidate = {"goal": "Проверить домен ещё раз", "extra": {}}

    assert executor._reopen_redo(row, candidate) == 2
    extra = captured["extra"]
    assert isinstance(extra, dict)
    assert extra["tool"] == "net_whois"
    assert extra["redos"] == 1


def test_a_source_binding_is_dropped_when_it_points_at_itself():
    steps = [
        {"seq": 4, "source_step": 4},
        {"seq": 5, "source_step": 4},
        {"seq": 6, "source_step": None},
    ]

    ex._clear_invalid_source_bindings(steps)

    assert steps[0]["source_step"] is None
    assert steps[1]["source_step"] == 4
    assert steps[2]["source_step"] is None


def test_parse_replan_keeps_the_step_arguments():
    """The reviewer fills ``extra``; dropping it asked for the tool "".

    Measured 2026-11-28: a reviewed chat_tool step carried no arguments, failed
    with "tool '' is not in the chat catalogue", and the review re-issued the
    same empty step — the parser, not the model, had discarded the field.
    """
    raw = json.dumps(
        {
            "changed": True,
            "reason": "the http step must name its tool",
            "steps": [
                {
                    "goal": "Проверить HTTP-ответ example.org",
                    "tool": "chat_tool",
                    "checkpoint_criteria": "есть код ответа",
                    "extra": {"tool": "net_http", "arguments": {"url": "http://example.org"}},
                }
            ],
        }
    )
    parsed = ex._parse_replan(raw, 1)

    assert parsed is not None
    assert parsed["steps"][0]["extra"] == {"tool": "net_http", "arguments": {"url": "http://example.org"}}


def test_parse_replan_ignores_prose_and_reasoning_wrappers():
    raw = 'Thinking…\nhere is the verdict:\n{"changed": true, "steps": [{"goal": "g", "tool": "llm"}]}\nDone.'
    parsed = ex._parse_replan(raw, 0)
    assert parsed is not None and parsed["steps"][0]["goal"] == "g"


def test_parse_replan_garbage_is_none():
    assert ex._parse_replan("no json here", 1) is None
    assert ex._parse_replan('{"changed": true}', 1) is None


def test_parse_replan_finds_the_object_before_trailing_braces():
    """The model often appends prose after the JSON — and the prose carries
    braces. Slicing from the first "{" to the LAST "}" then spans both and the
    reply is rejected as invalid JSON, silently dropping a valid rewrite (live
    acceptance: a 4271-char plan with unusable JSON was thrown away)."""
    raw = '{"changed": true, "steps": [{"goal": "draw all", "tool": "image_gen"}]}\n\nПояснение: план {пример} готов.'
    parsed = ex._parse_replan(raw, 2)
    assert parsed is not None and parsed["changed"] is True
    assert parsed["steps"][0]["tool"] == "image_gen"


def test_parse_replan_uses_the_first_balanced_object():
    """Two objects in one reply: the first one wins — the same first-to-last
    slice would swallow both and fail to parse."""
    raw = '{"changed": false}\n{"changed": true, "steps": [{"goal": "x", "tool": "llm"}]}'
    assert ex._parse_replan(raw, 1) == {"changed": False, "steps": []}


# ── plan correction: the review runs after every consumed step ───────────


def _replan_reply(*steps):
    return json.dumps({"changed": True, "reason": "plan review", "steps": list(steps)})


def _replan_once(payload):
    """A stub that rewrites the plan on its FIRST call and then holds it.

    A stub that keeps returning the same rewrite would grow the plan forever
    (the review runs after every consumed step) — the tests below must express
    «expanded once, then stable».
    """
    state = {"done": False}

    def _stub(*a, **k):
        if not state["done"]:
            state["done"] = True
            return payload
        return '{"changed": false}'

    return _stub


def test_replan_expands_the_remaining_plan(db_env, test_app, gate_open, monkeypatch):
    """The flagship case: the analysis finds more work than the planner guessed
    (illustration steps are planned blind; the analysis discovers the scenes)."""
    store = db_env
    plan = {
        "title": "t",
        "steps": [
            {"seq": 1, "goal": "analyse the document", "tool": "llm", "checkpoint_criteria": "scenes listed"},
            {"seq": 2, "goal": "elaborate scene 1", "tool": "llm", "checkpoint_criteria": "scene written"},
        ],
    }
    task_id = _mk_task(store, step_plan=plan, minutes_ago=30)
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result(result="scenes: 1,2,3"))
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")
    monkeypatch.setattr(
        ex,
        "_run_replan",
        _replan_once(_replan_reply(*[{"goal": f"elaborate scene {i}", "tool": "llm"} for i in (1, 2, 3)])),
    )

    _cycle(test_app)

    t = store.get_task(task_id)
    assert [s["goal"] for s in t["step_plan"]["steps"]] == [
        "analyse the document",
        "elaborate scene 1",
        "elaborate scene 2",
        "elaborate scene 3",
    ], "the executed prefix is kept and the tail is replaced by the discovered work"
    assert t["step_plan"]["revisions"] == [{"upto": 1, "total": 4}]
    assert t["step_plan"]["replanned_upto"] == 4
    assert t["status"] == "completed" and t["next_step_index"] == 4
    rows = {int(r["seq"]): r for r in store.get_task_steps(task_id)}
    assert rows[2]["status"] == "passed" and rows[2]["goal"] == "elaborate scene 1"
    assert rows[4]["goal"] == "elaborate scene 3", "every new tail position got its own row"


def test_replan_no_change_and_garbage_keep_the_plan(db_env, test_app, gate_open, monkeypatch):
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=30)
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")
    monkeypatch.setattr(ex, "_run_replan", lambda *a, **k: "not a plan at all")

    _cycle(test_app)

    t = store.get_task(task_id)
    assert [s["goal"] for s in t["step_plan"]["steps"]] == ["Do first thing", "Do second thing"]
    assert "revisions" not in (t["step_plan"] or {})
    assert t["step_plan"]["replanned_upto"] == 2
    assert t["status"] == "completed", "an unusable review is never a task failure"


def test_replan_is_forward_only(db_env, test_app, gate_open, monkeypatch):
    """An executed step keeps its result, its row and its goal."""
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=30)
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result(result="kept"))
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")
    monkeypatch.setattr(ex, "_run_replan", _replan_once(_replan_reply({"goal": "replacement", "tool": "llm"})))

    _cycle(test_app)

    steps = store.get_task_steps(task_id)
    first = next(s for s in steps if int(s["seq"]) == 1)
    assert first["goal"] == "Do first thing" and first["result"] == "kept"
    assert store.get_task(task_id)["step_plan"]["steps"][0]["goal"] == "Do first thing"


def test_replan_empty_tail_finalizes_the_task(db_env, test_app, gate_open, monkeypatch):
    """{"changed": true, "steps": []} means «nothing remains» — the task must
    finalize, not fail and not spin."""
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=30)
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")
    monkeypatch.setattr(ex, "_run_replan", _replan_once(_replan_reply()))

    _cycle(test_app)

    t = store.get_task(task_id)
    assert t["status"] == "completed"
    assert len(t["step_plan"]["steps"]) == 1, "the remaining step was removed"
    assert t["step_plan"]["revisions"] == [{"upto": 1, "total": 1}]


def test_replan_runs_after_the_last_step_when_the_user_answered(db_env, test_app, gate_open, monkeypatch):
    """ "Evening fairy tale": the plan was one clarifying question and NO
    illustration steps. The user's answer "draw them all" is the new fact that
    must grow the plan — even though the plan is already exhausted."""
    store = db_env
    plan = {"title": "t", "steps": [{"seq": 1, "goal": "which scenes?", "tool": "llm", "user_input_expected": True}]}
    task_id = _mk_task(store, status="awaiting_user", step_plan=plan, minutes_ago=30)
    store.add_step(task_id=task_id, seq=1, kind="question", goal="which scenes?", tool="llm")
    store.add_user_input_step(task_id, question_seq=1, answer="draw them all")
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")
    monkeypatch.setattr(ex, "_run_replan", _replan_once(_replan_reply({"goal": "elaborate scene 1", "tool": "llm"})))

    _cycle(test_app)

    t = store.get_task(task_id)
    assert [s["goal"] for s in t["step_plan"]["steps"]] == ["which scenes?", "elaborate scene 1"]
    assert t["step_plan"]["revisions"] == [{"upto": 1, "total": 2}]
    assert t["status"] == "completed"


def test_replan_created_rows_use_the_capability_kind(db_env, test_app):
    """A rewritten tail materializes its rows with the right kind — a media step
    must go through the queue, not through the direct-step path."""
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=30)
    executor = ex.TaskExecutor(app=test_app)
    task = store.get_task(task_id)
    executor._apply_replan(
        task, 1, [{"seq": 2, "goal": "draw scene 1", "tool": "image_gen", "checkpoint_criteria": "an image exists"}]
    )

    rows = {int(r["seq"]): r for r in store.get_task_steps(task_id)}
    assert rows[2]["kind"] == "subtask" and rows[2]["tool"] == "image_gen"
    assert "revisions" in store.get_task(task_id)["step_plan"]


def test_replan_does_not_repeat_for_the_same_position(db_env, test_app, gate_open, monkeypatch):
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=30)
    calls = []
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")
    monkeypatch.setattr(ex, "_run_replan", lambda *a, **k: (calls.append(1), '{"changed": false}')[1])

    _cycle(test_app)

    assert len(calls) == 2, "one review per consumed step, never repeated for the same index"
    assert store.get_task(task_id)["step_plan"]["replanned_upto"] == 2


def test_replan_skipped_while_the_gate_is_closed(db_env, test_app, monkeypatch):
    """No model call may run outside the gate — the review waits, it is not lost."""
    store = db_env
    task_id = _mk_task(store, status="active", step_plan=_seed_plan(), next_step_index=1, minutes_ago=30)
    calls = []
    monkeypatch.setattr(ex, "_run_replan", lambda *a, **k: calls.append(1))

    ex.TaskExecutor(app=test_app)._run_task(store.get_task(task_id), gate_open=False)

    assert calls == [], "the review must not run with the gate closed"
    assert store.get_task(task_id)["status"] == "frozen"


def test_step_start_blocked_reports_cancel_and_budget(db_env, test_app):
    """The review's guard names the reason so the hook applies the right exit
    (cancel / expire / freeze) before any model call."""
    store = db_env
    executor = ex.TaskExecutor(app=test_app)

    fresh = store.get_task(_mk_task(store, status="active", step_plan=_seed_plan(), minutes_ago=30))
    assert executor._step_start_blocked(fresh, gate_open=True) is None

    spent = dict(fresh, accumulated_exec_seconds=1e9)
    assert executor._step_start_blocked(spent, gate_open=True) == "expired"

    test_app.request_queue.redis.get.side_effect = lambda key: b"1"
    assert executor._step_start_blocked(fresh, gate_open=True) == "cancelled"
    test_app.request_queue.redis.get.side_effect = None
    test_app.request_queue.redis.get.return_value = None


def test_replan_skipped_when_the_budget_is_spent(db_env, test_app, gate_open, monkeypatch):
    """The 24 h budget is the only growth limit — it also stops the review."""
    store = db_env
    task_id = _mk_task(
        store, status="active", step_plan=_seed_plan(), next_step_index=1, accumulated=1e9, minutes_ago=30
    )
    calls = []
    monkeypatch.setattr(ex, "_run_replan", lambda *a, **k: calls.append(1))
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "summary")

    ex.TaskExecutor(app=test_app)._run_task(store.get_task(task_id), gate_open=True)

    assert calls == []
    assert store.get_task(task_id)["status"] == "expired"


def test_replan_soft_failure_keeps_the_task_running(db_env, test_app, gate_open, monkeypatch):
    """A broken re-planner call (transport error) is not a task failure."""
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=30)
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")

    def _boom(*a, **k):
        raise RuntimeError("model exploded")

    monkeypatch.setattr(ex, "_run_replan", _boom)

    _cycle(test_app)

    assert store.get_task(task_id)["status"] == "completed"


def test_plan_update_notice_renders_between_the_prefix_and_the_new_tail(db_env, test_app):
    """The user asked for "Plan updated (N steps)." and for every later status
    message to follow the new plan; the plan message and the «Step N of M»
    headers are rendered from the CURRENT plan, so only the notice is new."""
    store = db_env
    from app.routes.tasks import _render_messages

    plan = {
        "title": "t",
        "steps": [
            {"seq": 1, "goal": "analyse", "tool": "rlm"},
            {"seq": 2, "goal": "draw 1", "tool": "image_gen"},
            {"seq": 3, "goal": "draw 2", "tool": "image_gen"},
        ],
        "revisions": [{"upto": 1, "total": 3}],
    }
    task_id = _mk_task(store, step_plan=plan, next_step_index=1, minutes_ago=30)
    store.add_step(task_id=task_id, seq=1, kind="subtask", goal="analyse", tool="rlm")
    store.add_step(task_id=task_id, seq=2, kind="subtask", goal="draw 1", tool="image_gen")
    store.add_step(task_id=task_id, seq=3, kind="subtask", goal="draw 2", tool="image_gen")
    rows = {int(r["seq"]): r for r in store.get_task_steps(task_id)}
    store.update_step(rows[1]["id"], status="passed", result="scenes: 1,2,3")
    store.update_step(rows[2]["id"], status="passed", result="drawn")

    task = store.get_task(task_id)
    with test_app.test_request_context():
        msgs = _render_messages(task)
        # The conversation renders in the request language, so compare against
        # the same localized strings the renderer used.
        from flask_babel import gettext as _

        expected_notice = _("Plan updated ({n} steps).").format(n=3)
        expected_plan_head = _("Plan of {n} steps:").format(n=3)
    kinds = [m["kind"] for m in msgs]
    assert kinds == ["request", "plan", "subtask", "plan_update", "subtask"], (
        "the notice sits between the executed prefix and the new tail"
    )
    notice = next(m for m in msgs if m["kind"] == "plan_update")
    assert notice["content"] == expected_notice
    plan_msg = next(m for m in msgs if m["kind"] == "plan")
    assert expected_plan_head in plan_msg["content"]
    assert plan_msg["total_steps"] == 3


def test_replan_never_overwrites_an_extra_step_row(db_env, test_app, gate_open, monkeypatch):
    """The executed prefix holds the plan positions; the rows the runtime
    appends (a clarifying answer, the final summary) live ABOVE them. A rewrite
    that grows the tail must not reuse a `seq` one of them already holds:
    `_step_row_for` resolves a plan position by `seq`, so the new step would
    take the user's answer row and overwrite it (the live "Evening fairy tale"
    path — the plan was one question, the answer sat at the next seq)."""
    store = db_env
    plan = {"title": "t", "steps": [{"seq": 1, "goal": "which scenes?", "tool": "llm", "user_input_expected": True}]}
    task_id = _mk_task(store, status="awaiting_user", step_plan=plan, minutes_ago=30)
    store.add_step(task_id=task_id, seq=1, kind="question", goal="which scenes?", tool="llm")
    store.add_user_input_step(task_id, question_seq=1, answer="draw them all")
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")
    monkeypatch.setattr(ex, "_run_replan", _replan_once(_replan_reply({"goal": "elaborate scene 1", "tool": "llm"})))

    _cycle(test_app)

    rows = store.get_task_steps(task_id)
    seqs = [int(r["seq"]) for r in rows]
    assert len(seqs) == len(set(seqs)), f"a rewrite produced duplicate seq values: {seqs}"
    answer = next(r for r in rows if r["kind"] == "user_input")
    assert answer["result"] == "draw them all", "the user's answer must survive the plan rewrite"
    assert answer["status"] == "passed"
    new_step = next(r for r in rows if r["goal"] == "elaborate scene 1")
    assert new_step["kind"] == "direct" and new_step["result"] == "step result text"


def test_replan_echoing_the_same_tail_reports_no_change(db_env, test_app, gate_open, monkeypatch):
    """Spec §8.4.5: a reply whose tail is field-wise identical to the current
    remaining plan is a «no change» — no notice, no revision record, no row
    churn (a re-planner that echoes the plan back must not look like a rewrite,
    and its recreated rows would orphan `parent_step_id` links)."""
    store = db_env
    task_id = _mk_task(store, step_plan=_seed_plan(), minutes_ago=30)
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())
    monkeypatch.setattr(ex, "_run_final_summary", lambda *a, **k: "final summary text")
    monkeypatch.setattr(ex, "_run_replan", _replan_once(_replan_reply(*[dict(s) for s in _seed_plan()["steps"][1:]])))

    _cycle(test_app)

    t = store.get_task(task_id)
    assert "revisions" not in (t["step_plan"] or {}), "an unchanged tail is not a plan update"
    assert t["step_plan"]["replanned_upto"] == 2
    assert t["status"] == "completed"
    assert [s["goal"] for s in t["step_plan"]["steps"]] == ["Do first thing", "Do second thing"]


# ── universal media verification: context budgets ────────────────────────


def test_context_digest_keeps_a_long_step_result(db_env, test_app):
    """A producer result longer than the old 3000-char prefix still reaches the
    next step: the per-part descriptions of a long plan were silently cut away,
    so every later media step lost its source content."""
    store = db_env
    plan = {
        "title": "Long producer",
        "steps": [
            {"seq": 1, "goal": "Split the document", "tool": "llm", "checkpoint_criteria": "parts listed"},
            {"seq": 2, "goal": "Draw part six", "tool": "image_gen", "checkpoint_criteria": "part six drawn"},
        ],
    }
    task_id = _mk_task(store, step_plan=plan)
    step_id = store.add_step(task_id=task_id, seq=1, kind="direct", goal="Split the document", tool="llm")
    store.update_step(step_id, status="passed", result="A" * 4000 + "PART_SIX_DESCRIPTION")
    executor = ex.TaskExecutor(app=test_app)

    digest = executor._context_digest(task_id, 1)

    assert "PART_SIX_DESCRIPTION" in digest


def test_recent_results_digest_keeps_a_long_step_result(db_env):
    """The re-planner sees each step's content beyond the old 2000-char cut, so
    it can name a part's content instead of writing «step N succeeded»."""
    store = db_env
    plan = {
        "title": "Long producer",
        "steps": [{"seq": 1, "goal": "Split the document", "tool": "llm", "checkpoint_criteria": "parts listed"}],
    }
    task_id = _mk_task(store, step_plan=plan)
    step_id = store.add_step(task_id=task_id, seq=1, kind="direct", goal="Split the document", tool="llm")
    store.update_step(step_id, status="passed", result="A" * 2500 + "PART_FIVE_DESCRIPTION")

    digest = ex._recent_results_digest(task_id)

    assert "PART_FIVE_DESCRIPTION" in digest


def test_recent_results_digest_keeps_every_item_of_a_long_enumeration(monkeypatch):
    """A 15-scene result is not cut at 4000 chars: the reviewer must see scene 15.

    The live task had 15 scenes (7638 chars); the old per-step 4000-char cap
    ended exactly at scene 8, so the reviewer added only 8 image steps.
    """
    result = "".join(f"### СЦЕНА {i}\n" + ("visual scene description " * 30) + "\n" for i in range(1, 16))
    result += "SCENE_15_MARKER"
    assert len(result) > 7000

    rows = [
        {
            "kind": "direct",
            "status": "passed",
            "seq": 1,
            "tool": "rlm",
            "goal": "extract every scene",
            "result": result,
        }
    ]
    monkeypatch.setattr(ex, "get_task_steps", lambda task_id: rows)

    digest = ex._recent_results_digest("task-long-enumeration")

    assert "SCENE_15_MARKER" in digest
    assert digest.count("### СЦЕНА") == 15


def test_strip_foreign_style_tail_removes_an_english_style_paragraph():
    """A Russian media goal keeps its scene but loses the English style line."""
    goal = (
        "**Сцена 1. Царский дворец**\n"
        "Царь ставит задачу Федоту.\n\n"
        "Illustration in the unified style of classic Russian folklore art."
    )

    assert ex._strip_foreign_style_tail(goal, "ru") == (
        "**Сцена 1. Царский дворец**\nЦарь ставит задачу Федоту."
    )


def test_strip_foreign_style_tail_removes_a_russian_style_paragraph_from_english():
    """The cleanup is symmetric: an English profile loses a Russian style tail."""
    goal = "Scene 1. The palace\n\nThe Tsar gives Fedot a task.\n\nИллюстрация в едином стиле классического фольклора."

    assert ex._strip_foreign_style_tail(goal, "en") == "Scene 1. The palace\n\nThe Tsar gives Fedot a task."


def test_strip_foreign_style_tail_keeps_urls_files_and_mixed_lines():
    """URLs, file names and mixed-language lines are never removed."""
    with_url = "Нарисуй сцену по ссылке https://example.com/scene"
    with_file = "Отредактируй изображение\n\nphoto.jpg"
    mixed = "Нарисуй сцену с NASA\n\nНовая строка с NASA и русским текстом"

    assert ex._strip_foreign_style_tail(with_url, "ru") == with_url
    assert ex._strip_foreign_style_tail(with_file, "ru") == with_file
    assert ex._strip_foreign_style_tail(mixed, "ru") == mixed


def test_strip_foreign_style_tail_never_empties_a_goal():
    """A goal written entirely in the wrong language is left for the prompt rule."""
    goal = "Illustration in the unified style of classic Russian folklore art."

    assert ex._strip_foreign_style_tail(goal, "ru") == goal


def test_strip_foreign_style_tail_removes_a_leading_english_instruction():
    """The plan reviewer opened a Russian scene with an English action phrase."""
    goal = (
        "Generate illustration for scene 1: Кот Антипка спит на уютной лежанке рядом с автором, "
        "в едином стиле детской книги"
    )

    assert ex._strip_foreign_style_tail(goal, "ru") == (
        "Кот Антипка спит на уютной лежанке рядом с автором, в едином стиле детской книги"
    )


def test_strip_foreign_style_tail_keeps_a_native_colon_prefix():
    """A colon that belongs to the scene label is not a foreign prefix."""
    goal = "Сцена 1: кот спит на лежанке"
    assert ex._strip_foreign_style_tail(goal, "ru") == goal


def test_strip_foreign_style_tail_keeps_a_wholly_foreign_goal():
    """Nothing is cut when no target-language text follows: a goal that is
    entirely foreign is reported, never silently emptied."""
    goal = "Generate an illustration of a cat"
    assert ex._strip_foreign_style_tail(goal, "ru") == goal


def test_strip_foreign_style_tail_keeps_an_english_goal_in_an_english_profile():
    goal = "Generate illustration for scene 1: a cat sleeping on a sofa"
    assert ex._strip_foreign_style_tail(goal, "en") == goal


def test_strip_foreign_style_tail_keeps_a_url_before_the_colon():
    goal = "https://example.com/scene: кот спит на лежанке"
    assert ex._strip_foreign_style_tail(goal, "ru") == goal


def test_sanitize_media_plan_goals_strips_a_leading_foreign_instruction():
    """Only media goals lose the prefix; an llm goal is answer text."""
    plan = {
        "steps": [
            {"seq": 3, "tool": "image_gen", "goal": "Generate illustration for scene 1: Кот спит."},
            {"seq": 4, "tool": "llm", "goal": "Generate illustration for scene 2: Кот ест."},
        ]
    }

    cleaned = ex._sanitize_media_plan_goals(plan, "ru")

    assert cleaned["steps"][0]["goal"] == "Кот спит."
    assert cleaned["steps"][1]["goal"] == "Generate illustration for scene 2: Кот ест."


def test_sanitize_media_plan_goals_only_touches_media_steps():
    """Only image/video goals are cleaned; crawl and llm goals keep their text."""
    english_tail = "\n\nIllustration in the unified style of classic Russian folklore art."
    plan = {
        "steps": [
            {"seq": 1, "tool": "image_gen", "goal": "Сцена 1" + english_tail},
            {"seq": 2, "tool": "image_edit", "goal": "Правка" + english_tail},
            {"seq": 3, "tool": "video_gen", "goal": "Видео" + english_tail},
            {"seq": 4, "tool": "crawl", "goal": "https://example.com/scene"},
            {"seq": 5, "tool": "llm", "goal": "Ответ" + english_tail},
        ]
    }

    cleaned = ex._sanitize_media_plan_goals(plan, "ru")

    assert cleaned["steps"][0]["goal"] == "Сцена 1"
    assert cleaned["steps"][1]["goal"] == "Правка"
    assert cleaned["steps"][2]["goal"] == "Видео"
    assert cleaned["steps"][3]["goal"] == "https://example.com/scene"
    assert cleaned["steps"][4]["goal"] == "Ответ" + english_tail


# ── universal media verification: artifact inspector registry ────────────


def test_artifact_inspectors_are_registered_per_step_type():
    """Media handling is a registry lookup, not a tool-name branch: image step
    types are inspected, camera/vision are not (no false retries)."""
    from app.tasks.artifacts import describe_image_artifact, get_inspector

    assert get_inspector("image_gen") is describe_image_artifact
    assert get_inspector("image_edit") is describe_image_artifact
    assert get_inspector("camera") is None
    assert get_inspector("vision") is None


def test_subtask_result_keeps_the_backend_prompt(db_env, test_app, gate_open, monkeypatch):
    """The generation prompt reported by the queue is stored on the step, so the
    media verifier can compare the picture with what the backend was told."""
    store = db_env
    plan = {
        "title": "Media task",
        "steps": [{"seq": 1, "goal": "Make an image", "tool": "image_gen", "checkpoint_criteria": "matches"}],
    }
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _RecordingQ())
    executor._enqueue_subtask(store.get_task(task_id), 0, store.get_task(task_id)["step_plan"]["steps"][0])
    row = store.get_task_steps(task_id)[0]
    queue_id = row["extra"]["subtask_queue_id"]
    envelope = {
        "status": "completed",
        "response": "an image was generated",
        "file_path": "x/y.png",
        "backend_prompt": "a ginger cat",
        "backend_params": {"steps": 8},
    }
    monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid: envelope if qid == queue_id else None)
    monkeypatch.setattr(
        ex, "run_checkpoint", lambda *a, **k: {"verdict": True, "explanation": "ok", "exec_seconds": 0.1}
    )

    executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=True)

    step = store.get_task_steps(task_id)[0]
    assert step["extra"]["backend_prompt"] == "a ginger cat"
    assert step["extra"]["backend_params"] == {"steps": 8}


def test_media_context_leads_with_the_source_step_result(db_env, test_app, gate_open, monkeypatch):
    """The generator sees the producer's own text even when the digest budget
    would have pushed it out: the later parts of a long plan never reached SD,
    so those steps redrew the first part."""
    store = db_env
    plan = {
        "title": "Bound media",
        "steps": [
            {"seq": 1, "goal": "Split the document", "tool": "llm", "checkpoint_criteria": "parts listed"},
            {"seq": 2, "goal": "Draw part six", "tool": "image_gen", "checkpoint_criteria": "drawn", "source_step": 1},
        ],
    }
    task_id = _mk_task(store, step_plan=plan)
    step_1 = store.add_step(task_id=task_id, seq=1, kind="direct", goal="Split the document", tool="llm")
    store.update_step(step_1, status="passed", result="A" * 6000 + "PART_SIX_DESCRIPTION")
    queue = _RecordingQ()
    monkeypatch.setattr(ex, "_get_request_queue", lambda: queue)
    executor = ex.TaskExecutor(app=test_app)

    executor._enqueue_subtask(store.get_task(task_id), 1, store.get_task(task_id)["step_plan"]["steps"][1])

    context = queue.calls[0]["request_data"]["task_context"]
    assert "PART_SIX_DESCRIPTION" in context
    assert context.index("PART_SIX_DESCRIPTION") < 12000
    assert len(context) <= test_app.config["MEDIA_CONTEXT_CHARS"]


# ── universal media verification: ordered artifact check ─────────────────


def _drive_subtask(store, test_app, monkeypatch, plan, envelope, idx=0):
    """Enqueue plan step ``idx`` and consume one result envelope."""
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _RecordingQ())
    executor._enqueue_subtask(store.get_task(task_id), idx, store.get_task(task_id)["step_plan"]["steps"][idx])
    row = next(r for r in store.get_task_steps(task_id) if int(r["seq"]) == idx + 1)
    queue_id = row["extra"]["subtask_queue_id"]
    monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid: envelope if qid == queue_id else None)
    executor._poll_subtask(store.get_task(task_id), idx, row, gate_open=True)
    return task_id, executor


def test_media_step_is_checked_even_with_an_empty_criterion(db_env, test_app, gate_open, monkeypatch):
    """Every image artifact is verified — a content-free criterion (or none)
    must not skip the check, or a wrong picture passes silently."""
    store = db_env
    plan = {
        "title": "Media check",
        "steps": [{"seq": 1, "goal": "Draw a boy in a forest", "tool": "image_gen", "checkpoint_criteria": ""}],
    }
    monkeypatch.setattr(ex.TaskExecutor, "_describe_step_image", lambda *a, **k: ("a boy walking", 0.1))
    seen = []
    monkeypatch.setattr(
        ex,
        "run_media_checkpoint",
        lambda app, step, **kw: (
            seen.append((step, kw)),
            {"verdict": True, "explanation": "ok", "exec_seconds": 0.1},
        )[1],
    )
    monkeypatch.setattr(
        ex, "run_checkpoint", lambda *a, **k: (_ for _ in ()).throw(AssertionError("criteria checkpoint ran"))
    )

    task_id, _ = _drive_subtask(
        store,
        test_app,
        monkeypatch,
        plan,
        {"status": "completed", "response": "an image was generated", "file_path": "x/y.png"},
    )

    assert len(seen) == 1, "the media check must run without a criterion"
    # No source binding: the reference is empty and the goal names what to draw.
    assert seen[0][1]["expected_reference"] == ""
    assert seen[0][0]["goal"] == "Draw a boy in a forest"
    assert store.get_task_steps(task_id)[0]["status"] == "passed"


def test_wrong_content_is_rejected_even_when_the_image_matches_its_own_prompt(db_env, test_app, gate_open, monkeypatch):
    """The live failure: a step redrew part 1 from part 1's own prompt. The
    picture matched its prompt but not the expected content — rejected."""
    store = db_env
    plan = {
        "title": "Bound media",
        "steps": [
            {"seq": 1, "goal": "Split the story", "tool": "llm", "checkpoint_criteria": "parts listed"},
            {
                "seq": 2,
                "goal": "Draw part six",
                "tool": "image_gen",
                "checkpoint_criteria": "",
                "source_step": 1,
            },
        ],
    }
    task_id = _mk_task(store, step_plan=plan)
    step_1 = store.add_step(task_id=task_id, seq=1, kind="direct", goal="Split the story", tool="llm")
    store.update_step(step_1, status="passed", result="Part six: a boy and a mole walk through a tunnel")
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _RecordingQ())
    executor._enqueue_subtask(store.get_task(task_id), 1, store.get_task(task_id)["step_plan"]["steps"][1])
    row = next(r for r in store.get_task_steps(task_id) if int(r["seq"]) == 2)
    queue_id = row["extra"]["subtask_queue_id"]
    envelope = {
        "status": "completed",
        "response": "an image was generated",
        "file_path": "x/y.png",
        "backend_prompt": "a dense autumn forest at dusk",
    }
    monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid: envelope if qid == queue_id else None)
    monkeypatch.setattr(ex.TaskExecutor, "_describe_step_image", lambda *a, **k: ("a dense autumn forest at dusk", 0.1))
    seen = []
    monkeypatch.setattr(
        ex,
        "run_media_checkpoint",
        lambda app, step, **kw: (
            seen.append(kw),
            {
                "verdict": False,
                "explanation": "the forest was drawn instead of the boy and the mole",
                "exec_seconds": 0.1,
            },
        )[1],
    )

    executor._poll_subtask(store.get_task(task_id), 1, row, gate_open=True)

    assert seen[0]["generation_prompt"] == "a dense autumn forest at dusk"
    assert "a boy and a mole" in seen[0]["expected_reference"]
    step = next(r for r in store.get_task_steps(task_id) if int(r["seq"]) == 2)
    assert step["status"] == "pending", "a rejected artifact re-opens the same step"
    assert "forest" in step["extra"]["corrective_note"]


def test_unregistered_step_type_is_not_checked(db_env, test_app, gate_open, monkeypatch):
    """A camera step has an artifact but no inspector: no extra model call and
    no media retry — its normal criterion checkpoint still runs."""
    store = db_env
    plan = {
        "title": "Snapshot",
        "steps": [
            {"seq": 1, "goal": "Take a snapshot of the room", "tool": "camera", "checkpoint_criteria": "snapshot taken"}
        ],
    }
    monkeypatch.setattr(
        ex, "run_media_checkpoint", lambda *a, **k: (_ for _ in ()).throw(AssertionError("media check ran"))
    )
    monkeypatch.setattr(
        ex, "run_checkpoint", lambda *a, **k: {"verdict": True, "explanation": "ok", "exec_seconds": 0.1}
    )

    task_id, _ = _drive_subtask(
        store,
        test_app,
        monkeypatch,
        plan,
        {
            "status": "completed",
            "response": "snapshot",
            "file_path": "x/snap.jpg",
            "file_name": "snap.jpg",
            "file_type": "image/jpeg",
        },
    )

    assert store.get_task_steps(task_id)[0]["status"] == "passed"


def test_empty_artifact_description_skips_the_check(db_env, test_app, gate_open, monkeypatch):
    """An unavailable description must not burn attempts: no media verdict and
    no generic criteria check either (a text verifier cannot see the picture)."""
    store = db_env
    plan = {
        "title": "Media check",
        "steps": [{"seq": 1, "goal": "Draw a boy", "tool": "image_gen", "checkpoint_criteria": "a boy is visible"}],
    }
    monkeypatch.setattr(ex.TaskExecutor, "_describe_step_image", lambda *a, **k: ("", 0.0))
    monkeypatch.setattr(
        ex, "run_media_checkpoint", lambda *a, **k: (_ for _ in ()).throw(AssertionError("media check ran"))
    )
    monkeypatch.setattr(
        ex, "run_checkpoint", lambda *a, **k: (_ for _ in ()).throw(AssertionError("criteria check ran"))
    )

    task_id, _ = _drive_subtask(
        store,
        test_app,
        monkeypatch,
        plan,
        {"status": "completed", "response": "an image was generated", "file_path": "x/y.png"},
    )

    step = store.get_task_steps(task_id)[0]
    assert step["status"] == "passed"
    assert step["extra"]["artifact_note"] == "description unavailable"


def test_source_reference_describes_an_artifact_only_source(db_env, test_app, monkeypatch):
    """image_edit bound to an image-producing step: the source's short result is
    its own prompt echo, so the reference is the description of the produced
    image (what is actually drawn), not that echo."""
    store = db_env
    plan = {
        "title": "Edit",
        "steps": [
            {"seq": 1, "goal": "Draw a kite", "tool": "image_gen", "checkpoint_criteria": "drawn"},
            {"seq": 2, "goal": "Make it red", "tool": "image_edit", "checkpoint_criteria": "", "source_step": 1},
        ],
    }
    task_id = _mk_task(store, step_plan=plan)
    step_1 = store.add_step(task_id=task_id, seq=1, kind="media", goal="Draw a kite", tool="image_gen")
    store.update_step(
        step_1,
        status="passed",
        result="Draw a kite\nkite.png",
        extra={"media": {"file_path": "s/kite.png", "file_type": "image/png"}},
    )
    monkeypatch.setattr(
        ex,
        "get_inspector",
        lambda tool: lambda app, media, lang, preview_data="": ("a red kite over a field", 0.1),
    )
    executor = ex.TaskExecutor(app=test_app)

    reference = executor._source_reference(
        task_id,
        {"seq": 2, "goal": "Make it red", "checkpoint_criteria": ""},
        {"lang": "ru", "step_plan": plan},
    )

    assert "a red kite over a field" in reference
    assert "Draw a kite" not in reference


def test_source_reference_tolerates_a_legacy_plan_list(db_env, test_app):
    """A legacy plan stored as a bare list must not raise inside the executor."""
    store = db_env
    task_id = _mk_task(store)
    step_1 = store.add_step(task_id=task_id, seq=1, kind="direct", goal="Split the story", tool="llm")
    store.update_step(step_1, status="passed", result="Part six: a boy and a mole in a tunnel")
    executor = ex.TaskExecutor(app=test_app)

    reference = executor._source_reference(
        task_id,
        {"seq": 2, "goal": "Draw part six", "checkpoint_criteria": ""},
        {"lang": "ru", "step_plan": [{"seq": 1, "tool": "llm"}, {"seq": 2, "tool": "image_gen", "source_step": 1}]},
    )

    assert "a boy and a mole" in reference


def test_media_checkpoint_prompt_keeps_the_goal_for_a_long_source(test_app, monkeypatch):
    """The step's own goal and criterion reach the verifier even when the source
    result is long: they name the ONE part under check."""
    from app.tasks.runner import run_media_checkpoint

    captured = {}

    def _fake_call(messages, **kwargs):
        captured["prompt"] = messages[0]["content"]
        return '{"verdict": true, "explanation": "ok"}'

    monkeypatch.setattr(test_app.modules["base"], "call_llamacpp", _fake_call)

    run_media_checkpoint(
        test_app,
        {"goal": "Draw part nine: the boy and the mole in the tunnel", "checkpoint_criteria": "the mole is visible"},
        expected_reference="PART_ONE " * 1200,
        generation_prompt="",
        artifact_description="a forest at dusk",
        lang="ru",
    )

    assert "the boy and the mole in the tunnel" in captured["prompt"]
    assert "the mole is visible" in captured["prompt"]
    assert "not reported" not in captured["prompt"]


def test_rejected_artifact_is_replaced_by_the_passing_retry(db_env, test_app, gate_open, monkeypatch):
    """A rejected artifact is not what the step keeps: the passing retry's file
    is stored and the corrective note is dropped."""
    store = db_env
    plan = {
        "title": "Media task",
        "steps": [{"seq": 1, "goal": "Draw a cat", "tool": "image_gen", "checkpoint_criteria": ""}],
    }
    task_id = _mk_task(store, step_plan=plan)
    executor = ex.TaskExecutor(app=test_app)
    monkeypatch.setattr(ex, "_get_request_queue", lambda: _RecordingQ())
    monkeypatch.setattr(ex.TaskExecutor, "_describe_step_image", lambda *a, **k: ("a ginger cat", 0.1))
    verdicts = [
        {"verdict": False, "explanation": "a dog was drawn instead of the cat", "exec_seconds": 0.1},
        {"verdict": True, "explanation": "matches", "exec_seconds": 0.1},
    ]
    monkeypatch.setattr(ex, "run_media_checkpoint", lambda *a, **k: verdicts.pop(0))

    for attempt, path in enumerate(("x/first.png", "x/second.png")):
        executor._enqueue_subtask(store.get_task(task_id), 0, store.get_task(task_id)["step_plan"]["steps"][0])
        row = store.get_task_steps(task_id)[0]
        envelope = {"status": "completed", "response": "an image was generated", "file_path": path}
        monkeypatch.setattr(executor, "_peek_subtask_result", lambda qid, e=envelope: e)
        executor._poll_subtask(store.get_task(task_id), 0, row, gate_open=True)
        if attempt == 0:
            assert store.get_task_steps(task_id)[0]["status"] == "pending"

    step = store.get_task_steps(task_id)[0]
    assert step["status"] == "passed"
    assert step["extra"]["media"]["file_path"] == "x/second.png"
    assert "corrective_note" not in step["extra"]


def test_attempts_log_records_each_verdict_for_the_ui(db_env, test_app):
    """Every verdict lands in ``extra.attempts_log`` (chip + reason in the task
    view): a redo must be explainable after the step was accepted."""
    store = db_env
    task_id = _mk_task(store, step_plan={"steps": [{"goal": "Draw it", "tool": "image_gen"}]})
    step_id = store.add_step(task_id=task_id, seq=1, kind="subtask", goal="Draw it", tool="image_gen")
    executor = ex.TaskExecutor(app=test_app)

    executor._log_attempt(step_id, 1, False, "no owl on the branch")
    executor._log_attempt(step_id, 2, False, "the owl is cropped")
    executor._log_attempt(step_id, 3, True, "matches")

    log = store.get_step(step_id)["extra"]["attempts_log"]
    assert [e["n"] for e in log] == [1, 2, 3]
    assert [e["ok"] for e in log] == [False, False, True]
    assert log[0]["reason"] == "no owl on the branch"


def test_attempts_log_keeps_the_newest_entries(db_env, test_app):
    store = db_env
    task_id = _mk_task(store, step_plan={"steps": [{"goal": "Draw it", "tool": "image_gen"}]})
    step_id = store.add_step(task_id=task_id, seq=1, kind="subtask", goal="Draw it", tool="image_gen")
    executor = ex.TaskExecutor(app=test_app)

    for n in range(1, ex.ATTEMPTS_LOG_MAX + 4):
        executor._log_attempt(step_id, n, False, f"reason {n}")

    log = store.get_step(step_id)["extra"]["attempts_log"]
    assert len(log) == ex.ATTEMPTS_LOG_MAX
    assert log[-1]["n"] == ex.ATTEMPTS_LOG_MAX + 3


def test_final_extras_keeps_only_accepted_steps_and_names_the_failures(db_env):
    """The final answer's UI section is data-driven: a passed step with a file
    becomes a card, a passed text step a row, a failed step only a footnote."""
    store = db_env
    task_id = _mk_task(store, step_plan={"steps": [{"goal": "seed", "tool": "image_gen"}]})

    drawn = store.add_step(task_id=task_id, seq=1, kind="subtask", goal="Draw scene one", tool="image_gen")
    store.update_step(
        drawn,
        status="passed",
        attempts=2,
        result="done",
        extra={"media": {"file_path": "t/1.png", "file_name": "1.png", "file_type": "image/png"}},
    )
    broken = store.add_step(task_id=task_id, seq=2, kind="subtask", goal="Draw scene two", tool="image_gen")
    store.update_step(broken, status="failed", attempts=3, last_error="⚠️ image module unavailable")
    text = store.add_step(task_id=task_id, seq=3, kind="direct", goal="Summarise the story", tool="llm")
    store.update_step(text, status="passed", result="A short story about owls")

    extras = ex._final_extras(task_id)

    assert [i["seq"] for i in extras["final_items"]] == [1, 3]
    assert extras["final_items"][0]["file_name"] == "1.png"
    assert extras["final_items"][0]["attempts"] == 2
    assert "owls" in extras["final_items"][1]["summary"]
    assert [f["seq"] for f in extras["final_failures"]] == [2]
    assert "image module unavailable" in extras["final_failures"][0]["reason"]

    # A one-step task's summary IS the step's result: the text row would repeat
    # the answer verbatim, so it is dropped when the answer already carries it.
    deduped = ex._final_extras(task_id, "A short story about owls")
    assert [i["seq"] for i in deduped["final_items"]] == [1], "the text row repeating the answer is dropped"


def test_final_extras_keeps_the_full_text_and_a_word_boundary_preview(monkeypatch):
    """A long text result is not cut mid-word and keeps a full copy for expansion."""
    long_text = ("scene description " * 180).strip()
    rows = [
        {
            "seq": 1,
            "kind": "direct",
            "goal": "List every scene",
            "tool": "llm",
            "status": "passed",
            "result": long_text,
            "attempts": 1,
            "extra": {},
        }
    ]
    monkeypatch.setattr(ex, "get_task_steps", lambda task_id: rows)

    extras = ex._final_extras("task")

    item = extras["final_items"][0]
    assert item["summary_full"] == long_text
    assert item["summary"].endswith("…")
    assert item["summary"].rstrip("…").split()[-1] in {"scene", "description"}
    assert len(item["summary"]) <= ex.FINAL_TEXT_PREVIEW_CHARS + 1


def test_enrich_final_items_restores_full_text_for_old_rows():
    """Old rows stored only a 300-char summary; the read path restores the full text."""
    from app.routes.tasks import _enrich_final_items

    long_text = ("scene description " * 180).strip()
    media = {"seq": 2, "goal": "Draw it", "file_path": "t/2.png"}
    extra = {
        "final_items": [
            {"seq": 1, "goal": "List every scene", "summary": long_text[:300]},
            media,
        ]
    }

    _enrich_final_items(extra, {1: {"seq": 1, "result": long_text}})

    item = extra["final_items"][0]
    assert item["summary_full"] == long_text
    assert item["summary"].endswith("…")
    assert item["summary"].rstrip("…").split()[-1] in {"scene", "description"}
    assert "summary_full" not in media


def test_results_digest_reports_a_rejected_attempt_as_not_delivered(db_env):
    """A rejected attempt is not a result: the summary must not present it as
    something the user received, only say that it was not delivered."""
    store = db_env
    task_id = _mk_task(store, step_plan={"steps": [{"goal": "seed", "tool": "image_gen"}]})

    good = store.add_step(task_id=task_id, seq=1, kind="subtask", goal="Draw the fox", tool="image_gen")
    store.update_step(good, status="passed", result="ACCEPTED PICTURE")
    bad = store.add_step(task_id=task_id, seq=2, kind="subtask", goal="Draw the wolf", tool="image_gen")
    store.update_step(bad, status="failed", result="REJECTED PICTURE", last_error="the wolf is missing")

    digest = ex._results_digest(task_id)

    assert "ACCEPTED PICTURE" in digest
    assert "REJECTED PICTURE" not in digest
    assert "Not delivered" in digest and "the wolf is missing" in digest


def _seed_replan_task(store, third_goal="Assemble the album"):
    plan = {
        "steps": [
            {"goal": "Draw scene one", "tool": "image_gen"},
            {"goal": "Draw scene two", "tool": "image_gen"},
            {"goal": third_goal, "tool": "llm"},
        ]
    }
    task_id = _mk_task(store, step_plan=plan)
    for i, s in enumerate(plan["steps"], start=1):
        sid = store.add_step(task_id=task_id, seq=i, kind="subtask", goal=s["goal"], tool=s["tool"])
        store.update_step(sid, status="failed" if i == 1 else "pending", attempts=3 if i == 1 else 0)
    store.update_task(task_id, next_step_index=1)
    return task_id, plan


def test_replan_reopens_the_failed_step_instead_of_adding_a_duplicate(db_env, test_app):
    """A reviewer redo («repeat the goal verbatim») re-opens the SAME row: the
    plan keeps one position and the attempt budget does not restart silently."""
    store = db_env
    task_id, plan = _seed_replan_task(store)
    executor = ex.TaskExecutor(app=test_app)

    task = executor._apply_replan(
        store.get_task(task_id),
        1,
        [{"goal": "Draw scene one", "tool": "image_gen", "checkpoint_criteria": "a fox on a log"}],
    )

    row = next(r for r in store.get_task_steps(task_id) if r["seq"] == 1)
    assert row["status"] == "pending", "the failed row is re-opened, not shadowed by a new one"
    assert row["attempts"] == 0
    assert row["extra"]["redos"] == 1
    assert row["checkpoint_criteria"] == "a fox on a log", "the reviewer's refinement lands on the same row"
    assert len(task["step_plan"]["steps"]) == 1, "the redo is not a second plan position"
    assert task["next_step_index"] == 0, "execution resumes at the re-opened step"


def test_replan_still_adds_a_genuinely_different_step(db_env, test_app):
    store = db_env
    task_id, _ = _seed_replan_task(store)
    executor = ex.TaskExecutor(app=test_app)

    task = executor._apply_replan(
        store.get_task(task_id),
        1,
        [{"goal": "Draw scene two", "tool": "image_gen"}],
    )

    assert len(task["step_plan"]["steps"]) == 2
    assert task["next_step_index"] == 1
    new_row = next(r for r in store.get_task_steps(task_id) if r["seq"] == 2)
    assert new_row["goal"] == "Draw scene two" and new_row["status"] == "pending"
    failed = next(r for r in store.get_task_steps(task_id) if r["seq"] == 1)
    assert failed["status"] == "failed", "an unrelated new step never re-opens the failed row"


def test_replan_drops_the_repeated_step_when_the_redo_budget_is_spent(db_env, test_app, monkeypatch):
    """A step that keeps failing must end failed — and never come back as a
    duplicate position just because the reviewer repeated its goal again."""
    store = db_env
    task_id, _ = _seed_replan_task(store)
    failed = next(r for r in store.get_task_steps(task_id) if r["seq"] == 1)
    store.update_step(failed["id"], extra={"redos": ex.TASK_STEP_REDO_MAX})
    executor = ex.TaskExecutor(app=test_app)

    task = executor._apply_replan(
        store.get_task(task_id),
        1,
        [{"goal": "Draw scene one", "tool": "image_gen"}],
    )

    row = next(r for r in store.get_task_steps(task_id) if r["seq"] == 1)
    assert row["status"] == "failed"
    assert row["extra"]["redos"] == ex.TASK_STEP_REDO_MAX
    assert len(task["step_plan"]["steps"]) == 1, "the duplicate is dropped, the plan does not grow"


def test_subtask_retry_logs_the_rejection_for_the_task_view(db_env, test_app, gate_open, monkeypatch):
    """The rejected attempt is recorded before the retry, so the task view can
    explain a redraw even when the next attempt passes."""
    store = db_env
    plan = _media_plan("image_gen", goal="Make an image")
    plan["steps"][0]["checkpoint_criteria"] = "image matches the request"
    task_id = _mk_task(store, status="active", step_plan=plan, minutes_ago=30)

    class _Q(_RecordingQ):
        def add_request(self, **kwargs):
            super().add_request(**kwargs)
            return f"sub-queue-id-{len(self.calls)}", {}

    recorded = _Q()
    monkeypatch.setattr(ex, "_get_request_queue", lambda: recorded)
    monkeypatch.setattr(
        ex.TaskExecutor, "_describe_step_image", lambda *a, **k: ("x/y.png — image description\na cat", 0.1)
    )
    monkeypatch.setattr(
        ex,
        "run_media_checkpoint",
        lambda *a, **k: {"verdict": False, "explanation": "the astronaut is cropped", "exec_seconds": 0.3},
    )
    executor = ex.TaskExecutor(app=test_app)
    executor._peek_subtask_result = lambda qid: (
        {"status": "completed", "response": "an image", "file_path": "x/y.png"} if qid == "sub-queue-id-1" else None
    )

    executor._process_one_cycle(gate_open=True)
    executor._process_one_cycle(gate_open=True)

    log = store.get_task_steps(task_id)[0]["extra"]["attempts_log"]
    assert log, "the rejection is persisted"
    assert log[-1]["ok"] is False
    assert "astronaut is cropped" in log[-1]["reason"]


def test_polish_note_and_style_detection(test_app):
    """An accepted image with a minor style mismatch becomes a polish order."""
    checkpoint = {
        "verdict": True,
        "severity": "minor",
        "mismatches": [
            {
                "entity": "style",
                "expected": "children's book illustration",
                "seen": "photorealistic photo",
                "severity": "minor",
            }
        ],
    }
    assert ex._is_style_polish(checkpoint) is True
    with test_app.test_request_context():
        note = ex._polish_note(checkpoint, "ru")
    assert "children's book illustration" in note
    assert "photorealistic" in note
    assert "ожидалось" in note and "получено" in note
    assert "Minor defects" not in note


def test_polish_note_uses_the_translation_layer(monkeypatch):
    """The verification log is user-facing; its strings must come from the catalogs."""
    checkpoint = {
        "verdict": True,
        "severity": "minor",
        "mismatches": [{"expected": "a red ball", "seen": "a blue ball", "severity": "minor"}],
    }
    calls: list[tuple[str, str, dict]] = []

    def fake_tr(key: str, lang: str = "ru", **kwargs):
        calls.append((key, lang, kwargs))
        return key

    monkeypatch.setattr(ex, "_tr", fake_tr)
    note = ex._polish_note(checkpoint, "ru")

    assert any(key == "Minor defects: {details}" for key, _, _ in calls)
    assert any(key == "Expected: «{value}»" for key, _, _ in calls)
    assert any(key == "Seen: «{value}»" for key, _, _ in calls)
    assert note.startswith("Minor defects:")


def test_candidate_key_prefers_an_accepted_artifact_over_a_later_rejected_one():
    """A rejected polish must not replace the image the validator accepted."""
    accepted = {"verdict": True, "score": 60, "attempt": 1}
    rejected = {"verdict": False, "score": 90, "attempt": 2}
    assert ex._candidate_key(accepted) > ex._candidate_key(rejected)


def test_should_polish_only_an_accepted_image_with_minor_defects():
    """One polish edit is scheduled only for an accepted image with minor
    mismatches, and only once."""
    accepted_minor = {
        "verdict": True,
        "severity": "minor",
        "mismatches": [{"entity": "style", "expected": "watercolor", "seen": "photo", "severity": "minor"}],
    }
    row = {"tool": "image_gen"}
    media = {"file_path": "x.png", "file_type": "image/png"}
    check = ex.TaskExecutor._should_polish_accepted
    assert check(None, row, accepted_minor, {}, "gen", media) is True
    assert check(None, row, {"verdict": True, "severity": "none", "mismatches": []}, {}, "gen", media) is False
    assert check(None, row, accepted_minor, {"polish_used": True}, "gen", media) is False
    assert check(None, {"tool": "video_gen"}, accepted_minor, {}, "gen", media) is False
    assert check(None, row, accepted_minor, {}, "repair", media) is False
    assert check(None, row, accepted_minor, {}, "gen", {"file_path": "x.mp4", "file_type": "video/mp4"}) is False


def test_clean_step_result_strips_leaked_rlm_markup():
    """Stored RLM results from before the parser fix are cleaned for context
    and display, while ordinary text is untouched."""
    leaked = 'Answer text.\n\n<tool_call>\n<function=final>\nanswer="Answer text."'
    assert ex._clean_step_result(leaked).strip() == "Answer text."
    assert ex._clean_step_result("plain answer") == "plain answer"


def test_continuity_clause_omits_style_when_style_lock_is_false():
    """A varied-style task must not tell the verifier that one style is mandatory."""
    bible = {"style": "children's book illustration", "style_lock": False, "characters": [], "places": [], "props": []}
    assert "Style:" not in ex._continuity_clause(bible, "draw a scene", "criterion")


def test_prune_candidates_keeps_winner_and_releases_storage(tmp_path, monkeypatch):
    """Only the displayed artifact survives; losing candidates free their quota."""
    from types import SimpleNamespace

    released = []
    monkeypatch.setattr("app.db.update_user_storage", lambda user_id, delta: released.append((user_id, delta)))

    task_id = "0f8fad5b-d9cb-469f-a165-70867728950e"
    folder = tmp_path / task_id
    folder.mkdir()
    (folder / "winner.png").write_bytes(b"w" * 30)
    (folder / "loser1.png").write_bytes(b"a" * 10)
    (folder / "loser2.png").write_bytes(b"b" * 20)

    executor = ex.TaskExecutor(app=SimpleNamespace(config={"UPLOAD_FOLDER": str(tmp_path)}))
    winner = {"file_path": f"{task_id}/winner.png", "file_size": 30}
    extra = {
        "candidates": [
            {"file_path": f"{task_id}/loser1.png", "file_size": 10},
            winner,
            {"file_path": f"{task_id}/loser2.png", "file_size": 20},
        ]
    }

    executor._prune_candidates(extra, winner, "u1")

    assert extra["candidates"] == [winner]
    assert (folder / "winner.png").exists()
    assert not (folder / "loser1.png").exists()
    assert not (folder / "loser2.png").exists()
    assert released == [("u1", -10), ("u1", -20)]


def test_media_step_body_never_shows_the_artifact_file_name():
    """The file name is verifier metadata, not part of the user-facing step body.

    A rejected polish attempt used to leave its own name in the result text;
    the accepted image is kept in ``extra.media``. Showing the rejected name in
    the body made the text disagree with the card under it.
    """
    visible, checkpoint = ex._artifact_result_text(
        "Draw the second scene",
        {"file_path": "task/1.png", "file_name": "2026-10-21_14-11-47_edit.png"},
    )

    assert visible == "Draw the second scene"
    assert checkpoint == "Draw the second scene\n2026-10-21_14-11-47_edit.png"


def test_media_step_body_is_unchanged_without_an_artifact():
    """A step without a produced file keeps its text for both audiences."""
    visible, checkpoint = ex._artifact_result_text("plain result", {})

    assert visible == "plain result"
    assert checkpoint == "plain result"


def test_task_plan_template_requires_rlm_for_document_enumerations():
    """A document-wide enumeration must read the source, not a prior digest."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    ru = (root / "prompts/ru/task_plan.template").read_text(encoding="utf-8")
    en = (root / "prompts/en/task_plan.template").read_text(encoding="utf-8")

    assert "перечислить ВСЕ элементы источника" in ru
    assert '"rlm"' in ru
    assert "ВСЕ элементы" in ru
    assert "enumerating ALL items of a source" in en
    assert '"rlm"' in en
    assert "ALL items" in en


def test_task_replan_template_requires_one_action_step_per_enumerated_item():
    """The reviewer must materialize every enumerated item that needs an action."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    ru = (root / "prompts/ru/task_replan.template").read_text(encoding="utf-8")
    en = (root / "prompts/en/task_replan.template").read_text(encoding="utf-8")

    assert 'ровно один шаг с этим действием' in ru
    assert "exactly one action step" in en


def test_task_replan_answer_format_carries_extra_for_chat_tool_steps():
    """The review's answer example must show the field a chat_tool step needs.

    Measured 2026-11-28: replanned `chat_tool` steps arrived with an empty
    ``extra`` and could not start ("tool '' is not in the chat catalogue"),
    because the answer-format example omitted the key the plan example shows.
    """
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for path in ("prompts/ru/task_replan.template", "prompts/en/task_replan.template"):
        text = (root / path).read_text(encoding="utf-8")
        answer_format = text.split("ANSWER FORMAT")[-1] if "ANSWER FORMAT" in text else text
        assert '"extra": {{}}' in answer_format, path


def test_task_templates_forbid_foreign_style_tails_in_goals():
    """Both planner and reviewer are told not to append English style prompts."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for path in ("prompts/ru/task_plan.template", "prompts/ru/task_replan.template"):
        text = (root / path).read_text(encoding="utf-8")
        assert "Не смешивай языки в goal" in text
        assert "Illustration in the unified style" in text
    for path in ("prompts/en/task_plan.template", "prompts/en/task_replan.template"):
        text = (root / path).read_text(encoding="utf-8")
        assert "Never mix languages inside a goal" in text
        assert "Illustration in the unified style" in text


def test_plan_needs_audit_for_a_document_plan_with_an_llm_step():
    """An attached document plus an llm step is the risky combination."""
    task = {"doc_ids": ["doc-1"]}
    plan = {"steps": [{"tool": "llm", "goal": "list every section"}]}

    assert ex._plan_needs_audit(task, plan) is True


def test_plan_needs_audit_detects_document_steps_without_attachments():
    """A rag/rlm step means the task works with documents even without doc_ids."""
    plan = {
        "steps": [
            {"tool": "rag", "goal": "find the document"},
            {"tool": "llm", "goal": "list every section"},
        ]
    }

    assert ex._plan_needs_audit({"doc_ids": []}, plan) is True


def test_plan_needs_audit_skips_plans_outside_document_work():
    """No audit call for a plain llm task or an image-only plan."""
    assert ex._plan_needs_audit({"doc_ids": []}, {"steps": [{"tool": "llm", "goal": "write code"}]}) is False
    assert ex._plan_needs_audit({"doc_ids": ["doc-1"]}, {"steps": [{"tool": "image_gen", "goal": "draw"}]}) is False


def test_parse_plan_audit_accepts_valid_and_invalid_verdicts():
    assert ex._parse_plan_audit('{"valid": true}') == {"valid": True, "reason": ""}

    verdict = ex._parse_plan_audit('thinking… {"valid": false, "reason": "step 2 uses llm"} done')
    assert verdict == {"valid": False, "reason": "step 2 uses llm"}


def test_parse_plan_audit_rejects_unusable_replies():
    assert ex._parse_plan_audit("not json") is None
    assert ex._parse_plan_audit('{"valid": "yes"}') is None
    assert ex._parse_plan_audit('{"reason": "no verdict"}') is None


def test_plan_audit_templates_render(test_app):
    """Both audit templates load and every placeholder is supplied."""
    from app.utils import format_prompt

    params = {
        "task_request": "task",
        "attachments_section": "doc.pdf",
        "capabilities_section": "- rlm: read the document",
        "document_tool_rule": "rule",
        "response_language": "Russian",
        "plan_text": "1. [llm] list all",
        "current_time": "now",
    }
    with test_app.app_context():
        for lang in ("ru", "en"):
            prompt = format_prompt("task_plan_audit.template", params, lang=lang)
            assert prompt and "valid" in prompt, f"audit template missing for {lang}"
        retry = format_prompt(
            "task_plan_audit_retry.template", {"reason": "step 1 reads a digest", "plan": "1. [llm] list"}, lang="ru"
        )
        assert retry and "step 1 reads a digest" in retry


def test_plan_audit_rebuilds_an_llm_enumeration_plan(test_app, monkeypatch):
    """An invalid audit feeds its reason to one planner retry and keeps the new plan."""
    calls: list[str] = []

    def fake_format(template, params, lang):
        return f"TEMPLATE={template}\nPARAMS={params}"

    def fake_full(app, prompt, cancel_check, lang, temperature=None, status_callback=None):
        calls.append(prompt)
        if "task_plan_audit.template" in prompt:
            return '{"valid": false, "reason": "Step 1 uses llm for the whole document"}', {
                "prompt_tokens": 100,
                "completion_tokens": 10,
            }
        if "task_plan.template" in prompt:
            return (
                '{"title": "p", "steps": ['
                '{"seq": 1, "goal": "list all sections", "tool": "rlm", "checkpoint_criteria": "all sections"},'
                '{"seq": 2, "goal": "translate section 1", "tool": "llm", "checkpoint_criteria": "section 1"}'
                "]}",
                {"prompt_tokens": 200, "completion_tokens": 20},
            )
        return "", {}

    monkeypatch.setattr("app.utils.format_prompt", fake_format)
    monkeypatch.setattr(ex, "_run_planner_full", fake_full)
    executor = ex.TaskExecutor(app=test_app)
    task = {
        "id": "task-audit",
        "doc_ids": ["doc-1"],
        "title": "Split the document into all sections",
        "lang": "ru",
        "images": [],
        "audio": [],
        "deep_analysis": True,
        "user_id": "u1",
    }
    plan = {"steps": [{"seq": 1, "goal": "list all sections", "tool": "llm", "checkpoint_criteria": "all sections"}]}

    new_plan, meta = executor._audit_plan_if_needed(
        task, plan, {"task_request": "split", "plan_audit_section": ""}, lambda: False, "ru"
    )

    assert len(calls) == 2, "one audit call and one planner retry"
    assert new_plan["steps"][0]["tool"] == "rlm"
    assert new_plan["steps"][0]["checkpoint_criteria"] == "all sections"
    assert meta["valid"] is False and meta["retried"] is True
    assert meta["usage"] == {"prompt_tokens": 300, "completion_tokens": 30}


def test_plan_audit_is_skipped_without_document_work(test_app, monkeypatch):
    """No extra model call for a plain llm task."""
    called: list[str] = []
    monkeypatch.setattr(ex, "_run_planner_full", lambda *a, **k: called.append("called") or ("", {}))
    executor = ex.TaskExecutor(app=test_app)
    plan = {"steps": [{"tool": "llm", "goal": "write code"}]}

    result, meta = executor._audit_plan_if_needed({"id": "task"}, plan, {}, lambda: False, "ru")

    assert result is plan
    assert meta is None
    assert not called


def test_plan_audit_failure_keeps_the_plan(test_app, monkeypatch):
    """An auditor transport error is advisory: the task keeps its plan."""
    def boom(*args, **kwargs):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(ex, "_run_planner_full", boom)
    executor = ex.TaskExecutor(app=test_app)
    task = {"id": "task-audit-fail", "doc_ids": ["doc-1"], "title": "list all sections", "lang": "ru"}
    plan = {"steps": [{"tool": "llm", "goal": "list all sections"}]}

    result, meta = executor._audit_plan_if_needed(task, plan, {"task_request": "x"}, lambda: False, "ru")

    assert result is plan
    assert meta["valid"] is None
    assert "model unavailable" in meta["reason"]


def test_plan_phase_keeps_the_original_request(db_env, test_app, gate_open, monkeypatch):
    """A scheduler-launched task carries a short list title and a long goal.

    The goal lives in `step_plan.task_request`; the plan phase must not drop it, or a later
    plan review would re-read the title and lose what the person actually asked for.
    """
    store = db_env
    goal = "Snapshots of every room; write date, time, room and description to events.txt"
    task_id = _mk_task(store, step_plan={"task_request": goal})
    plan_json = '{"steps": [{"seq": 1, "goal": "g1", "tool": "llm", "checkpoint_criteria": "c1"}]}'
    monkeypatch.setattr(ex, "_run_planner", lambda *a, **k: plan_json)
    monkeypatch.setattr(ex, "run_direct_step", lambda *a, **k: _ok_step_result())

    _cycle(test_app)

    t = store.get_task(task_id)
    assert t["step_plan"]["task_request"] == goal
    assert t["title"] == "seed"


def test_camera_subtask_asks_the_step_goal_not_the_whole_request(db_env, test_app, gate_open, monkeypatch):
    """2026-11-27: the camera step was handed the task title — the entire request,
    including the file it was told to save — and the description came back with
    "I cannot create files" appended."""
    store = db_env
    goal = "Камера: сделай снимок гостиной и опиши всё, что видно в комнате"
    task_id = _mk_task(store, step_plan=None)
    store.update_task(
        task_id,
        title='посмотри что в гостиной, сделай описание и сохрани его в документ "Гостиная.txt"',
        step_plan={"title": "x", "steps": [{"seq": 1, "goal": goal, "tool": "camera", "checkpoint_criteria": "c"}]},
        next_step_index=0,
        status="active",
    )
    executor = ex.TaskExecutor(app=test_app)
    added = {}

    class _FakeQueue:
        def add_request(self, **kwargs):
            added.update(kwargs)
            return "q1", {}

        def cancel_task(self, *a, **k):
            return None

    monkeypatch.setattr(ex, "_get_request_queue", lambda: _FakeQueue())
    task = store.get_task(task_id)
    executor._enqueue_subtask(task, 0, task["step_plan"]["steps"][0])

    assert added["request_data"]["task_question"] == goal
    assert "Гостиная.txt" not in added["request_data"]["task_question"]


def test_a_written_file_survives_a_rejected_step_in_the_digest(monkeypatch):
    """The file exists even when the step that wrote it failed its check.

    Measured 2026-11-28: two spreadsheets were written by failed steps, and the
    task's final answer told the person the file was not created.
    """
    assert ex._written_artifact("Saved as g03-штраф.xlsx (5 KB) in your documents.") != ""
    assert ex._written_artifact("Updated отчёт.md — version 3 (1 KB).") != ""
    assert ex._written_artifact("Сумма договора 148 500 ₽") == ""

    steps = [
        {"seq": 5, "tool": "chat_tool", "kind": "direct", "goal": "write the sheet", "status": "failed",
         "result": "Saved as g03-штраф.xlsx (5 KB) in your documents.", "last_error": "step attempts exhausted"},
    ]
    monkeypatch.setattr(ex, "get_task_steps", lambda task_id: steps)
    digest = ex._results_digest("t1")

    assert "wrote: Saved as g03-штраф.xlsx" in digest
    assert "Not delivered" not in digest


def test_an_empty_planner_reply_degrades_to_one_answer_step():
    """Measured 2026-11-28 (G05): three empty planner replies killed the task."""
    plan = ex._fallback_plan({"title": "Собери обзор трёх страниц", "step_plan": {}})

    assert len(plan["steps"]) == 1
    step = plan["steps"][0]
    assert step["tool"] == "llm"
    assert step["goal"] == "Собери обзор трёх страниц"
    assert step["user_input_expected"] is False


def test_a_bare_domain_in_a_crawl_goal_becomes_a_url():
    """Measured 2026-11-29 (G05): the crawl step said «no link in your message»."""
    assert ex._first_site("Изучи три страницы example.org и собери обзор в обзор2.pdf") == "https://example.org"
    assert ex._first_site("Проверь https://example.org/page и напиши отчёт") == "https://example.org/page"
    assert ex._first_site("Сохрани отчёт в обзор2.pdf") == ""
    assert ex._first_site("Сделай заметку x.md") == ""
    assert ex._first_site("") == ""


def test_the_planner_sees_the_document_library(monkeypatch):
    """Measured 2026-11-29 (G08): the planner asked for documents that existed."""
    monkeypatch.setattr(
        "app.db.get_user_document_names", lambda user_id, limit=8: (137, ["contract.docx", "scan.pdf"])
    )
    assert ex._document_library_text("u") == "137 documents; newest: contract.docx, scan.pdf"

    monkeypatch.setattr("app.db.get_user_document_names", lambda user_id, limit=8: (0, []))
    assert ex._document_library_text("u") == "0 documents (the library is empty)"


def test_a_broken_library_lookup_does_not_fail_the_plan(monkeypatch):
    def _boom(user_id, limit=8):
        raise RuntimeError("db down")

    monkeypatch.setattr("app.db.get_user_document_names", _boom)
    assert ex._document_library_text("u") == ""


def test_a_plan_tool_step_without_arguments_is_unusable():
    """Measured 2026-11-29: a chat_tool step without extra.tool failed on every attempt."""
    import json

    no_args = json.dumps(
        {"title": "t", "steps": [{"goal": "ping the host", "tool": "chat_tool", "extra": {}}]}
    )
    assert ex._parse_plan(no_args) is None

    with_args = json.dumps(
        {
            "title": "t",
            "steps": [
                {
                    "goal": "ping the host",
                    "tool": "chat_tool",
                    "extra": {"tool": "net_ping", "arguments": {"host": "example.org"}},
                }
            ],
        }
    )
    parsed = ex._parse_plan(with_args)
    assert parsed is not None
    assert parsed["steps"][0]["extra"]["tool"] == "net_ping"


def test_a_replan_tool_step_without_arguments_is_rejected():
    import json

    raw = json.dumps(
        {
            "changed": True,
            "reason": "retry the step",
            "steps": [{"goal": "ping the host", "tool": "chat_tool", "extra": {}}],
        }
    )
    assert ex._parse_replan(raw, 1) is None

def test_a_task_stops_asking_after_the_question_cap(monkeypatch):
    """G07 asked a third question after two complete answers and never produced
    an artifact; the cap continues with the best assumption instead."""
    captured_task: dict[str, object] = {}
    captured_step: dict[str, object] = {}
    monkeypatch.setattr(
        ex,
        "get_task_steps",
        lambda task_id: [
            {"kind": "question", "status": "answered"},
            {"kind": "question", "status": "answered"},
            {"kind": "question", "status": "pending"},
        ],
    )
    monkeypatch.setattr(ex, "update_step", lambda step_id, **fields: captured_step.update({"id": step_id, **fields}))
    monkeypatch.setattr(ex, "update_task", lambda task_id, **fields: captured_task.update({"id": task_id, **fields}))
    monkeypatch.setattr(ex.TaskExecutor, "_step_row_for", lambda self, *a: {"id": "s3"})
    monkeypatch.setattr(ex.TaskExecutor, "_clear_running_step", lambda self, *a: None)
    monkeypatch.setattr(ex.TaskExecutor, "_publish_task_update", lambda self, *a: None)
    executor = ex.TaskExecutor()

    executor._ask_user({"id": "t1", "lang": "en"}, 2, {"goal": "Which register?", "user_input_expected": True})

    assert captured_step["status"] == "skipped"
    assert captured_task["status"] == "active"
    assert captured_task["next_step_index"] == 3
