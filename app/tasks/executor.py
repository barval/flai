# app/tasks/executor.py
"""TaskExecutor — one global daemon thread owning the Tasks lifecycle (v12.6).

Per cycle (spec §2/§3): select task → gate check → run steps → handle aborts
/ clarifications / budget → terminal states. Selection order: (1) the task
with the newest unprocessed ``user_input`` answer (resume-preempted — the
previously running task returns to queued with its in-flight step aborted as
``preempted``), (2) the task currently in progress (active/frozen/awaiting),
(3) queued tasks by ``task_class`` asc, then ``created_at`` asc.

Store/gate/runner collaborators are imported into this module's namespace so
tests can patch them at a single seam (see tests/test_tasks_executor.py);
the SQL helpers the store module does not expose yet live here as public
functions.

The executor does NOT hold ``_gpu_lock`` for whole steps ("chat never waits"):
VRAM is handled by the llama.cpp client's internal ``ensure_vram_for`` path
(same as queue.py workers), and chat/step GPU contention is resolved by the
mid-step abort mechanism (chat activity raises ``task:step_cancel`` flags;
see ``_mark_chat_activity`` in ``app/queue.py``).

Mid-step abort (chat preemption): while a direct step runs, the executor
publishes ``task:running_step:<task_id>`` = step_id and adds the task id to
the Redis SET ``task:active_running_steps``; both are cleared when the step
ends or the task reaches a terminal state. The chat-activity hook in
``app/queue.py:_mark_chat_activity`` turns each of those pointers into a
``task:step_cancel:<step_id>`` flag (TTL 3600 s), which the runner polls
between stream chunks and raises as ``StepAborted``. The executor deletes
the flag after processing it (consumer-clears rule) and before every re-run.

Server restart: on executor start every step row left in status 'running'
by a dead process is marked ``interrupted``/``restart`` (fresh attempt on
resume) and the pointer SET is rebuilt from scratch.

Known limitation (Task 8 completes it): ``subtask`` steps (rlm / image_gen /
image_edit / video_gen) are enqueued through the existing request queue with
the ``task_step_subtask`` tag and marked ``subtask_queued``; the step loop
then breaks for the cycle. Completion polling, deferred-subtask handling and
the slow-worker gate guard land with Task 8.
"""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import os
import re
import threading
import time
from datetime import UTC, datetime
from typing import Any, cast

from app.app_types import FlaiApp
from app.database import get_db
from app.llamacpp_client import _tr
from app.model_config import get_model_config
from app.tasks.artifacts import describe_image_artifact, get_inspector
from app.tasks.audio_transcribe import ABORT_REASON as ATTACHMENT_TRANSCRIPT_REASON
from app.tasks.continuity import parse_bible, render_sheet, select_cards
from app.tasks.gate import is_gate_open
from app.tasks.runner import (
    StepAborted,
    recall_slm_facts,
    run_checkpoint,
    run_direct_step,
    run_media_checkpoint,
    wait_for_documents_indexed,
)
from app.tasks.store import add_step, get_step, get_task, update_step, update_task
from app.tool_registry import media_tools, subtask_tools, subtask_types
from app.utils import N_, get_current_time_in_timezone

logger = logging.getLogger(__name__)

# ── Config fallbacks (real values are read from app.config at runtime) ──
TASK_POLL_INTERVAL_S = 1.0
TASK_TOTAL_BUDGET_S = 86400
TASK_STEP_MAX_ATTEMPTS = 3
TASK_STEP_REDO_MAX = 1
# A task may ask for clarification, but not without end: measured 2026-12-07
# (G07), the planner asked a third question after two complete answers and
# produced no artifact for 20 minutes. A safety bound, not a tunable.
TASK_MAX_QUESTIONS = 2
TASK_QUIET_PERIOD_S = 15
TASK_CONTINUITY_MAX_CHARS = 2000

# Test-visible seed for an expired budget (tests/test_tasks_executor.py).
_BUDGET_CFG_FALLBACK = {"TASK_TOTAL_BUDGET_S": TASK_TOTAL_BUDGET_S}

CANCEL_KEY_PREFIX = "task:step_cancel:"
RUNNING_STEP_KEY_PREFIX = "task:running_step:"
RUNNING_STEPS_SET = "task:active_running_steps"
DEFERRED_SUBTASKS_KEY = "task:deferred_subtasks"
# Safety TTL on step-cancel flags so a lost consumer cannot leak a flag.
CANCEL_FLAG_TTL_S = 3600

# Direct tools run in-process (runner); everything else goes through the queue.
# All three tables are derived from the capability manifest, so a capability
# cannot appear in one and be missing from another.
_SUBTASK_TOOLS = subtask_tools()
# Subtask tools that are supposed to leave a file behind. A step of any OTHER
# type has no candidate list by design, so "nothing was produced" must never be
# reported to it as a failed image.
_MEDIA_TOOLS = media_tools()
# Queue task_type per subtask tool (Task 8 refines the exact payloads).
_SUBTASK_TYPE = subtask_types()

# Localized user-facing fallbacks (⚠️ prefix per the project error rule).
_MSG_PLAN_TEMPLATE_UNAVAILABLE = "Task could not be planned: the plan template is unavailable."
_MSG_UNKNOWN_PLANNED_TOOL = (
    "The task was stopped: the plan named «{tool}», a tool this assistant does not have. "
    "It cannot be continued with that name — restate the request if you still need this done."
)
_UNKNOWN_CHAT_TOOL_MARKER = "is not in the chat catalogue"
_MSG_NO_EDIT_SOURCE = N_(
    "The step has no image to edit: no image is attached and no earlier step produced one."
)
# A step bound to a producer step (``source_step``) whose artifact never
# materialized: the step is SKIPPED, not failed — the plan asked for the image
# of THAT step, and neither an edit nor a video may quietly fall back to
# something else (a video step quietly became text-to-video).
_MSG_SKIP_EDIT_NO_SOURCE = N_("Skipped: step {source} produced no image to edit.")
_MSG_SKIP_VIDEO_NO_SOURCE = N_("Skipped: step {source} produced no image to animate.")
# Real token usage of the last planner call (module-level: the single
# executor thread is the only planner caller; the plan phase reads it for
# the plan message's chat-style header).
_LAST_PLANNER_USAGE: dict[str, int] = {}
_FALLBACK_NO_FINAL = "The final answer could not be generated; please check the step results above."
_PARTIAL_RESULT_NOTICE = (
    "Part of the work was not completed: {count} step(s) failed. The answer below is built "
    "from what was available."
)
_MSG_QUESTION_LIMIT = N_(
    "The task stopped asking for clarification and continued with its best assumption."
)
_FALLBACK_BUDGET_NO_SUMMARY = "Execution budget exhausted; the summary could not be generated."

# Visual continuity sheet (spec §3): the inline corrective notes appended to
# the extraction prompt for ONE retry (invalid JSON / over-budget sheet).
_CONTINUITY_VALID_RETRY_NOTE = (
    "The previous answer was not a valid visual-bible sheet. Reply with the required compact JSON object only."
)
_CONTINUITY_COMPACT_RETRY_NOTE = (
    "The visual continuity sheet exceeded the character budget. Make it more compact: shorter look fragments, "
    "fewer aliases."
)
# Spec §3 give-up flag semantics live in the DB column ``visual_bible_attempted``.


def _merge_usage(total: Any, current: Any) -> dict[str, int] | None:
    """Sum two token-usage dicts (``None`` when both are empty)."""
    t = total if isinstance(total, dict) else {}
    c = current if isinstance(current, dict) else {}
    if not t and not c:
        return None
    return {
        "prompt_tokens": int(t.get("prompt_tokens") or 0) + int(c.get("prompt_tokens") or 0),
        "completion_tokens": int(t.get("completion_tokens") or 0) + int(c.get("completion_tokens") or 0),
    }


def _candidate_key(candidate: dict) -> tuple[int, int, int, int, int]:
    """Rank one candidate (higher is better; an accepted one outranks a rejected one).

    Verdict comes first: when a polish edit of an already-accepted image is
    rejected, the original accepted artifact must not lose to the rejected one
    merely because the latter is later. Among rejected candidates the previous
    score/severity rules apply.
    """
    accepted = int(bool(candidate.get("verdict")))
    score = candidate.get("score")
    numeric = int(score) if isinstance(score, (int, float)) else -1
    mismatches = candidate.get("mismatches") or []
    critical = sum(1 for m in mismatches if isinstance(m, dict) and str(m.get("severity")).lower() == "critical")
    minor = sum(1 for m in mismatches if isinstance(m, dict) and str(m.get("severity")).lower() == "minor")
    return (accepted, numeric, -critical, -minor, int(candidate.get("attempt") or 0))


# A style mismatch is a global defect: a polish edit must change the style, so
# the old style cannot sit in the edit's «preserve» list.
_POLISH_STYLE_TERMS = (
    "style",
    "watercolor",
    "watercolour",
    "illustration",
    "photoreal",
    "painting",
    "drawing",
    "cartoon",
    "3d",
    "render",
    "стил",
    "акварел",
    "иллюстрац",
    "рисун",
    "фотореал",
    "рендер",
    "объемн",
    "объёмн",
)


def _minor_mismatches(checkpoint: dict) -> list[dict]:
    """The verifier's minor mismatches (style, lighting, small details)."""
    return [
        m for m in (checkpoint.get("mismatches") or [])
        if isinstance(m, dict) and str(m.get("severity") or "").lower() == "minor"
    ]


def _polish_note(checkpoint: dict, lang: str = "ru") -> str:
    """Localized instruction for the one corrective edit after an accepted image.

    The note is shown in the step's verification log and sent to the edit
    prompt, so it must be in the task language — the verifier's ``expected`` /
    ``seen`` fields already are.
    """
    details = []
    for mismatch in _minor_mismatches(checkpoint)[:8]:
        expected = str(mismatch.get("expected") or "").strip()
        seen = str(mismatch.get("seen") or "").strip()
        if not (expected or seen):
            continue
        bits = []
        if expected:
            bits.append(_tr("Expected: «{value}»", lang=lang, value=expected))
        if seen:
            bits.append(_tr("Seen: «{value}»", lang=lang, value=seen))
        if bits:
            details.append(", ".join(bits))
    if details:
        return _tr("Minor defects: {details}", lang=lang, details="; ".join(details))
    explanation = str(checkpoint.get("explanation") or "").strip()
    if explanation:
        return _tr("Minor defects: {details}", lang=lang, details=explanation)
    return _tr("Minor style or detail drift", lang=lang)


def _is_style_polish(checkpoint: dict) -> bool:
    """Does the minor mismatch concern the style (rather than a small detail)?"""
    text = " ".join(
        str(mismatch.get(field) or "")
        for mismatch in _minor_mismatches(checkpoint)
        for field in ("entity", "expected", "seen")
    ).lower()
    return any(term in text for term in _POLISH_STYLE_TERMS)


def _clean_step_result(text: str) -> str:
    """Step result text without leaked tool-call markup (RLM final(answer="…"))."""
    if "<tool_call" not in text.lower() and "<function=" not in text.lower():
        return text
    from modules.rlm import strip_leaked_tool_text

    return strip_leaked_tool_text(text) or text


def _artifact_result_text(result_text: str, media: dict) -> tuple[str, str]:
    """Split a media step's body into the visible text and the verifier input.

    The bare artifact file name is metadata for the verifier only. It is not
    part of the user-facing body: the image card already identifies the file,
    and a rejected polish attempt must never leave its own file name in the
    step when the accepted generation is the artifact kept in ``extra.media``.
    """
    if not media.get("file_path"):
        return result_text, result_text
    artifact_name = str(media.get("file_name") or media["file_path"])
    return result_text, result_text + "\n" + artifact_name


_FOREIGN_TAIL_FILE_RE = re.compile(
    r"\.(?:png|jpe?g|webp|gif|bmp|tiff?|svg|mp4|mov|avi|mkv|webm|pdf|txt|md|json|ya?ml|csv|xlsx?|docx?|pptx?|zip|py|js|css|html?)\b",
    re.IGNORECASE,
)


def _strip_foreign_prefix(text: str, lang: str) -> str:
    """Drop a leading foreign-language instruction from a media goal.

    The plan reviewer sometimes opens a Russian scene goal with an English
    action phrase such as "Generate illustration for scene 1: ...". Only the
    segment before the first colon is removed, and only when it is foreign
    (three or more words), the rest of the line is in the target language, and
    the head is not a URL, a path or an address. A native Russian scene label
    before the colon, and a wholly foreign goal, are left untouched.
    """
    if lang not in ("ru", "en"):
        return text
    match = re.match(r"^([^\n:]{1,120}):[ \t]*", text)
    if not match:
        return text
    head = match.group(1).strip()
    rest = text[match.end() :].lstrip()
    if not rest:
        return text
    if any(marker in head for marker in ("://", "www.", "/", "\\", "@")):
        return text
    if lang == "ru":
        foreign, target = re.compile(r"[A-Za-z]"), re.compile(r"[\u0400-\u04FF]")
        foreign_words = re.compile(r"[A-Za-z]{2,}")
    else:
        foreign, target = re.compile(r"[\u0400-\u04FF]"), re.compile(r"[A-Za-z]")
        foreign_words = re.compile(r"[А-Яа-яЁё]{2,}")
    if not foreign.search(head) or target.search(head):
        return text
    if len(foreign_words.findall(head)) < 3:
        return text
    if not target.search(rest):
        return text
    return rest


def _strip_foreign_style_tail(text: str, lang: str) -> str:
    """Remove a trailing foreign-language style paragraph from a media goal.

    The planner sometimes appends an English image-prompt sentence to a Russian
    scene goal (and the reverse in an English profile). The style is already
    applied by the image pipeline, so the paragraph is redundant. Only a
    standalone trailing paragraph is removed; URLs, paths, file names and
    mixed-language lines are preserved. A leading foreign instruction before
    the scene is removed by ``_strip_foreign_prefix``.
    """
    if lang not in ("ru", "en"):
        return text
    text = _strip_foreign_prefix(text, lang)
    target = re.compile(r"[\u0400-\u04FF]") if lang == "ru" else re.compile(r"[A-Za-z]")
    foreign = re.compile(r"[A-Za-z]") if lang == "ru" else re.compile(r"[\u0400-\u04FF]")
    foreign_words = re.compile(r"[A-Za-z]{2,}") if lang == "ru" else re.compile(r"[А-Яа-яЁё]{2,}")
    paragraphs = re.split(r"\n\s*\n", text.strip())
    removed = False
    while paragraphs:
        last = paragraphs[-1].strip()
        if not last:
            paragraphs.pop()
            continue
        if target.search(last) or not foreign.search(last):
            break
        if "://" in last or "www." in last.lower() or "/" in last or "\\" in last:
            break
        if _FOREIGN_TAIL_FILE_RE.search(last):
            break
        if len(foreign_words.findall(last)) < 4:
            break
        paragraphs.pop()
        removed = True
    if not removed:
        return text
    cleaned = "\n\n".join(p.strip() for p in paragraphs if p.strip()).strip()
    return cleaned or text


def _sanitize_media_plan_goals(plan: dict, lang: str) -> dict:
    """Strip foreign style tails from image/video goals in a plan (in place).

    Only media goals are touched: crawl/search/rag goals can legitimately name
    URLs, and an llm goal is ordinary answer text. File names, paths and mixed
    lines inside a media goal are protected by ``_strip_foreign_style_tail``.
    """
    if lang not in ("ru", "en"):
        return plan
    for step in plan.get("steps") or []:
        if not isinstance(step, dict):
            continue
        if str(step.get("tool") or "") not in ("image_gen", "image_edit", "video_gen"):
            continue
        goal = str(step.get("goal") or "")
        cleaned = _strip_foreign_style_tail(goal, lang)
        if cleaned != goal:
            step["goal"] = cleaned
    return plan


def _bible_has_content(bible: Any) -> bool:
    """Is the continuity sheet populated with anything renderable?"""
    return isinstance(bible, dict) and any(
        bible.get(key) for key in ("style", "characters", "places", "props")
    )


def _continuity_clause(bible: dict, goal: str, criteria: Any = "") -> str:
    """The TRANSIENT verifier clause built from the sheet (spec §5).

    Returns the criteria text with the clause appended (or the bare clause
    when the criteria are empty). Only the cards the step actually names are
    carried — a clause for a sheet with nothing matching is empty.
    """
    lines = []
    if str(bible.get("style") or "").strip() and bible.get("style_lock", True):
        lines.append(f"Style: {bible['style'].strip()}")
    for card in select_cards(bible, str(goal or ""), str(criteria or "")):
        card_id = str(card.get("id") or "")
        lines.append(f"{card_id[:1].upper() + card_id[1:]}: {card.get('look', '')}")
    if not lines:
        return str(criteria or "")
    clause = (
        "Continuity: the image must match the task's visual sheet — identical appearance across all images of this "
        "task: " + "; ".join(lines)
    )
    base = str(criteria or "").strip()
    return f"{base}; {clause}" if base else clause


def _continuity_extraction_call(app, row, digest, cancel_check, lang, task_request, plan_text):
    """Test seam: the runner's continuity core (direct, in-process, no GPU lock)."""
    from app.tasks.runner import _run_continuity_step

    return _run_continuity_step(app, row, digest, cancel_check, lang, task_request, plan_text)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def audio_context_block(task: dict) -> str:
    """Request-phase audio transcripts of a task as a prompt block.

    Chat parity (v12.6): a voice message or an audio file attached to the task
    request is transcribed into text that the planner and every step read as
    the user's own words — the transcript is CONTEXT (like an image
    description), never a Documents-panel document. Answer-phase transcripts
    belong to their answer step and are appended there by the transcription
    thread (``app/tasks/audio_transcribe.py``), so they are skipped here.
    """
    parts = []
    for entry in task.get("audio") or []:
        if not isinstance(entry, dict) or str(entry.get("phase") or "") == "answer":
            continue
        text = str(entry.get("transcript") or "").strip()
        if not text:
            continue
        parts.append(f"[Audio transcript ({entry.get('file_name') or ''})]\n{text}")
    return "\n\n".join(parts)


def _request_text(task: dict) -> str:
    """The user's original request plus any transcribed audio (single source
    for the planner, every step prompt and the final summary)."""
    plan = task.get("step_plan") or {}
    if isinstance(plan, dict):
        base = str(plan.get("task_request") or task.get("title") or "")
    else:
        base = str(task.get("title") or "")
    block = audio_context_block(task)
    return f"{base}\n\n{block}" if block else base


_URL_RE = re.compile(r"https?://\S+")


def _first_url(text: str) -> str:
    """First http(s) URL in free text, or "" (same shape as queue's extractor)."""
    match = _URL_RE.search(text or "")
    return match.group(0).rstrip(".,;:!?»)]}") if match else ""


# A bare domain in a task goal: the planner keeps the user's wording ("study
# example.org"), and the crawl handler used to see only http(s) URLs, so the
# step failed with the chat sentence "no link in your message" (measured
# 2026-11-29, G05). The pattern is ASCII-only, which is what keeps a non-Latin
# file name from looking like a site.
_SITE_RE = re.compile(r"(?<![\w@])((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})(?![\w])", re.IGNORECASE)
_FILE_SUFFIXES = frozenset(
    {
        "pdf", "doc", "docx", "txt", "md", "csv", "json", "svg", "xlsx", "xls",
        "png", "jpg", "jpeg", "gif", "webp", "mp3", "wav", "mp4", "avi", "zip",
        "epub", "fb2", "html", "htm", "xml", "yaml", "yml", "toml", "log",
    }
)


def _first_site(text: str) -> str:
    """An http(s) URL, or a bare domain normalized to one; "" when there is none."""
    url = _first_url(text)
    if url:
        return url
    for match in _SITE_RE.finditer(text or ""):
        host = match.group(1).rstrip(".").lower()
        if host.rsplit(".", 1)[-1] in _FILE_SUFFIXES:
            continue
        return f"https://{host}"
    return ""


def _strip_data_url(value: str) -> str:
    """Raw base64 payload of a ``data:`` URL (the edit pipeline wants the bytes
    only); a plain base64 string is returned unchanged."""
    return value.split(",", 1)[1] if value.startswith("data:") and "," in value else value


def _clear_invalid_source_bindings(steps: list[dict]) -> None:
    """Drop a ``source_step`` that no longer points behind its own step.

    A plan rewrite renumbers positions; a binding that was valid before the
    renumber (the reviewer numbered a step 6 and bound it to 5) can end up equal
    to its own seq, and a step reading itself finds no earlier result.
    """
    for step in steps:
        source = step.get("source_step")
        if source is not None and not (1 <= int(source) < int(step.get("seq") or 0)):
            step["source_step"] = None


def _valid_source_step(value: Any, own_seq: int) -> int | None:
    """Validate a plan step's ``source_step`` field (producer step seq).

    Accepts an int or a digit string in ``1 <= v < own_seq``; anything else
    (bool, float, out-of-range, non-numeric) is None — an invalid binding must
    not poison the step (the media branch then falls back to the latest prior
    artifact or to no-source behaviour).
    """
    if isinstance(value, bool):
        return None
    try:
        seq = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if seq < 1 or seq >= own_seq:
        return None
    return seq


def images_named_in_goal(images: list[dict[str, Any]], goal: str) -> list[dict[str, Any]]:
    """The images whose file name the step goal mentions (case-insensitive).

    One step per image: the planner writes that image's file name into the step
    goal (the camera «one step per room» pattern) and the step must work on THAT
    image, not on every attachment of the task. The name reaches the goal through
    an LLM, so the match ignores case and demands whole-word boundaries
    (``1.png`` must not match inside ``11.png``). An empty result means the goal
    named no attached file — a single step covering the whole set — and the
    caller then keeps them all. Used by the vision sub-task (the queue handler
    reads only the named image) and by the `image_edit` step (it edits the named
    source instead of the first attachment).
    """
    if not goal:
        return []
    named = []
    for part in images:
        name = str(part.get("name") or "")
        if name and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", goal, re.IGNORECASE):
            named.append(part)
    return named


# ── Executor-owned SQL (the store module does not expose these yet) ─────


def get_task_steps(task_id: str) -> list[dict]:
    """All step rows of a task, ordered by seq."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT * FROM task_steps WHERE task_id = %s ORDER BY seq ASC", (task_id,))
        return [dict(r) for r in c.fetchall()]


def get_queued_task() -> dict | None:
    """Next queued task: lowest task_class first, then FIFO by created_at."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT * FROM tasks WHERE status = 'queued' ORDER BY task_class ASC, created_at ASC LIMIT 1")
        row = c.fetchone()
        return dict(row) if row else None


def get_queued_task_positions() -> dict[str, int]:
    """1-based queue position per queued task, in ``get_queued_task()``'s order.

    The Tasks list shows the number the executor will honour (the queue is
    global, not per user) as an hourglass badge on every ``queued`` row.
    """
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            """
            SELECT id, ROW_NUMBER() OVER (ORDER BY task_class ASC, created_at ASC) AS pos
            FROM tasks WHERE status = 'queued'
            """
        )
        return {str(r["id"]): int(r["pos"]) for r in c.fetchall()}


def get_in_progress_tasks() -> list[dict]:
    """Tasks currently holding or having released the slot (active/frozen/awaiting)."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT * FROM tasks WHERE status IN ('active','frozen','awaiting_user') ORDER BY created_at ASC")
        return [dict(r) for r in c.fetchall()]


def get_tasks_by_status(status: str) -> list[dict]:
    """All tasks in one status, oldest first."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT * FROM tasks WHERE status = %s ORDER BY created_at ASC", (status,))
        return [dict(r) for r in c.fetchall()]


def get_running_step(task_id: str) -> dict | None:
    """The in-flight (running) step row of a task, if any."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT * FROM task_steps WHERE task_id = %s AND status = 'running' ORDER BY seq DESC LIMIT 1",
            (task_id,),
        )
        row = c.fetchone()
        return dict(row) if row else None


def get_in_flight_subtask(task_id: str) -> dict | None:
    """The queued/running media subtask row of a task, if any.

    A media step hands its work to the request queue and then waits for the
    result. That work is the task's own GPU/queue activity: the scheduler gate
    must not read it as chat preemption and freeze the task while it runs.
    """
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT * FROM task_steps WHERE task_id = %s "
            "AND status IN ('subtask_queued', 'subtask_running') ORDER BY seq DESC LIMIT 1",
            (task_id,),
        )
        row = c.fetchone()
        return dict(row) if row else None


def get_all_running_steps() -> list[dict]:
    """Every step row a dead process left in flight (restart-marker sweep).

    ``subtask_queued``/``subtask_running`` count as in flight: the queue request
    died with the worker, so without this marker the step would sit until the
    poll budget expired it («Result of subtask expired while task was paused»)
    instead of re-running on resume.
    """
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT * FROM task_steps WHERE status IN ('running', 'subtask_queued', 'subtask_running') ORDER BY seq ASC"
        )
        return [dict(r) for r in c.fetchall()]


def get_unprocessed_user_input() -> dict | None:
    """Newest unprocessed user_input step on an awaiting_user task (resume seam)."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute(
            "SELECT ui.* FROM task_steps ui "
            "JOIN tasks t ON t.id = ui.task_id "
            "WHERE ui.kind = 'user_input' AND ui.status = 'pending' "
            "AND t.status = 'awaiting_user' "
            "ORDER BY ui.seq DESC LIMIT 1"
        )
        row = c.fetchone()
        return dict(row) if row else None


def append_deep_analysis_step(task_id: str, lang: str = "ru") -> None:
    """Append a 🔬 deep-analysis (``rlm``) step to a plan that lacks one (v12.6).

    The planner only sees the toggle at plan time; when the user switches the
    toggle ON while answering a clarifying question, the plan already exists
    and the planner cannot amend it — this appends an ``rlm`` step whose
    question is the task request, so the attached documents receive the deep
    analysis the toggle promises (idempotent: a plan that already contains an
    ``rlm`` step is left untouched).
    """
    task = get_task(task_id)
    if not task:
        return
    plan = task.get("step_plan") or {}
    steps = list(plan.get("steps") or []) if isinstance(plan, dict) else list(plan or [])
    if any(isinstance(s, dict) and str(s.get("tool") or "") == "rlm" for s in steps):
        return
    from flask_babel import force_locale
    from flask_babel import gettext as _

    with force_locale(lang):
        criteria = _("the analysis contains the concrete data from the documents that answers the request")
    goal = (
        str(plan.get("task_request") or task.get("title") or "")
        if isinstance(plan, dict)
        else str(task.get("title") or "")
    )
    seq = len(steps) + 1
    steps.append(
        {
            "seq": seq,
            "goal": goal,
            "tool": "rlm",
            "checkpoint_criteria": criteria,
            "user_input_expected": False,
        }
    )
    merged_plan = {**plan, "steps": steps} if isinstance(plan, dict) else {"steps": steps}
    update_task(task_id, step_plan=merged_plan)
    logger.info(f"task {task_id}: appended rlm step (seq {seq}) — deep-analysis toggle ON at answer time")


def add_user_input_step(task_id: str, question_seq: int, answer: str) -> str:
    """API seam: store the user's answer to the question step at ``question_seq``.

    The answer becomes a ``user_input`` step linked to the question row via
    ``parent_step_id``; it stays ``pending`` until the executor consumes it.
    """
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT COALESCE(MAX(seq), 0) AS mx FROM task_steps WHERE task_id = %s", (task_id,))
        max_seq = int(c.fetchone()["mx"] or 0)
        c.execute(
            "SELECT id FROM task_steps WHERE task_id = %s AND seq = %s LIMIT 1",
            (task_id, question_seq),
        )
        qrow = c.fetchone()
    parent_id = qrow["id"] if qrow else None
    step_id = add_step(task_id=task_id, seq=max_seq + 1, kind="user_input", parent_step_id=parent_id)
    update_step(step_id, result=answer, started_at=_now_iso())
    return str(step_id)


def add_final_step(task_id: str, result_text: str, status: str = "passed", meta: dict[str, Any] | None = None) -> str:
    """Append the closing ``final`` step row (answer, error note or summary).

    Idempotent: a task may carry at most one ``final`` step — when one already
    exists it is updated in place instead of being duplicated. ``meta`` (model
    name + real token usage) goes into the row's extra for the chat-style
    header.
    """
    extra = dict(meta or {})
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT COALESCE(MAX(seq), 0) AS mx FROM task_steps WHERE task_id = %s", (task_id,))
        max_seq = int(c.fetchone()["mx"] or 0)
        c.execute(
            "SELECT id FROM task_steps WHERE task_id = %s AND kind = 'final' ORDER BY seq ASC LIMIT 1",
            (task_id,),
        )
        existing = c.fetchone()
    if existing:
        update_step(
            existing["id"],
            result=result_text,
            status=status,
            finished_at=_now_iso(),
            extra=extra,
            exec_seconds=float(extra.get("exec_seconds") or 0.0),
        )
        return str(existing["id"])
    step_id = add_step(task_id=task_id, seq=max_seq + 1, kind="final")
    update_step(
        step_id,
        result=result_text,
        status=status,
        finished_at=_now_iso(),
        extra=extra,
        exec_seconds=float(extra.get("exec_seconds") or 0.0),
    )
    return step_id


# ── Runtime-support helpers ─────────────────────────────────────────────


def _get_request_queue():
    """The running app's RedisRequestQueue.

    ``current_app`` inside request contexts; the executor singleton's app in
    the executor thread (which runs without an app context).
    """
    try:
        from flask import current_app

        return cast(FlaiApp, current_app).request_queue
    except RuntimeError:
        with _executor_lock:
            executor = _EXECUTOR
        app = executor.app if executor is not None else None
        if app is None:
            raise
        return app.request_queue


def _gpu_busy() -> bool:
    """ResourceManager.is_gpu_busy(); failure counts as busy (never run over chat)."""
    try:
        from app.resource_manager import get_resource_manager

        return bool(get_resource_manager().is_gpu_busy())
    except Exception:
        logger.exception("is_gpu_busy check failed — treating the GPU as busy")
        return True


def _queues_empty() -> bool:
    """All four request queues empty (fast / slow / background / crawl)."""
    q = _get_request_queue()
    return all(
        q._ready_len(key) == 0 for key in (q.queue_key, q.slow_queue_key, q.background_queue_key, q.crawl_queue_key)
    )


def _context_with_skills(digest: str, skills, lang: str) -> str:
    """Put the task's skills ahead of the running context.

    Ahead, not behind: a step that reads its instructions after the previous results
    tends to treat them as an answer already given. Media steps pass ``skills=None``:
    a diffusion prompt is not the place for "Run one web_search", and the block would
    also push the source fragment out of the media budget.
    """
    block = _task_skills_block(skills or (), lang)
    if not block:
        return digest
    return f"{block}\n\n{digest}" if digest else block


def _skills_catalog(lang: str = "ru") -> str:
    """The installed, enabled skills as name + one line, for the planner.

    The same availability filter as the chat prompt: a skill whose tools are all absent
    cannot run, so naming it in a plan would send the step nowhere.
    """
    try:
        from app.skills import catalog
        from app.tools import get_tool_definitions

        try:
            available = {item["function"]["name"] for item in get_tool_definitions(lang)}
        except Exception:  # noqa: BLE001 - no catalogue means no filtering
            available = None
        return catalog(lang, available=available)
    except Exception:  # noqa: BLE001 - no catalog is a normal state
        return ""


def _task_skills_block(names, lang: str = "ru") -> str:
    """The bodies of the skills the planner chose, as instructions for every step.

    A skill is a set of instructions, not a tool: the chat loads it into the system
    prompt for the turn, and a task gets the same treatment so a scheduled report can
    be told *how* to be written. A name that no longer resolves (disabled, or removed
    between planning and running) is skipped rather than failing the step.
    """
    if not names:
        return ""
    try:
        from app.skills import activate
    except Exception:  # noqa: BLE001 - a broken skills folder costs the task its hints only
        return ""
    bodies = []
    for name in names:
        try:
            body = activate(str(name), lang)
        except Exception:  # noqa: BLE001
            body = None
        if body:
            bodies.append(body)
    if not bodies:
        return ""
    return "# SKILLS\n\n" + "\n\n".join(bodies)


def _chat_tool_signatures(lang: str, app: FlaiApp | None = None) -> list[str]:
    """``name(required, optional?)`` for every tool a ``chat_tool`` step may use.

    The planner used to receive bare names and invented the arguments with them:
    measured 2026-11-28, ``net_ping`` was called with ``{"domain": …}`` (the tool
    takes ``host``) and a second step carried no ``extra`` at all. The parameter
    names come from the same definitions the chat hands the model.
    """
    from app.tools import get_tool_definitions

    if app is not None:
        with app.app_context():
            definitions = get_tool_definitions(lang)
    else:
        definitions = get_tool_definitions(lang)
    signatures: list[str] = []
    for item in definitions:
        function = item.get("function") or {}
        name = str(function.get("name") or "")
        # The task path gets its skills from the plan, so the loader is not offered
        # to a step (the runner's gate refuses it too).
        if not name or name == "activate_skill":
            continue
        schema = function.get("parameters") or {}
        required = {str(key) for key in (schema.get("required") or [])}
        parts = [f"{key}" if key in required else f"{key}?" for key in (schema.get("properties") or {})]
        signatures.append(f"{name}({', '.join(parts)})")
    return sorted(signatures)


def _capabilities_section(
    deep_analysis: bool = False,
    camera_rooms: list[str] | None = None,
    has_images: bool = False,
    lang: str = "ru",
    app: FlaiApp | None = None,
) -> str:
    """Render the capabilities registry for the planner prompt.

    ``camera_rooms`` (the user's accessible camera rooms, when known) appends
    the exact room names so the planner can emit one camera step per room —
    answering "which room…" questions needs the concrete room list. ``vision``
    is advertised ONLY when images are attached to the task, so the planner
    never invents an image-analysis step without attachments.

    ``deep_analysis`` controls which document tool is offered: when the 🔬
    toggle is ON the planner sees only ``rlm`` (the multi-step deep analysis)
    and ``rag`` (simple document search) is hidden — the user chose deep
    analysis over the documents. When the toggle is OFF ``rag`` is advertised
    and ``rlm`` is hidden.

    ``lang`` localizes the registry fields (they are ``N_`` msgids): the
    English block inside an otherwise Russian planner prompt pulled the model
    into answering the WHOLE plan in English (live defect: a Russian task got
    a plan with English goals, which then became the query of every media
    step). Outside an app context (unit tests) gettext cannot translate and
    the English msgids come back unchanged.
    """
    from flask_babel import force_locale
    from flask_babel import gettext as _

    from app.tasks.tools import get_capabilities

    lines = []
    with force_locale(lang):
        for cap in get_capabilities():
            if cap["id"] == "vision" and not has_images:
                continue
            if cap["id"] == "rag" and deep_analysis:
                continue  # deep-analysis ON → hide RAG, the planner must use rlm
            if cap["id"] == "rlm" and not deep_analysis:
                continue  # deep-analysis OFF → hide rlm
            if cap["id"] == "continuity":
                continue  # internal guard mechanism — never a planner step
            lines.append(
                f"- {cap['id']} ({_(cap['label'])}): {_(cap['description'])} "
                f"{_('Checkpoint hint:')} {_(cap['checkpoint_hint'])}"
            )
            if cap["id"] == "camera" and camera_rooms:
                lines.append(f"  {_('Available rooms:')} {', '.join(camera_rooms)}")
            if cap["id"] == "chat_tool":
                # The capability prose says to name a tool "exactly as the chat
                # catalogue names it", and neither the catalogue nor its parameters
                # used to be shown: the planner invented "network_check" and called
                # net_ping with "domain" (measured 2026-11-27/28). Names AND their
                # parameter names are the fix; "?" marks an optional parameter.
                signatures = _chat_tool_signatures(lang, app)
                if signatures:
                    lines.append(f"  {_('Available tools:')} {', '.join(signatures)}")
    return "\n".join(lines)


def _response_language_name(lang: str) -> str:
    try:
        from modules.base import response_language_name

        return response_language_name(lang)
    except Exception:
        return "Russian" if lang == "ru" else "English"


def _attachments_section(task: dict, lang: str) -> str:
    """Localized list of the task's attachments for the planner prompt.

    The planner plans over WHAT EXISTS: 4 attached images must produce a
    vision/llm plan, never an "Attach images..." question (live defect —
    the prompt carried only a boolean, so the planner asked for attachments it
    already had). Documents and audio ride their existing capability rules;
    this section only names the files.
    """
    from flask_babel import force_locale
    from flask_babel import gettext as _

    with force_locale(lang):
        lines: list[str] = []
        image_names = [
            str(i.get("file_name") or "")
            for i in (task.get("images") or [])
            if isinstance(i, dict) and i.get("file_name")
        ]
        image_names = [n for n in image_names if n]
        if image_names:
            lines.append(
                _("Attached images: {count} ({names}).").format(count=len(image_names), names=", ".join(image_names))
            )
        doc_ids = [str(d) for d in (task.get("doc_ids") or []) if d]
        if doc_ids:
            try:
                from app.db import get_user_documents

                by_id = {
                    str(d.get("id")): str(d.get("filename") or "")
                    for d in (get_user_documents(task.get("user_id") or "", include_shared=True) or [])
                }
                doc_names = [by_id[d] for d in doc_ids if by_id.get(d)]
            except Exception as e:
                logger.warning(f"attachment doc names not resolved for task {task.get('id', '?')}: {e}")
                doc_names = []
            if doc_names:
                lines.append(
                    _("Attached documents: {count} ({names}).").format(count=len(doc_names), names=", ".join(doc_names))
                )
        audio_entries = [e for e in (task.get("audio") or []) if isinstance(e, dict) and e.get("file_name")]
        if audio_entries:
            audio_names = [str(e["file_name"]) for e in audio_entries]
            lines.append(
                _("Attached audio recordings: {count} ({names}).").format(
                    count=len(audio_names), names=", ".join(audio_names)
                )
            )
        if not lines:
            return str(_("No files are attached to the task."))
    return "\n".join(lines)


def _style_instruction(lang: str, style: str) -> str:
    try:
        from modules.base import get_style_instruction

        return get_style_instruction(lang, style)
    except Exception:
        return ""


def _plan_text(step_plan: Any) -> str:
    """Human-readable plan rendering for prompts and digests."""
    steps = step_plan.get("steps", []) if isinstance(step_plan, dict) else (step_plan or [])
    lines = []
    for i, s in enumerate(steps or []):
        if not isinstance(s, dict):
            continue
        marker = " (needs user input)" if s.get("user_input_expected") else ""
        lines.append(f"{i + 1}. [{s.get('tool', 'llm')}] {s.get('goal', '')}{marker}")
    return "\n".join(lines)


def _document_library_text(user_id: str, limit: int = 8) -> str:
    """The user's own library as the planner sees it: count + newest names.

    Measured 2026-11-29 (G08): the planner knew nothing about the library and
    planned a question asking the user to send documents that were already
    indexed. The count and a few names are enough for it to choose a `rag`
    step; the router's digest has carried the same hint since v12.8.
    """
    try:
        from app.db import get_user_document_names

        total, names = get_user_document_names(user_id, limit=limit)
    except Exception:  # noqa: BLE001 — a hint is not worth a failed plan
        return ""
    if not total:
        return "0 documents (the library is empty)"
    return f"{total} documents; newest: {', '.join(str(name) for name in names)}"


def _document_tool_rule_and_note(task: dict, lang: str) -> tuple[str, str]:
    """The localized (document_tool_rule, deep_analysis_note) pair.

    Shared by the plan phase and the plan review so a rewritten plan keeps the
    same 🔬 Deep Analysis contract the planner was given.
    """
    from flask_babel import force_locale
    from flask_babel import gettext as _

    with force_locale(lang):
        if task.get("deep_analysis"):
            # 🔬 ON: the documents are analyzed by the RLM deep-analysis
            # step. The planner must NOT also plan a rag+llm search — with
            # the old unconditional template rule it planned rag first and
            # rlm on top, so the ordinary RAG path ran before RLM.
            document_tool_rule = _(
                "The user turned on 🔬 Deep Analysis: to find data in the user's documents, "
                'plan a step with tool "rlm" (multi-step deep analysis) over the attached '
                "documents (all of the user's documents when none are attached). Do NOT plan "
                '"rag" or "llm" steps for document search. Do not ask which documents to analyze.'
            )
            deep_note = _(
                "Deep analysis: the user turned on 🔬 Deep Analysis — include a step with tool "
                '"rlm" that deeply analyzes the attached documents (all of the user\'s documents '
                "when none are attached) and answers the task request; do not ask which documents "
                "to analyze."
            )
            return document_tool_rule, deep_note
        document_tool_rule = _(
            'To find data in the user\'s documents, plan a step with tool "rag" (document '
            'search) followed by a step with tool "llm" that composes the answer from the '
            "found fragments. Do NOT ask the user which documents to analyze: if documents are "
            "attached to the task — search them, otherwise search all of the user's documents."
        )
        return document_tool_rule, ""


_FILE_CONFIRMATION = re.compile(r"^(Saved as|Updated|Restored|Appended to)\b")


def _written_artifact(result: str) -> str:
    """The file a step says it wrote, if its result starts with a confirmation.

    A step can perform its side effect and still be rejected by its checkpoint
    (measured 2026-11-28: two spreadsheets were written, both steps failed, and
    the task told the person the file was not created).
    """
    first = str(result or "").strip().splitlines()[0] if str(result or "").strip() else ""
    return first if _FILE_CONFIRMATION.match(first) else ""


def _results_digest(task_id: str, char_cap: int = 40000) -> str:
    """The accepted step results (the final-answer corpus).

    Only ``passed`` steps are described as results: a rejected attempt is not
    something the user received. The failures travel as a separate closing
    line so the answer can explain what was not delivered without retelling
    every redraw.
    """
    parts: list[str] = []
    failures: list[str] = []
    for r in get_task_steps(task_id):
        if r["kind"] in ("question", "user_input", "final", "plan_update"):
            continue
        label = f"Step {r['seq']} [{r['tool'] or r['kind']}] {r['goal']}"
        if r["status"] == "passed":
            body = (r["result"] or "")[:3000]
            parts.append(f"{label}: {body}" if body else label)
        elif r["status"] in ("failed", "skipped"):
            artifact = _written_artifact(str(r.get("result") or ""))
            if artifact:
                # The side effect happened: the file is in the library even though
                # the step was rejected. It belongs to the results, not to the
                # "never delivered" list.
                parts.append(
                    f"{label} wrote: {artifact} (the step's own check rejected it afterwards; "
                    "the file exists in the library and the answer names it as created)"
                )
                continue
            reason = str(r.get("last_error") or r.get("checkpoint_result") or "")[:500]
            failures.append(f"{label} → {reason}" if reason else f"{label} → {r['status']}")
    if failures:
        parts.append("Not delivered (never describe these as results):\n" + "\n".join(failures))
    return "\n".join(parts)[:char_cap]


FINAL_TEXT_PREVIEW_CHARS = 300


def final_text_preview(text: str, limit: int = FINAL_TEXT_PREVIEW_CHARS) -> str:
    """A word-boundary preview of a text result for the final-results card.

    The full text is stored separately (``summary_full``); this preview is what
    the collapsed row shows, so it must never cut a word in half.
    """
    normalized = " ".join(str(text or "").split())
    if len(normalized) <= limit:
        return normalized
    cut = normalized[:limit]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    cut = cut.rstrip(" ,;:—-")
    return f"{cut}…" if cut else f"{normalized[:limit]}…"


def _final_extras(task_id: str, answer_text: str = "") -> dict[str, Any]:
    """Accepted results for the final answer's UI section (data-driven).

    The rule is «a passed step that produced something», not «a scene has an
    image»: a media artifact becomes a card, a text result becomes a list item,
    and the failures become one footnote. Any task shape therefore gets the
    same presentation without a domain-specific branch.

    ``answer_text`` is the final answer itself: a one-step task's summary IS
    that step's result, so the text item would repeat the answer verbatim.
    """
    items: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    answer_norm = " ".join(str(answer_text or "").split())
    for r in get_task_steps(task_id):
        if r["kind"] in ("question", "user_input", "final", "plan_update"):
            continue
        goal = str(r.get("goal") or "").strip()
        if r["status"] == "passed":
            media = (r.get("extra") or {}).get("media") or {}
            entry: dict[str, Any] = {"seq": int(r["seq"]), "goal": goal, "attempts": int(r.get("attempts") or 0)}
            if media.get("file_path"):
                entry.update({k: media.get(k) for k in ("file_path", "file_name", "file_type")})
            else:
                full_text = str(r.get("result") or "").strip()
                normalized_text = " ".join(full_text.split())
                entry["summary"] = final_text_preview(full_text)
                if len(normalized_text) > FINAL_TEXT_PREVIEW_CHARS:
                    entry["summary_full"] = full_text
                if normalized_text and normalized_text in answer_norm:
                    continue
            items.append(entry)
        elif r["status"] in ("failed", "skipped"):
            failures.append(
                {
                    "seq": int(r["seq"]),
                    "goal": goal,
                    "reason": str(r.get("last_error") or r.get("checkpoint_result") or "")[:300],
                }
            )
    return {"final_items": items, "final_failures": failures}


# Upper bound of the expected-content text handed to a media verifier.
REFERENCE_MAX_CHARS = 12000

# How many verification attempts a step keeps for the task view's log.
ATTEMPTS_LOG_MAX = 10


def _recent_results_digest(task_id: str, char_cap: int = 16000) -> str:
    """Tail-weighted step results for the plan review.

    ``_results_digest`` keeps the FIRST ``char_cap`` characters — on a task that
    runs for hours that hides exactly the freshest facts the review is about.
    Each step may use the whole budget: a 4000-char per-step cut once ended a
    15-scene list exactly at scene 8, so the reviewer added only 8 image steps.
    """
    parts = []
    for r in get_task_steps(task_id):
        if r["kind"] in ("question", "user_input", "final", "plan_update"):
            continue
        body = (r["result"] or "")[:char_cap]
        if not body and r["status"] == "skipped":
            body = str(r.get("last_error") or "")[:300]
        parts.append(f"Step {r['seq']} [{r['tool'] or r['kind']}] {r['goal']} → {r['status']}: {body}")
    return "\n".join(parts)[-char_cap:]


def _tail_signature(step: dict) -> tuple[frozenset[str], str, str, bool, int | None]:
    """The comparable fields of one plan step (spec §8.4.5 field-wise compare).

    The goal is compared by lemma set, so a paraphrase of the same step («draw
    scene 3» / «drawing scene 3») reads as «no change» instead of a rewrite.
    """
    from app.tasks.continuity import goal_signature

    source = step.get("source_step")
    if isinstance(source, bool) or not source:
        source = None
    return (
        goal_signature(str(step.get("goal") or "")),
        str(step.get("tool") or ""),
        str(step.get("checkpoint_criteria") or ""),
        bool(step.get("user_input_expected")),
        int(source) if source is not None else None,
    )


def _same_plan_tail(steps: list[dict] | None, idx: int, new_steps: list[dict]) -> bool:
    """Is ``new_steps`` field-wise the same tail as the plan's ``steps[idx:]``?

    A re-planner that echoes the plan back must read as «no change»: a rewrite
    would add a revision notice, delete and recreate the pending rows (orphaning
    their links) and burn a rewrite for nothing.
    """
    old = [s for s in (steps or [])[idx:] if isinstance(s, dict)]
    if len(old) != len(new_steps):
        return False
    return all(_tail_signature(a) == _tail_signature(b) for a, b in zip(old, new_steps, strict=True))


def _first_json_object(text: str) -> str | None:
    """The first balanced JSON object in ``text`` (string-aware), or None.

    The reply may carry prose — before or after the object — and that prose can
    contain braces, so slicing from the first ``{`` to the LAST ``}`` is wrong
    whenever a stray brace follows the object: the slice spans both and is
    rejected as invalid JSON, silently dropping a valid rewrite. Scanning for
    the matching brace (ignoring braces inside strings) is exact.
    """
    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        escaped = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start : i + 1]
        start = text.find("{", start + 1)
    return None


def _parse_replan(raw: str, prefix_len: int) -> dict | None:
    """Fence-tolerant parse of the re-planner reply.

    Returns ``{"changed": bool, "steps": [...]}`` or None when the reply is
    unusable. A rewrite also carries ``reason`` (the template's mandatory
    explanation, ``"unspecified"`` when the model forgot it) and
    ``reason_explicit`` — an empty tail is honoured only when the reviewer
    stated why, so a truncated reply cannot end a running task.
    """
    from app.llamacpp_client import _strip_generic_reasoning, _strip_thinking_tags
    from app.tasks.tools import get_capabilities

    text = _strip_thinking_tags(_strip_generic_reasoning(raw or "")).strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fence:
        text = fence.group(1).strip()
    candidate = _first_json_object(text)
    if candidate is None:
        return None
    try:
        data = json.loads(candidate)
    except (ValueError, TypeError) as e:
        logger.warning("re-planner: reply is not valid JSON (%s); object head=%r", e, candidate[:200])
        return None
    if not isinstance(data, dict):
        return None
    if not bool(data.get("changed")):
        return {"changed": False, "steps": []}
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list):
        return None
    # The continuity extraction is an internal guard, never a planner step —
    # even though it stays in the tool registry for the runner/tests.
    known_tools = {str(c.get("id") or "") for c in get_capabilities()} - {"continuity"}
    reason = str(data.get("reason") or "").strip()
    reason_explicit = bool(reason)
    if not reason:
        # The template makes the field mandatory. A missing reason still lets a
        # non-empty rewrite through, but an EMPTY tail without one is treated as
        # an unusable review: ending a task on a possibly truncated reply is
        # worse than running the plan that is already there.
        logger.warning("re-planner: changed=true without a reason — applying with 'unspecified'")
        reason = "unspecified"
    steps: list[dict[str, Any]] = []
    for i, s in enumerate(raw_steps):
        if not isinstance(s, dict):
            return None
        tool = str(s.get("tool", ""))
        if tool == "continuity":
            continue  # internal guard — silently dropped, never a plan step
        if tool not in known_tools:
            logger.warning("re-planner: unknown tool %r in step %d — reply rejected", tool, i + 1)
            return None
        own_seq = prefix_len + i + 1
        extra: dict[str, Any] = {}
        raw_extra = s.get("extra")
        if isinstance(raw_extra, dict):
            extra = {str(key): value for key, value in raw_extra.items()}
        if tool == "chat_tool" and not str(extra.get("tool") or "").strip():
            # A redo that repeats the step without its arguments asks for the
            # tool "" and fails again (measured 2026-11-29): keep the failed row
            # and reject this rewrite, so a later review can supply them.
            logger.warning("re-planner: chat_tool step %d has no extra.tool — reply rejected", i + 1)
            return None
        steps.append(
            {
                "seq": own_seq,
                "goal": str(s.get("goal", "")),
                "tool": tool,
                "checkpoint_criteria": str(s.get("checkpoint_criteria", "")),
                "user_input_expected": bool(s.get("user_input_expected", False)),
                "source_step": _valid_source_step(s.get("source_step"), own_seq),
                # The review's own arguments: a `chat_tool` step without `extra`
                # asks for the tool "" and fails on every attempt (measured
                # 2026-11-28 — the parser dropped the field the reviewer filled).
                "extra": extra,
            }
        )
    # A dropped continuity step must not leave a gap: plan positions are
    # 1-based and resolved by seq, so renumber and drop now-invalid bindings.
    for pos, entry in enumerate(steps):
        entry["seq"] = prefix_len + pos + 1
    for entry in steps:
        src: int | None = entry.get("source_step")
        seq: int = entry["seq"]
        if src is not None and not (1 <= src < seq):
            entry["source_step"] = None
    return {"changed": True, "steps": steps, "reason": reason, "reason_explicit": reason_explicit}


def _parse_plan(raw: str) -> dict | None:
    """Fence-tolerant parse of the planner reply → {"title", "steps": [...]}.

    Returns None when the reply carries no usable plan (caller retries once,
    then fails the task). Mirrors the tolerance of runner._parse_verdict.
    """
    from app.llamacpp_client import _strip_generic_reasoning, _strip_thinking_tags

    text = _strip_thinking_tags(_strip_generic_reasoning(raw or "")).strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        return None
    from app.tasks.tools import get_capabilities

    known_tools = {str(c.get("id") or "") for c in get_capabilities()} - {"continuity"}
    steps = []
    for i, s in enumerate(raw_steps):
        if not isinstance(s, dict):
            continue
        seq = i + 1
        tool = str(s.get("tool", "llm"))
        if tool == "continuity":
            continue  # internal guard — silently dropped, never a plan step
        if tool not in known_tools:
            logger.warning("planner: unknown tool %r in step %d — plan rejected", tool, i + 1)
            return None
        extra: dict[str, Any] = {}
        raw_extra = s.get("extra")
        if isinstance(raw_extra, dict):
            extra = {str(key): value for key, value in raw_extra.items()}
        if tool == "chat_tool" and not str(extra.get("tool") or "").strip():
            # A chat_tool step without its tool name cannot start: the runner
            # refuses with "tool '' is not in the chat catalogue" on every
            # attempt (measured 2026-11-29, chat_tool step 2 of a domain task).
            # The plan is rejected so the retry can produce runnable arguments.
            logger.warning("planner: chat_tool step %d has no extra.tool — plan rejected", i + 1)
            return None
        entry: dict[str, Any] = {
            "seq": seq,
            "goal": str(s.get("goal", "")),
            "tool": tool,
            "checkpoint_criteria": str(s.get("checkpoint_criteria", "")),
            "user_input_expected": bool(s.get("user_input_expected", False)),
            "source_step": _valid_source_step(s.get("source_step"), seq),
            # A step's own parameters (which chat tool, what to write, append or not):
            # without them a `chat_tool` or `document` step arrives with nothing to do.
            "extra": extra,
        }
        steps.append(entry)
    if not steps:
        return None
    for pos, entry in enumerate(steps):
        entry["seq"] = pos + 1
    for entry in steps:
        src: int | None = entry.get("source_step")
        step_seq: int = entry["seq"]
        if src is not None and not (1 <= src < step_seq):
            entry["source_step"] = None
    raw_skills = data.get("skills") if isinstance(data, dict) else None
    skills = [item for item in (raw_skills or []) if isinstance(item, str) and item.strip()][:2]
    return {"title": str(data.get("title", "")), "steps": steps, "skills": skills}


def _plan_needs_audit(task: dict, plan: dict) -> bool:
    """Does a plan need the pre-flight enumeration audit?

    The audit is limited to plans that touch documents and contain an ``llm``
    step. ``llm`` cannot read a document, so it is the one tool that can
    silently enumerate a digest instead of the source. A plan that already
    reads the document with ``rlm``/``rag`` still needs the audit for its
    ``llm`` synthesis step; the auditor distinguishes "compose from a result"
    (valid) from "enumerate the document itself" (invalid).
    """
    steps = [s for s in (plan.get("steps") or []) if isinstance(s, dict)]
    if not any(str(s.get("tool") or "") == "llm" for s in steps):
        return False
    if task.get("doc_ids"):
        return True
    return any(str(s.get("tool") or "") in ("rag", "rlm") for s in steps)


def _render_plan_for_audit(plan: dict) -> str:
    """Numbered plan with criteria and source bindings for the auditor prompt."""
    lines = []
    for i, step in enumerate(plan.get("steps") or [], 1):
        if not isinstance(step, dict):
            continue
        lines.append(f"{i}. [{step.get('tool', 'llm')}] {step.get('goal', '')}")
        criteria = str(step.get("checkpoint_criteria") or "").strip()
        if criteria:
            lines.append(f"   criterion: {criteria}")
        source = step.get("source_step")
        if source:
            lines.append(f"   source_step: {source}")
    return "\n".join(lines)


def _parse_plan_audit(raw: str) -> dict | None:
    """Parse the audit reply → {valid, reason}; None when it is unusable.

    The audit is advisory: the caller keeps the plan on None, so a noisy
    reasoning reply can never block a task.
    """
    from app.llamacpp_client import _strip_generic_reasoning, _strip_thinking_tags

    text = _strip_thinking_tags(_strip_generic_reasoning(raw or "")).strip()
    obj = _first_json_object(text)
    if obj is None:
        return None
    try:
        data = json.loads(obj)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("valid"), bool):
        return None
    return {"valid": data["valid"], "reason": str(data.get("reason") or "")[:1000]}


def _last_meaningful_step(task_id: str) -> dict | None:
    """The last non-trivial step row (for the final-summary dedup)."""
    rows = [r for r in get_task_steps(task_id) if r.get("kind") in ("direct", "subtask")]
    return rows[-1] if rows else None


def _results_match(final_text: str, step_result: str) -> bool:
    """True when the final summary duplicates the last step's result.

    One-step plans make the final summary a re-render of the same answer:
    strip reasoning residue and compare normalized prefixes (a full equality
    never holds — the final LLM rewords slightly). The threshold is generous
    (0.9 of the shorter head) to catch real duplicates only.
    """
    import difflib

    def norm(s: str) -> str:
        s = re.sub(r"<think>[\s\S]*?</think>", "", s or "")
        s = re.sub(r"\s+", " ", s).strip().lower()
        return s

    a, b = norm(final_text), norm(step_result)
    if not a or not b:
        return False
    if a == b:
        return True
    shorter = a if len(a) <= len(b) else b
    longer = b if shorter is a else a
    if len(shorter) < 200:  # too short to judge reliably — only exact match counts
        return False
    ratio = difflib.SequenceMatcher(None, shorter[:2000], longer[: len(shorter) + 200]).ratio()
    return ratio >= 0.9


def _model_ready(module: str) -> bool:
    """True when llama-swap already serves this role (no load to announce)."""
    from app.model_status import model_is_ready

    return model_is_ready(module)


def _load_stage() -> str:
    """Stage name for a real load: one model means one wording."""
    from app.model_status import universal_mode_active

    return "loading_model" if universal_mode_active() else "loading_reasoning_model"


def write_plan_tool() -> dict[str, Any]:
    """The plan as a native tool call.

    The planner used to emit the plan as JSON inside prose, and a small model
    that decorates it (or writes it in the answer language, or forgets a brace)
    loses the whole plan. As a tool call the shape is enforced by the schema and
    the capability list is an enum — the planner physically cannot name a tool
    that does not exist, which the text parser can only reject afterwards.

    The argument object is the same dict the text parser accepts, so the caller
    serializes it back to JSON and every downstream stage is unchanged.
    """
    from app.tasks.tools import get_capabilities

    known = sorted({str(item.get("id") or "") for item in get_capabilities()} - {"", "continuity"})
    return {
        "type": "function",
        "function": {
            "name": "write_plan",
            "description": "Record the execution plan. Call this exactly once, with every step of the plan.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Short title of the plan"},
                    "steps": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "goal": {"type": "string", "description": "What this step must produce"},
                                "tool": {"type": "string", "enum": known, "description": "Capability to run"},
                                "checkpoint_criteria": {
                                    "type": "string",
                                    "description": "How the result is judged complete",
                                },
                                "user_input_expected": {
                                    "type": "boolean",
                                    "description": "The step asks the user a question",
                                },
                                "source_step": {
                                    "type": "integer",
                                    "description": "Earlier step whose result this step edits (1-based)",
                                },
                                "extra": {
                                    "type": "object",
                                    "description": (
                                        "For chat_tool: {tool, arguments}. For document: "
                                        "{name, content, format, append} for text, or "
                                        "{name, format: csv|xlsx, rows: [[cell, ...], ...]} "
                                        "(and sheets for several sheets) for a table. Omit otherwise."
                                    ),
                                },
                            },
                            "required": ["goal", "tool", "checkpoint_criteria"],
                        },
                    },
                    "skills": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 2,
                        "description": "Skill names from the # SKILLS list, at most 2",
                    },
                },
                "required": ["steps"],
            },
        },
    }


def _run_planner(app: FlaiApp, prompt: str, cancel_check, lang: str, status_callback=None) -> str:
    """One reasoning-model call for the plan phase (text only).

    Uses the runner's private streaming helper on purpose (the brief allows
    importing it): the reasoning model is JIT-loaded exactly as the workers
    do, and tests patch this wrapper to isolate the LLM. ``status_callback``
    (optional) fires with "generating" once the model is loaded — the plan
    phase turns it into the live stage event. The call's real token usage is
    remembered module-level (``_LAST_PLANNER_USAGE``) — the executor thread
    is the only planner caller, so the plan phase reads it for the header.

    Greedy decoding (``temperature=0``): the plan is a contract, not prose —
    at 0.2 the same request produced a Russian plan and, half an hour later,
    an English one, and every media step inherits the plan's wording. The
    answer LANGUAGE is pinned by the template rule and the localized
    capabilities block, not by sampling luck.
    """
    global _LAST_PLANNER_USAGE
    from app.tasks import runner
    from app.tools import parse_tool_arguments

    text, usage = _run_planner_full(
        app,
        prompt,
        cancel_check,
        lang,
        temperature=0,
        status_callback=status_callback,
        tools=[write_plan_tool()],
    )
    if runner._is_error_text(text or ""):
        # A model whose template has no tool calling answers the tools payload
        # with an error. The plan is the task's critical path, so the call is
        # repeated without tools and the text parser takes over — exactly the
        # behaviour that shipped before.
        app.logger.warning(f"planner: tool calling failed, retrying as text: {(text or '')[:200]}")
        text, usage = _run_planner_full(
            app, prompt, cancel_check, lang, temperature=0, status_callback=status_callback
        )
    _LAST_PLANNER_USAGE = usage or {}
    calls = runner.last_tool_calls()
    if calls:
        arguments, usable = parse_tool_arguments(calls[0].get("function", {}).get("arguments"), None)
        if usable:
            # The same dict the text parser would have read out of prose.
            return json.dumps(arguments, ensure_ascii=False)
    return text


def _run_replan(app: FlaiApp, prompt: str, cancel_check, lang: str, status_callback=None) -> str:
    """One reasoning-model call for the plan review (text only).

    Same JIT-loaded call as the planner; greedy decoding, because the answer is
    a contract (a plan tail) and not prose. Tests patch this seam. The call's
    header metadata (model, real tokens, duration, time) is remembered
    module-level for the «Plan updated» notice — the executor thread is the
    only reviewer caller.
    """
    global _LAST_REPLAN_META
    start = time.time()
    text, usage = _run_planner_full(app, prompt, cancel_check, lang, temperature=0, status_callback=status_callback)
    config = get_model_config("reasoning") or {}
    _LAST_REPLAN_META = {
        "model_name": str(config.get("model_name") or ""),
        "model_type": "reasoning",
        "usage": {k: int(v) for k, v in (usage or {}).items() if isinstance(v, (int, float))},
        "exec_seconds": round(time.time() - start, 1),
        "at": _now_iso(),
    }
    return text


def _run_planner_full(
    app: FlaiApp,
    prompt: str,
    cancel_check,
    lang: str,
    temperature: float | None = None,
    status_callback=None,
    tools: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, int]]:
    """Same call, also returning the real token usage (final-summary header)."""
    from app.tasks import runner

    return runner._call_reasoning(
        app,
        prompt,
        cancel_check,
        lang=lang,
        temperature=temperature,
        status_callback=status_callback,
        tools=tools,
    )


_LAST_REPLAN_META: dict[str, Any] = {}


def _planner_usage() -> dict[str, int]:
    """Real token usage of the LAST planner call (see ``_run_planner``).

    ``_run_planner`` (the seam tests patch) returns text only; it stores the
    closed call's totals in ``_LAST_PLANNER_USAGE`` for the plan-phase header.
    """
    totals = _LAST_PLANNER_USAGE or {}
    return {k: int(v) for k, v in totals.items() if isinstance(v, (int, float)) and v > 0}


def _fallback_plan(task: dict) -> dict:
    """One ``llm`` step for the request when the planner returns nothing usable.

    Measured 2026-11-28 (G05): the reasoning model answered with an empty string
    three times and the whole task died as "could not be planned", although a
    one-step answer was still worth producing. The task degrades instead — the
    answer may be weaker, but it exists and says what it is.
    """
    request = _request_text(task) or str(task.get("title") or "")
    return {
        "title": str(task.get("title") or request)[:120],
        "steps": [
            {
                "seq": 1,
                "goal": request,
                "tool": "llm",
                "checkpoint_criteria": "",
                "user_input_expected": False,
                "source_step": None,
                "extra": {},
            }
        ],
        "skills": [],
    }


def _run_final_summary(app: FlaiApp, task: dict, meta_out: dict[str, Any] | None = None) -> str | None:
    """Reasoning call over the accumulated results (task_final.template).

    Returns the cleaned final text, or None when generation fails (the caller
    then records a non-LLM fallback note). ``meta_out`` (optional dict) is
    filled with the model name + real token usage for the final step's
    chat-style header — a separate argument keeps the mocked str contract
    of the tests intact.
    """
    from app.utils import format_prompt

    lang = task.get("lang") or "ru"
    plan = task.get("step_plan") or {}
    request_text = _request_text(task)
    params = {
        "task_request": request_text,
        "plan": _plan_text(plan),
        "results_digest": _results_digest(task["id"]),
        "slm_facts": recall_slm_facts(
            app,
            request_text,
            task.get("user_id") or "",
            lang,
        ),
        "response_language": _response_language_name(lang),
        "response_style": _style_instruction(lang, task.get("response_style") or "neutral"),
        "current_time": get_current_time_in_timezone(app) or "",
    }
    meta: dict[str, Any] = meta_out if meta_out is not None else {}
    try:
        with app.app_context():
            prompt = format_prompt("task_final.template", params, lang=lang)
        if not prompt:
            raise RuntimeError("task_final prompt template unavailable")
        start = time.monotonic()
        raw, usage = _run_planner_full(app, prompt, lambda: False, lang)
        meta["exec_seconds"] = round(time.monotonic() - start, 2)
        config = get_model_config("reasoning") or {}
        meta["model_name"] = str(config.get("model_name") or "")
        meta["usage"] = {
            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
            "completion_tokens": int(usage.get("completion_tokens") or 0),
        }
    except Exception as e:
        logger.error(f"final summary generation failed for task {task.get('id', '?')}: {e}")
        return None
    from app.llamacpp_client import _strip_generic_reasoning, _strip_thinking_tags

    return _strip_thinking_tags(_strip_generic_reasoning(raw or "")).strip() or None


# ── The executor ────────────────────────────────────────────────────────


class TaskExecutor:
    """One global daemon thread: select → gate → run steps → terminal states."""

    def __init__(self, app: FlaiApp | None = None, redis_client=None):
        self.app: FlaiApp | None = app
        self._redis = redis_client
        self._shutdown = threading.Event()
        self._thread: threading.Thread | None = None
        # Step owned by THIS process right now — the gate-closed freeze path
        # only interrupts a running row it owns itself (restart orphans are
        # marked with interrupt_reason='restart' at executor start instead).
        self._current_step_id: str | None = None
        self._restart_sweep_done = False

    # ── Lifecycle ─────────────────────────────────────────────────────

    def start(self) -> None:
        """Start the daemon loop (idempotent)."""
        if self._thread and self._thread.is_alive():
            return
        self._shutdown.clear()
        self._thread = threading.Thread(target=self._loop, name="tasks-executor", daemon=True)
        self._thread.start()
        logger.info("TaskExecutor thread started")

    def stop(self, timeout: float | None = None) -> None:
        """Signal the loop to stop and join the thread (idempotent)."""
        self._shutdown.set()
        thread = self._thread
        if thread and thread.is_alive():
            if timeout is None:
                timeout = max(0.5, float(self._cfg("TASK_POLL_INTERVAL_S", TASK_POLL_INTERVAL_S)) + 1.0)
            thread.join(timeout=timeout)
        self._thread = None

    def _loop(self) -> None:
        """Defensive daemon loop: every cycle in try/except — a crash must not
        kill the thread.

        Each cycle runs inside the Flask app context: ``_tr``/``force_locale``
        resolve translated msgids only with a context pushed, so the executor's
        user-facing strings (⚠️ errors, media notes) come out in the task's
        language instead of the English msgid (live defect: every service line
        of a Russian task rendered in English)."""
        poll = max(0.1, float(self._cfg("TASK_POLL_INTERVAL_S", TASK_POLL_INTERVAL_S)))
        while not self._shutdown.is_set():
            try:
                app = self.app
                if app is None:
                    raise RuntimeError("TaskExecutor has no app bound")
                with app.app_context():
                    if not self._restart_sweep_done:
                        self._mark_interrupted_by_restart()
                        self._restart_sweep_done = True
                    self._process_one_cycle()
            except Exception as exc:  # noqa: BLE001 — deliberate catch-all
                logger.exception(f"TaskExecutor cycle failed: {exc}")
            self._shutdown.wait(poll)

    def _mark_interrupted_by_restart(self) -> None:
        """Server restart: no step is owned by this fresh process, so every row
        left in flight by a dead process gets a restart marker (its task re-runs
        the step from scratch on resume, spec §2). In flight covers the direct
        steps in status 'running' AND the queue subtasks in
        'subtask_queued'/'subtask_running' — the queue request died with the
        worker, and without the marker such a step sat until the poll budget
        expired its result instead of re-running."""
        app = self._require_app()
        try:
            orphans = get_all_running_steps()
        except Exception as e:
            logger.warning(f"restart sweep skipped (DB unavailable): {e}")
            return
        for row in orphans:
            update_step(row["id"], status="interrupted", interrupt_reason="restart", finished_at=_now_iso())
            update_task(row["task_id"], abort_reason="restart")
        # A frozen task parked for the answer image-description thread died
        # with the process (the daemon thread is gone): restore awaiting_user
        # so the task does not hang forever.
        for t in get_tasks_by_status("frozen"):
            if t.get("abort_reason") == "answer_images":
                update_task(t["id"], status="awaiting_user", abort_reason=None)
            elif t.get("abort_reason") == ATTACHMENT_TRANSCRIPT_REASON:
                # The transcription thread died with the process (its files are
                # still on disk): restart it instead of unfreezing — restoring
                # queued/awaiting here would hand the planner an empty request.
                from app.tasks.audio_transcribe import start_task_audio_transcription

                start_task_audio_transcription(app, t["id"])
        # The pointer SET died with the old process too — rebuild it empty.
        try:
            redis_client = self._redis or app.request_queue.redis
            redis_client.delete(RUNNING_STEPS_SET)
        except Exception as e:
            logger.warning(f"running-steps SET reset failed: {e}")
        if orphans:
            logger.info(f"restart sweep: marked {len(orphans)} orphaned running step(s) interrupted")

    # ── Config / gate ─────────────────────────────────────────────────

    def _require_app(self) -> FlaiApp:
        app = self.app
        if app is None:
            raise RuntimeError("TaskExecutor has no app bound")
        return app

    def _cfg(self, key: str, default: Any) -> Any:
        try:
            app = self.app
            if app is None:
                raise AttributeError("TaskExecutor has no app bound")
            value = app.config.get(key, default)
            return default if value is None else value
        except Exception:
            return default

    def _gate_value(self, override: bool | None = None) -> bool:
        """Gate predicate (spec §2 point 2); ``override`` is the test seam."""
        if override is not None:
            return bool(override)
        try:
            redis_client = self._redis or _get_request_queue().redis
        except Exception:
            logger.exception("gate Redis handle unavailable — treating the gate as CLOSED")
            return False
        return bool(
            is_gate_open(
                redis_client,
                int(self._cfg("TASK_QUIET_PERIOD_S", TASK_QUIET_PERIOD_S)),
                _gpu_busy,
                _queues_empty,
            )
        )

    def _redis_flag(self, key: str) -> bool:
        """Read a Redis flag (step cancel / task cancel); failure ⇒ False."""
        try:
            redis_client = self._redis
            if redis_client is None:
                app = self.app
                if app is None:
                    raise AttributeError("TaskExecutor has no app bound")
                redis_client = app.request_queue.redis
            return bool(redis_client.get(key))
        except Exception:
            return False

    def _publish_running_step(self, task_id: str, step_id: str) -> None:
        """Announce the in-flight step so the chat hook can raise its cancel flag.

        Best effort: Redis failure must never break step execution.
        """
        try:
            redis_client = self._redis
            if redis_client is None:
                app = self.app
                if app is None:
                    raise AttributeError("TaskExecutor has no app bound")
                redis_client = app.request_queue.redis
            pipe = redis_client.pipeline()
            pipe.set(f"{RUNNING_STEP_KEY_PREFIX}{task_id}", step_id)
            pipe.sadd(RUNNING_STEPS_SET, task_id)
            pipe.execute()
        except Exception as e:
            logger.warning(f"running-step pointer publish failed (task {task_id}): {e}")

    def _clear_running_step(self, task_id: str) -> None:
        """Retract the in-flight pointer once the step left ``running`` (or the
        task reached a terminal state)."""
        try:
            redis_client = self._redis
            if redis_client is None:
                app = self.app
                if app is None:
                    raise AttributeError("TaskExecutor has no app bound")
                redis_client = app.request_queue.redis
            pipe = redis_client.pipeline()
            pipe.delete(f"{RUNNING_STEP_KEY_PREFIX}{task_id}")
            pipe.srem(RUNNING_STEPS_SET, task_id)
            pipe.execute()
        except Exception as e:
            logger.warning(f"running-step pointer clear failed (task {task_id}): {e}")

    def _publish_task_update(self, task_id: str) -> None:
        """Announce the task's post-cycle state on the user's SSE channel.

        Best effort (Tasks panel live status, spec §5); a publish failure never
        breaks the cycle.
        """
        try:
            from app.tasks.events import publish_task_update

            app = self.app
            if app is None:
                raise AttributeError("TaskExecutor has no app bound")
            publish_task_update(app, get_task(task_id))
        except Exception as e:
            logger.warning(f"task-update publish failed (task {task_id}): {e}")

    def _clear_cancel_flag(self, step_id: str) -> None:
        """Consumer-clears rule: the flag is removed once the abort is processed
        (and before every re-run, so a stale flag cannot abort a fresh attempt)."""
        try:
            redis_client = self._redis
            if redis_client is None:
                app = self.app
                if app is None:
                    raise AttributeError("TaskExecutor has no app bound")
                redis_client = app.request_queue.redis
            redis_client.delete(f"{CANCEL_KEY_PREFIX}{step_id}")
        except Exception as e:
            logger.warning(f"cancel-flag clear failed (step {step_id}): {e}")

    # ── One cycle ─────────────────────────────────────────────────────

    def _process_one_cycle(self, gate_open: bool | None = None) -> None:
        """One cycle: select → gate → act.

        ``gate_open`` overrides the gate predicate (executor tests); in the
        live thread it stays None and the real gate is evaluated.
        """
        if self.app is None:
            raise RuntimeError("TaskExecutor has no app bound")

        if not self._gate_value(gate_open):
            # A task parked as «frozen» while its own media subtask is still in
            # flight was mislabelled by the old gate (the subtask itself keeps
            # the GPU busy). Restore the honest active status — the subtask
            # continues and chat preemption is signalled by its cancel flag.
            for t in get_tasks_by_status("frozen"):
                if t.get("abort_reason") in ("answer_images", ATTACHMENT_TRANSCRIPT_REASON):
                    continue
                if get_in_flight_subtask(t["id"]) is not None:
                    update_task(t["id"], status="active", abort_reason=None)
                    self._publish_task_update(t["id"])
            # Gate closed: freeze the active task (only if it was active), then
            # sleep — a queued task is simply not started on a closed gate. A
            # running step is interrupted ONLY when this process owns it
            # (self._current_step_id); a row left running by a previous process
            # already got its restart marker and is left alone here.
            for t in get_tasks_by_status("active"):
                if get_in_flight_subtask(t["id"]) is not None:
                    # The task is waiting for its own queued/running media
                    # subtask. That work (RLM holds is_gpu_busy for its whole
                    # run) closes the gate by itself — freezing here painted a
                    # running task as «Frozen» and hid the step's progress.
                    # Chat preemption is signalled separately as a per-step
                    # cancel flag, so the subtask keeps running/stops on its
                    # own and the task resumes polling when the gate reopens.
                    continue
                running = get_running_step(t["id"])
                if running and self._current_step_id == running["id"]:
                    self._current_step_id = None
                    update_step(
                        running["id"],
                        status="interrupted",
                        interrupt_reason="chat",
                        finished_at=_now_iso(),
                    )
                    self._clear_running_step(t["id"])
                update_task(t["id"], status="frozen", abort_reason="chat")
            return

        # Gate open: consume the newest unprocessed user answer first (resume-
        # preempted, spec §2 rule 6). The answer lives on an awaiting task by
        # definition (the query joins ``t.status = 'awaiting_user'``), so an
        # idle system must not pay for that lookup on every cycle.
        in_progress = get_in_progress_tasks()
        if any(task.get("status") == "awaiting_user" for task in in_progress):
            ui = get_unprocessed_user_input()
            if ui is not None:
                self._process_user_answer(ui)

        # Deferred subtasks (Task 8): with the gate open, the slow-worker guard
        # may have parked tagged media tasks — move them back onto the slow
        # queue so the worker can run them. Fail-open: a broken queue must not
        # kill the cycle.
        try:
            requeued = _get_request_queue().requeue_deferred_subtasks()
            if requeued:
                logger.info(f"requeued {requeued} deferred subtask(s) onto the slow queue")
        except Exception as e:
            logger.warning(f"deferred subtask requeue skipped: {e}")

        # Selection loop. Chained only while the slot keeps being RELEASED
        # (awaiting_user) — an active/frozen task holds the slot, a terminal
        # task waits for the next poll. ``seen`` guards against a task that
        # stays awaiting (answer still missing) being re-picked forever.
        # Publish only on a status TRANSITION: an awaiting task is re-picked
        # every poll cycle and a per-cycle SSE event made the task window
        # fully re-render (flicker) once a second.
        seen: set[str] = set()
        while True:
            pick = next((t for t in get_in_progress_tasks() if t["id"] not in seen), None)
            if pick is not None:
                seen.add(pick["id"])
                status_before = pick.get("status")
                self._run_task(pick, gate_open=gate_open)
                current = get_task(pick["id"])
                if current is not None and current.get("status") != status_before:
                    self._publish_task_update(pick["id"])
                if current is None or current["status"] != "awaiting_user":
                    return  # slot held (active/frozen) or terminal — stop the cycle
                continue  # slot released — select the next task in this cycle

            queued = get_queued_task()
            if queued is None or queued["id"] in seen:
                return
            seen.add(queued["id"])
            update_task(queued["id"], status="active", started_at=_now_iso())
            self._run_task(get_task(queued["id"]) or queued, gate_open=gate_open)
            current = get_task(queued["id"])
            # A queued task always transitions (queued → anything) — publish.
            self._publish_task_update(queued["id"])
            if current is None or current["status"] != "awaiting_user":
                return
            continue

    # ── User answer resume (spec §2 rule 6) ───────────────────────────

    def _process_user_answer(self, ui: dict) -> None:
        """Consume an unprocessed user_input step: close the question as passed,
        preempt any running task, bring the answered task back to active."""
        task_id = ui["task_id"]
        parent_id = ui.get("parent_step_id")
        question_seq: int | None = None
        if parent_id:
            question = get_step(parent_id)
            if question is not None:
                if question.get("parent_step_id"):
                    # Verifier question (kind=question, parent = the rejected
                    # direct step): the direct step re-runs, so the loop must
                    # resume AT its 0-based plan position (parent seq - 1).
                    parent = get_step(question["parent_step_id"])
                    question_seq = int(parent["seq"]) - 1 if parent else None
                else:
                    # Plan question: the question step itself is consumed —
                    # resume at the next plan position.
                    question_seq = int(question["seq"])
                if question["status"] in ("pending", "awaiting_user"):
                    update_step(parent_id, status="passed", finished_at=_now_iso())
        if question_seq is None:
            # No linked question row — advance past the current pointer.
            task = get_task(task_id) or {}
            question_seq = int(task.get("next_step_index") or 0) + 1
        update_step(ui["id"], status="passed")
        self._preempt_running_task(task_id)
        # Plan question: resume at question_seq (past the consumed question).
        # Verifier question: resume at the direct step's plan position — it
        # re-runs with the answer in _user_answers_text.
        update_task(task_id, status="active", next_step_index=question_seq)
        self._publish_task_update(task_id)

    def _preempt_running_task(self, keep_task_id: str) -> None:
        """One active task globally: any OTHER active task returns to queued with
        its in-flight step aborted as ``preempted`` (spec §2 rule 6)."""
        for t in get_tasks_by_status("active"):
            if t["id"] == keep_task_id:
                continue
            running = get_running_step(t["id"])
            if running:
                update_step(
                    running["id"],
                    status="interrupted",
                    interrupt_reason="preempted",
                    finished_at=_now_iso(),
                )
            update_task(t["id"], status="queued", abort_reason="preempted")

    # ── Task run (spec §3 step loop) ──────────────────────────────────

    def _run_task(self, task: dict, gate_open: bool | None = None) -> None:
        """Run steps until a break condition (frozen / awaiting / subtask queued /
        terminal). Every direct attempt lands in the DB before the next one."""
        task_id = task["id"]
        task = get_task(task_id) or task
        if task["status"] == "frozen":
            if task.get("abort_reason") in ("answer_images", ATTACHMENT_TRANSCRIPT_REASON):
                # Attachment work is still running: either the answer's
                # image-description thread (the pending user_input row must NOT
                # be consumed until the descriptions are appended) or the
                # Whisper transcription of a request/answer audio (a dictated
                # task must not be planned before its text exists). A later
                # cycle resumes the task once the worker flips the status back.
                return
            # Resuming after a gate re-open: back to active before stepping.
            # The stale abort_reason goes with the freeze — a task that later
            # completes must not keep carrying «chat» (the live list column
            # rendered a finished task as still running).
            update_task(task_id, status="active", abort_reason=None)
            task["status"] = "active"

        # A user stop may have arrived while the task was still queued — honour
        # the flag BEFORE the plan phase so no LLM call is spent on it.
        if self._redis_flag(f"task:cancelled:{task_id}"):
            self._cancel_task(task)
            return

        plan = task.get("step_plan") or {}
        if not (plan.get("steps") if isinstance(plan, dict) else plan):
            # PLAN PHASE: decompose the request before any step can run.
            # Publish first so the panel switches to the planning stage (active,
            # total_steps=0) immediately — the phase lasts tens of seconds.
            self._publish_task_update(task_id)
            try:
                plan_status = self._run_plan_phase(task)
            except StepAborted:
                # A stop/cancel arrived while the planner was streaming (tens of
                # seconds) — the same clean user cancellation a direct step gets,
                # instead of an unhandled abort that killed the whole cycle.
                self._cancel_task(get_task(task_id) or task)
                return
            if plan_status != "ok":
                return
            task = get_task(task_id) or task
            # The plan just materialized — the conversation view needs it.
            self._publish_task_update(task_id)

        while True:
            current = get_task(task_id)
            if current is None or current["status"] not in ("active", "frozen"):
                break  # awaiting / cancelled / terminal — stop the loop
            task = current
            plan = task.get("step_plan") or {}
            steps = plan.get("steps", []) if isinstance(plan, dict) else plan
            idx = int(task.get("next_step_index") or 0)

            replanned = int(plan.get("replanned_upto") or 0) if isinstance(plan, dict) else 0
            if idx > replanned and not self._review_due(task, idx, replanned):
                # No new fact since the last review: skip the model call and
                # advance the marker, so a long plan is not re-reviewed after
                # every single passing step.
                plan_dict = self._plan_dict(task)
                task = update_task(task_id, step_plan={**plan_dict, "replanned_upto": idx}) or task
                plan = task.get("step_plan") or {}
                steps = plan.get("steps", []) if isinstance(plan, dict) else plan
                replanned = idx
            if idx > replanned:
                # A step was consumed since the last review: the remaining plan
                # may need to change. Runs BEFORE the finalize check on purpose —
                # a plan whose steps are all consumed can still GROW (the user's
                # answer to a clarifying question is the new fact that adds the
                # work). The same three guards protect this model call as protect
                # a step start, so nothing runs outside the gate.
                blocked = self._step_start_blocked(task, gate_open)
                if blocked == "expired":
                    self._budget_expired(task)
                    return
                if blocked == "frozen":
                    update_task(task_id, status="frozen", abort_reason="chat")
                    return
                if blocked == "cancelled":
                    self._cancel_task(task)
                    return
                try:
                    task = self._replan_phase(task, idx)
                except StepAborted:
                    self._cancel_task(get_task(task_id) or task)
                    return
                except Exception as e:
                    # A review failure is never a task failure: keep the plan.
                    logger.warning(f"task {task_id}: plan review failed ({e}) — plan kept")
                    task = get_task(task_id) or task
                plan = task.get("step_plan") or {}
                steps = plan.get("steps", []) if isinstance(plan, dict) else plan
                idx = int(task.get("next_step_index") or 0)
                if self._redis_flag(f"task:cancelled:{task_id}"):
                    self._cancel_task(task)
                    return

            if idx >= len(steps):
                self._finalize(task)
                return

            # Budget check before every step start (spec rule).
            if float(task.get("accumulated_exec_seconds") or 0.0) >= float(
                self._cfg("TASK_TOTAL_BUDGET_S", TASK_TOTAL_BUDGET_S)
            ):
                self._budget_expired(task)
                return

            step = steps[idx]
            subtask_row = None
            if str(step.get("tool", "llm")) in _SUBTASK_TOOLS:
                subtask_row = self._step_row_for(task_id, idx, step)
                if subtask_row["status"] not in ("subtask_queued", "subtask_running"):
                    subtask_row = None

            # Per-step gate (spec §2 point 2): it guards STARTING work. A media
            # subtask that is already queued/running IS the task's own GPU/queue
            # work — RLM keeps is_gpu_busy() true for its whole run — so the
            # gate would freeze the task and the poll below would abort the very
            # subtask it is waiting for. Chat preemption of an in-flight subtask
            # arrives as the per-step cancel flag raised by the queue hook.
            if subtask_row is None and not self._gate_value(gate_open):
                update_task(task_id, status="frozen", abort_reason="chat")
                return

            # Task cancelled via API stop (Task 9 sets the Redis flag).
            if self._redis_flag(f"task:cancelled:{task_id}"):
                self._cancel_task(task)
                return

            if step.get("user_input_expected"):
                self._ask_user(task, idx, step)
                return  # slot freed

            # Media/RLM subtask (Task 8): a fresh step is enqueued onto the
            # request queue; an already-enqueued one is driven to completion by
            # polling its result store. One peek per cycle — "hold" yields the
            # cycle to the executor loop (which re-checks gate/deferred/answers
            # and resumes polling), while "done" advances past the consumed step.
            if str(step.get("tool", "llm")) in _SUBTASK_TOOLS:
                if subtask_row is not None:
                    if self._poll_subtask(task, idx, subtask_row, gate_open=gate_open) in ("stop", "hold"):
                        return  # interrupted (frozen) or still running — release the cycle
                    # Consumed — publish so the finished step lands in the
                    # conversation view immediately (previously every subtask
                    # step appeared at once when the whole task completed).
                    self._publish_task_update(task_id)
                    continue  # consumed — re-read the loop state for the next step
                # Deterministic continuity guard (spec §3): the sheet exists
                # before the first generated image. Runs inline (direct LLM
                # call, no GPU lock); after it the gate/cancel state is
                # re-checked like for a regular step, because the extraction
                # takes tens of seconds.
                if str(step.get("tool", "llm")) == "image_gen":
                    self._ensure_visual_bible(task, merge=_bible_has_content(task.get("visual_bible")))
                    task = get_task(task_id) or task
                    if self._redis_flag(f"task:cancelled:{task_id}"):
                        self._cancel_task(task)
                        return
                    if not self._gate_value(gate_open):
                        update_task(task_id, status="frozen", abort_reason="chat")
                        return
                self._enqueue_subtask(task, idx, step, gate_open)
                # The queued step must reach the view now, not on the next cycle.
                self._publish_task_update(task_id)
                return  # the queue owns it now — polling resumes on the next cycle

            if self._execute_direct(task, idx, step) == "stop":
                return
            # The step just finished (result + metadata persisted) — publish so
            # the conversation view fills in while the task keeps running
            # (previously everything arrived at once when the task completed).
            self._publish_task_update(task_id)

    # ── Plan phase ────────────────────────────────────────────────────

    def _task_image_parts(self, task: dict) -> list[dict[str, str]]:
        """The task's attached images as ``{data, name}`` vision parts.

        The stored paths live under the user's upload folder; a missing or
        unreadable file is skipped (the vision step answers over what arrived).
        Each part carries the image's own type — the stored ``file_type``, else
        the type of the file name — so a PNG is never sent as a JPEG.
        """
        app = self._require_app()
        parts: list[dict[str, str]] = []
        upload_folder = str(app.config.get("UPLOAD_FOLDER") or "")
        for img in task.get("images") or []:
            if not isinstance(img, dict):
                continue
            rel = str(img.get("file_path") or "")
            name = str(img.get("file_name") or "")
            if not rel or not upload_folder:
                continue
            path = os.path.realpath(os.path.join(upload_folder, rel))
            if not path.startswith(os.path.realpath(upload_folder) + os.sep) or not os.path.isfile(path):
                logger.warning(f"task {task.get('id')}: attached image missing on disk: {rel}")
                continue
            mime = str(img.get("file_type") or "")
            if not mime.startswith("image/"):
                mime = str(mimetypes.guess_type(name)[0] or "")
            if not mime.startswith("image/"):
                mime = "image/jpeg"
            try:
                with open(path, "rb") as fh:
                    parts.append({"data": f"data:{mime};base64," + base64.b64encode(fh.read()).decode(), "name": name})
            except OSError as e:
                logger.warning(f"task {task.get('id')}: attached image unread ({rel}): {e}")
        return parts

    def _read_media_bytes(self, media: dict) -> dict | None:
        """Re-read a stored media dict from disk (``_bytes`` filled, None on failure)."""
        app = self._require_app()
        rel = str(media.get("file_path") or "")
        upload_folder = str(app.config.get("UPLOAD_FOLDER") or "")
        if not rel or not upload_folder:
            return None
        path = os.path.realpath(os.path.join(upload_folder, rel))
        if not path.startswith(os.path.realpath(upload_folder) + os.sep) or not os.path.isfile(path):
            return None
        try:
            with open(path, "rb") as fh:
                loaded = dict(media)
                loaded["_bytes"] = fh.read()
                return loaded
        except OSError:
            return None

    def _delete_media_file(self, media: dict, user_id: str | None = None) -> None:
        """Best-effort removal of a losing candidate (strictly inside the upload folder).

        The file was counted against the user's storage quota when it was saved;
        removing it here releases exactly the same number of bytes.
        """
        app = self._require_app()
        rel = str(media.get("file_path") or "")
        upload_folder = str(app.config.get("UPLOAD_FOLDER") or "")
        if not rel or not upload_folder:
            return
        path = os.path.realpath(os.path.join(upload_folder, rel))
        if not path.startswith(os.path.realpath(upload_folder) + os.sep):
            return
        try:
            if os.path.isfile(path):
                size = int(media.get("file_size") or 0)
                if size <= 0:
                    size = os.path.getsize(path)
                os.remove(path)
                if user_id and size:
                    from app.db import update_user_storage

                    update_user_storage(user_id, -size)
        except OSError as e:
            logger.warning(f"could not remove losing candidate {rel}: {e}")

    def _prune_candidates(self, extra: dict, keep: dict | None, user_id: str | None = None) -> None:
        """Delete every stored candidate except the chosen artifact.

        Candidates accumulated on disk across retries; only the winner is
        displayed, so keeping the losers permanently burned the user's upload
        quota. The list in ``extra`` keeps the winner for best-effort metadata.
        """
        keep_path = str((keep or {}).get("file_path") or "")
        deleted: set[str] = set()
        kept: dict | None = None
        for candidate in extra.get("candidates") or []:
            if not isinstance(candidate, dict):
                continue
            path = str(candidate.get("file_path") or "")
            if keep_path and path == keep_path and kept is None:
                kept = candidate
                continue
            if path and path in deleted:
                continue
            if path:
                deleted.add(path)
            self._delete_media_file(candidate, user_id)
        extra["candidates"] = [kept] if kept else []

    def _finish_best_effort(
        self,
        task: dict,
        row: dict,
        idx: int,
        elapsed: float,
        result_text: str,
        extra: dict,
        checkpoint: dict | None = None,
    ) -> None:
        """All attempts failed: keep the candidate closest to the task (best effort)."""
        task_id = task["id"]
        candidates = [
            c for c in (extra.get("candidates") or [])
            if isinstance(c, dict) and c.get("file_path")
        ]
        if not candidates:
            lang = task.get("lang") or "ru"
            # A text step never has a candidate, so the image wording would
            # describe something that was never attempted. The msgid is written
            # at the call site on purpose: pybabel extracts literals only, so a
            # message chosen into a variable ships in English.
            if str(row.get("tool") or "") in _MEDIA_TOOLS:
                message = _tr("no media file was produced by any attempt", lang=lang)
            else:
                message = _tr("the step did not pass verification", lang=lang)
            self._end_step(
                task_id,
                row["id"],
                status="failed",
                exec_seconds=elapsed,
                last_error=f"⚠️ {message}",
                checkpoint_result=str((checkpoint or {}).get("explanation") or ""),
                checkpoint_verdict=False if checkpoint else None,
            )
            self._clear_task_stage(task)
            update_task(task_id, next_step_index=idx + 1)
            return
        winner = max(candidates, key=_candidate_key)
        winner_media = {
            key: winner[key]
            for key in ("file_path", "file_name", "file_type", "file_size")
            if winner.get(key)
        }
        merged = {
            **extra,
            "media": winner_media,
            "best_effort": True,
            "best_effort_count": len(candidates),
            # The winner may be the image the validator had already accepted
            # (the optional polish was rejected). The UI labels that honestly
            # instead of calling it «best of N attempts».
            "best_effort_accepted": bool(winner.get("verdict")),
        }
        self._prune_candidates(merged, winner, task.get("user_id"))
        self._end_step(
            task_id,
            row["id"],
            status="passed",
            exec_seconds=elapsed,
            result=result_text,
            checkpoint_result=str(winner.get("explanation") or ""),
            checkpoint_verdict=bool(winner.get("verdict")),
            extra=merged,
        )
        self._clear_task_stage(task)
        logger.info(
            "task %s step %d: all attempts failed — keeping the best candidate (score=%s, %d total)",
            task_id,
            idx + 1,
            winner.get("score"),
            len(candidates),
        )
        update_task(task_id, next_step_index=idx + 1)

    def _should_polish_accepted(
        self,
        row: dict,
        checkpoint: dict,
        previous_extra: dict,
        current_kind: str,
        media: dict,
    ) -> bool:
        """One corrective edit after an image the validator already accepted.

        Minor style/lighting/detail mismatches used to be only recorded: the
        step passed and the picture was kept. A single polish edit is worth
        trying, then the best of all candidates wins if it is rejected.
        """
        if current_kind != "gen" or previous_extra.get("polish_used"):
            return False
        if str(row.get("tool") or "") not in ("image_gen", "image_edit"):
            return False
        if not media.get("file_path") or not str(media.get("file_type") or "").startswith("image/"):
            return False
        if checkpoint.get("verdict") is not True:
            return False
        severity = str(checkpoint.get("severity") or "").lower()
        return severity == "minor" or bool(_minor_mismatches(checkpoint))

    def _prior_step_media(self, task_id: str, idx: int, source_seq: int | None = None) -> dict | None:
        """The ``extra.media`` artifact of ONE prior step (an image file).

        Default (no ``source_seq``): the LATEST image artifact saved by a step
        before plan position ``idx``. With ``source_seq``: exactly the named
        producer step's artifact — the planner binds a media step to its source
        (``source_step`` in the plan), so a task with several image artifacts
        can address each one (two video steps must animate DIFFERENT images).

        ``None`` when no such artifact exists (the caller decides: a bound
        media step is skipped, image_edit without a binding fails, an unbound
        video_gen falls back to text-to-video)."""
        best: tuple[int, dict[str, Any]] | None = None
        for r in get_task_steps(task_id):
            seq = int(r.get("seq") or 0)
            if seq > idx or (source_seq is not None and seq != source_seq):
                continue
            media = (r.get("extra") or {}).get("media") or {}
            file_type = str(media.get("file_type") or "")
            rel = str(media.get("file_path") or "")
            if not rel or not file_type.startswith("image/"):
                continue
            if best is None or seq > best[0]:
                best = (seq, media)
        if best is None:
            return None
        media = dict(best[1])
        app = self._require_app()
        upload_folder = str(app.config.get("UPLOAD_FOLDER") or "")
        if not upload_folder:
            return None
        path = os.path.realpath(os.path.join(upload_folder, str(media.get("file_path") or "")))
        if not path.startswith(os.path.realpath(upload_folder) + os.sep) or not os.path.isfile(path):
            logger.warning(f"task {task_id}: prior step image missing on disk: {media.get('file_path')}")
            return None
        try:
            with open(path, "rb") as fh:
                media["_bytes"] = fh.read()
        except OSError as e:
            logger.warning(f"task {task_id}: prior step image unread ({media.get('file_path')}): {e}")
            return None
        return media

    def _media_to_raw_base64(self, media: dict) -> str:
        """Raw base64 (no ``data:`` prefix) of a ``_prior_step_media`` result.

        Every consumer decodes the payload itself: the LTX wrapper calls
        ``base64.b64decode`` and the edit pipeline takes the bytes only. A
        ``data:`` prefix here broke the video step with "Incorrect padding"."""
        return base64.b64encode(media["_bytes"]).decode()

    def _prior_step_media_image(self, task_id: str, idx: int, source_seq: int | None = None) -> str | None:
        """Raw base64 of a prior step's image artifact (``source_step`` aware).

        The video_gen sub-task animates the image a previous step produced (the
        image_edit/image_gen artifact lives in that step's ``extra.media``);
        ``None`` when no prior step saved an image (text-to-video then).
        """
        media = self._prior_step_media(task_id, idx, source_seq=source_seq)
        return self._media_to_raw_base64(media) if media is not None else None

    def _source_reference(self, task_id: str, row: dict, task: dict) -> str:
        """The expected content of a media step: its declared source step's result.

        A source that produced an artifact is described by its inspector (what
        is actually drawn); a text source contributes its text. The step's own
        goal and criterion travel to the verifier as separate fields, so a long
        multi-part source can never truncate them away.
        """
        seq = int(row.get("seq") or 0)
        # ``source_step`` is a PLAN field: the step row does not carry it.
        plan = self._plan_dict(task)
        plan_step: dict[str, Any] = next(
            (s for s in plan.get("steps") or [] if int(s.get("seq") or 0) == seq),
            {},
        )
        source_seq = _valid_source_step(plan_step.get("source_step"), seq)
        text = self._source_step_text(task_id, source_seq, lang=task.get("lang") or "ru", prefer_artifact=True)
        # The step draws ONE part of a possibly multi-part source: hand the
        # verifier the fragment the goal/criteria name, not every scene.
        from app.tasks.continuity import select_relevant_fragment

        fragment = select_relevant_fragment(
            text,
            str(row.get("goal") or ""),
            str(row.get("checkpoint_criteria") or ""),
            cap=REFERENCE_MAX_CHARS,
        )
        return fragment.strip()

    def _source_step_text(
        self,
        task_id: str,
        source_seq: int | None,
        lang: str = "ru",
        prefer_artifact: bool = False,
    ) -> str:
        """The declared source step's content, as text.

        A media step names the step it materializes (``source_step``). Its
        content is that step's result text, or — when the source produced only
        an artifact — the inspector's description of that artifact. With
        ``prefer_artifact`` the description wins even when the source also has a
        result (a media step's stored result is its own prompt echo, not what is
        actually drawn). "" when nothing is available.
        """
        if source_seq is None:
            return ""
        app = self._require_app()
        cap = int(app.config.get("MEDIA_CONTEXT_CHARS") or 16000)
        for r in get_task_steps(task_id):
            if int(r.get("seq") or 0) != source_seq:
                continue
            text = _clean_step_result(str(r.get("result") or "").strip())
            if text and not prefer_artifact:
                return text[:cap]
            media = (r.get("extra") or {}).get("media") or {}
            inspector = get_inspector(str(r.get("tool") or ""))
            description = ""
            if inspector and media.get("file_path"):
                description = self._describe_source_artifact(task_id, inspector, media, lang)
            if description:
                return description[:cap]
            return text[:cap]
        return ""

    def _describe_source_artifact(self, task_id: str, inspector, media: dict, lang: str) -> str:
        """Describe a source step's artifact and charge the verifier budget."""
        app = self._require_app()
        description, seconds = inspector(app, media, lang, preview_data="")
        if seconds:
            self._add_budget(task_id, seconds)
        return str(description or "").strip()

    def _describe_step_image(self, media: dict, lang: str, preview_data: str = "") -> tuple[str, float]:
        """Describe a media step's produced artifact for the checkpoint verifier.

        The verifier call is text-only (the reasoning model), so a picture has
        to become text first. The inspector itself lives in the artifact
        registry (``app.tasks.artifacts``), keyed by step type, so a new
        artifact type is a registry entry rather than a branch here.
        """
        app = self._require_app()
        return describe_image_artifact(app, media, lang, preview_data)

    def _camera_rooms(self, task: dict) -> list[str]:
        """The user's accessible camera room names (empty when cameras are off)."""
        try:
            app = self.app
            if app is None:
                raise AttributeError("TaskExecutor has no app bound")
            cam = app.modules.get("cam")
            if cam is None or not getattr(cam, "available", False):
                return []
            rooms = cam.get_available_rooms(task.get("user_id") or "")
            return sorted(str(n) for n in (rooms or {}).values())
        except Exception as e:
            logger.warning(f"camera rooms not resolved for task {task.get('id')}: {e}")
            return []

    def _audit_plan_if_needed(
        self,
        task: dict,
        plan: dict,
        planner_params: dict[str, str],
        cancel_check,
        lang: str,
        status_callback=None,
    ) -> tuple[dict, dict | None]:
        """Pre-flight audit: an ``llm`` enumeration step must not replace the source.

        Runs only for document plans with an ``llm`` step (see
        ``_plan_needs_audit``). A failed or unparsable audit is advisory — the
        plan proceeds. An invalid audit re-runs the planner once with the
        auditor's reason; a still-unusable retry keeps the original plan. One
        extra reasoning call per audited plan; the retry is spent only on a
        real violation.
        """
        if not _plan_needs_audit(task, plan):
            return plan, None
        app = self._require_app()
        task_id = task.get("id") or ""
        from app.utils import format_prompt

        audit_params = {
            "task_request": _request_text(task),
            "attachments_section": _attachments_section(task, lang),
            "capabilities_section": _capabilities_section(
                deep_analysis=bool(task.get("deep_analysis")),
                camera_rooms=self._camera_rooms(task),
                has_images=bool(task.get("images")),
                lang=lang,
                app=app,
            ),
            "document_tool_rule": _document_tool_rule_and_note(task, lang)[0],
            "response_language": _response_language_name(lang),
            "plan_text": _render_plan_for_audit(plan),
            "current_time": get_current_time_in_timezone(app) or "",
        }
        with app.app_context():
            prompt = format_prompt("task_plan_audit.template", audit_params, lang=lang)
        if not prompt:
            logger.warning(f"task {task_id}: plan audit template unavailable — plan kept")
            return plan, None

        start = time.monotonic()
        try:
            raw, usage = _run_planner_full(
                app, prompt, cancel_check, lang, temperature=0, status_callback=status_callback
            )
        except StepAborted:
            raise
        except Exception as e:
            logger.warning(f"task {task_id}: plan audit call failed ({e}) — plan kept")
            return plan, {
                "exec_seconds": round(time.monotonic() - start, 2),
                "valid": None,
                "reason": str(e)[:300],
            }
        audit_seconds = round(time.monotonic() - start, 2)
        verdict = _parse_plan_audit(raw)
        if verdict is None:
            logger.warning(f"task {task_id}: plan audit reply unusable — plan kept")
            return plan, {"usage": usage, "exec_seconds": audit_seconds, "valid": None, "reason": "audit reply unusable"}
        if verdict["valid"]:
            logger.info(f"task {task_id}: plan audit passed")
            return plan, {"usage": usage, "exec_seconds": audit_seconds, "valid": True, "reason": ""}

        reason = verdict.get("reason") or "the plan enumerates document items without reading the document"
        logger.info(f"task {task_id}: plan audit rejected the plan: {reason[:300]}")
        with app.app_context():
            audit_section = (
                format_prompt(
                    "task_plan_audit_retry.template",
                    {"reason": reason, "plan": _render_plan_for_audit(plan)},
                    lang=lang,
                )
                or ""
            )
            retry_prompt = format_prompt(
                "task_plan.template",
                {**planner_params, "plan_audit_section": audit_section},
                lang=lang,
            )
        if not retry_prompt:
            return plan, {
                "usage": usage,
                "exec_seconds": audit_seconds,
                "valid": False,
                "reason": reason,
                "retried": False,
            }

        retry_start = time.monotonic()
        try:
            raw2, usage2 = _run_planner_full(
                app, retry_prompt, cancel_check, lang, temperature=0, status_callback=status_callback
            )
        except StepAborted:
            raise
        except Exception as e:
            logger.warning(f"task {task_id}: audited planner retry failed ({e}) — original plan kept")
            return plan, {
                "usage": usage,
                "exec_seconds": audit_seconds + round(time.monotonic() - retry_start, 2),
                "valid": False,
                "reason": reason,
                "retried": False,
            }
        retry_seconds = round(time.monotonic() - retry_start, 2)
        retry_plan = _parse_plan(raw2)
        merged_usage = _merge_usage(usage, usage2)
        if retry_plan is None:
            logger.warning(f"task {task_id}: audited planner retry unparseable — original plan kept")
            return plan, {
                "usage": merged_usage,
                "exec_seconds": audit_seconds + retry_seconds,
                "valid": False,
                "reason": reason,
                "retried": False,
            }
        logger.info(
            f"task {task_id}: plan audit rewrite accepted ({len(retry_plan.get('steps') or [])} steps)"
        )
        return retry_plan, {
            "usage": merged_usage,
            "exec_seconds": audit_seconds + retry_seconds,
            "valid": False,
            "reason": reason,
            "retried": True,
        }

    def _run_plan_phase(self, task: dict) -> str:
        """Planner call → parse → step rows. Returns "ok" or "failed"."""
        app = self._require_app()
        task_id = task["id"]
        lang = task.get("lang") or "ru"
        document_tool_rule, deep_note = _document_tool_rule_and_note(task, lang)
        request_text = _request_text(task)
        attachments = _attachments_section(task, lang)
        params = {
            "task_request": request_text,
            "capabilities_section": _capabilities_section(
                deep_analysis=bool(task.get("deep_analysis")),
                camera_rooms=self._camera_rooms(task),
                has_images=bool(task.get("images")),
                lang=lang,
                app=app,
            ),
            "slm_facts": recall_slm_facts(app, request_text, task.get("user_id") or "", lang),
            "response_language": _response_language_name(lang),
            "deep_analysis_note": deep_note,
            "document_tool_rule": document_tool_rule,
            "current_time": get_current_time_in_timezone(app) or "",
            "attachments_section": attachments,
            "document_library": _document_library_text(str(task.get("user_id") or "")),
            "plan_audit_section": "",
            "skills_catalog": _skills_catalog(lang),
        }
        from app.utils import format_prompt

        with app.app_context():
            prompt = format_prompt("task_plan.template", params, lang=lang)
        if not prompt:
            self._fail_task(task_id, lang, _MSG_PLAN_TEMPLATE_UNAVAILABLE)
            return "failed"

        # The planner streams for tens of seconds — a UI/API stop arriving
        # mid-plan must take effect at once (spec §2: the button marks the
        # running step), so the cancel flag is checked between chunks. The
        # live stage line mirrors the chat's reasoning stages: model load
        # (the long JIT cold load) → the plan itself → cleared.
        from app.tasks.events import publish_task_stage

        def _on_model_loaded(phase: str) -> None:
            if phase == "generating":
                publish_task_stage(app, task, "making_plan")

        cancel_check = lambda: self._redis_flag(f"task:cancelled:{task_id}")  # noqa: E731
        if not _model_ready("reasoning"):
            publish_task_stage(app, task, _load_stage())
        start = time.monotonic()
        try:
            plan = None
            raw, usage = "", {}
            attempts = 0
            # Three attempts, not two: an empty reply is a known transient of the
            # reasoning model (thinking-only output, measured 2026-11-27: 0 chars
            # twice, and the task died before its first step).
            for _attempt in range(3):
                raw = _run_planner(app, prompt, cancel_check, lang, status_callback=_on_model_loaded)
                usage = _planner_usage()
                attempts = _attempt + 1
                plan = _parse_plan(raw)
                if plan is not None:
                    break
                # One retry before giving up (transient planner noise); the
                # model is already loaded and the header shows the LAST call's
                # totals (each attempt re-bills the prompt).
            audit_meta = None
            if plan is not None:
                try:
                    plan, audit_meta = self._audit_plan_if_needed(
                        task, plan, params, cancel_check, lang, _on_model_loaded
                    )
                except StepAborted:
                    raise
                except Exception as e:
                    # The audit is advisory: an unexpected auditor failure must
                    # never block a task whose plan is otherwise usable.
                    logger.warning(f"task {task_id}: plan audit skipped after an error ({e})")
                    audit_meta = None
                if audit_meta and audit_meta.get("usage"):
                    usage = _merge_usage(usage, audit_meta["usage"]) or usage
            if plan is not None:
                plan = _sanitize_media_plan_goals(plan, lang)
            planner_meta: dict[str, Any] = {
                "exec_seconds": round(time.monotonic() - start, 2),
                "usage": {
                    "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                    "completion_tokens": int(usage.get("completion_tokens") or 0),
                },
            }
            if audit_meta:
                planner_meta["audit"] = {
                    "valid": audit_meta.get("valid"),
                    "reason": str(audit_meta.get("reason") or "")[:500],
                    "retried": bool(audit_meta.get("retried")),
                }
        finally:
            publish_task_stage(app, task, None)
        # The planner is a real model call (tens of seconds on a JIT load); its
        # seconds belong in the task total, not only in the plan message header.
        self._add_budget(task_id, float(planner_meta["exec_seconds"]))
        if plan is None:
            # Diagnostic: without the raw reply there is no way to tell a
            # genuinely unusable answer from one mangled by the output filters
            # (2026-10-16: `_strip_generic_reasoning()` cut a valid JSON plan at
            # a marker-like goal phrase and the task failed as unplannable).
            logger.warning(
                "task %s: planner reply unparseable after %d attempt(s) (%d chars); raw head=%r",
                task_id,
                attempts,
                len(raw or ""),
                (raw or "")[:300],
            )
            plan = _fallback_plan(task)
            logger.warning(f"task {task_id}: planner returned nothing usable — degrading to a single answer step")

        # Deep Analysis toggle at submit time: if the user turned on 🔬 but the
        # planner omitted the rlm step, append it now (idempotent). The note in
        # the planner prompt is advisory; we enforce the contract here.
        if task.get("deep_analysis"):
            has_rlm = any(isinstance(s, dict) and str(s.get("tool") or "") == "rlm" for s in (plan.get("steps") or []))
            if not has_rlm:
                from flask_babel import force_locale
                from flask_babel import gettext as _

                with force_locale(lang):
                    criteria = _("the analysis contains the concrete data from the documents that answers the request")
                goal = str(plan.get("task_request") or task.get("title") or "")
                seq = len(plan.get("steps") or []) + 1
                plan.setdefault("steps", []).append(
                    {
                        "seq": seq,
                        "goal": goal,
                        "tool": "rlm",
                        "checkpoint_criteria": criteria,
                        "user_input_expected": False,
                    }
                )
                logger.info(f"task {task_id}: forced rlm step (seq {seq}) — deep-analysis toggle ON at submit time")

        # Keep the user's original request as the title — the planner's own
        # title (an LLM rephrase like answering-the-question) never overwrites it. ``plan_meta`` carries the chat-style
        # header of the plan message itself (model + real tokens + duration).
        config = get_model_config("reasoning") or {}
        plan_meta = {
            "model_name": str(config.get("model_name") or ""),
            "model_type": "reasoning",
            **planner_meta,
        }
        # `task_request` is the person's own words, carried in the plan so every later
        # stage (steps, reviews, the final answer) reads the same goal. A scheduler-run
        # task has a short title for the list and its full goal here; dropping the field
        # on save would make the next review plan by the label.
        request_text = _request_text(task)
        fields: dict[str, Any] = {
            "step_plan": {**plan, "task_request": request_text, "plan_meta": plan_meta},
            "next_step_index": 0,
        }
        update_task(task_id, **fields)
        self._create_plan_step_rows(task_id, plan["steps"])
        return "ok"

    # ── Plan review (dynamic plan correction, part C) ─────────────────

    def _replan_params(self, task: dict, idx: int, lang: str) -> dict[str, str]:
        """Template variables for the plan review (see ``_replan_phase``).

        ``remaining_plan`` is numbered by GLOBAL plan position so the reviewer
        and the JSON it returns share one numbering (an empty block means the
        plan is exhausted — the reviewer may still add work).
        """
        app = self._require_app()
        plan = task.get("step_plan") or {}
        steps = plan.get("steps", []) if isinstance(plan, dict) else (plan or [])
        tail = [s for s in (steps or [])[idx:] if isinstance(s, dict)]
        remaining = "\n".join(
            f"{idx + i + 1}. [{s.get('tool', 'llm')}] {s.get('goal', '')}" for i, s in enumerate(tail)
        )
        document_tool_rule, deep_note = _document_tool_rule_and_note(task, lang)
        return {
            "task_request": _request_text(task),
            "response_language": _response_language_name(lang),
            "results_digest": _recent_results_digest(task["id"]),
            "user_answers": self._user_answers_text(task["id"]),
            "remaining_plan": remaining,
            "capabilities_section": _capabilities_section(
                deep_analysis=bool(task.get("deep_analysis")),
                camera_rooms=self._camera_rooms(task),
                has_images=bool(task.get("images")),
                lang=lang,
                app=app,
            ),
            "attachments_section": _attachments_section(task, lang),
            "document_tool_rule": document_tool_rule,
            "deep_analysis_note": deep_note,
            "current_time": get_current_time_in_timezone(app) or "",
        }

    def _review_due(self, task: dict, idx: int, replanned: int) -> bool:
        """Does the consumed step justify a plan review?

        A failed/skipped step and a fresh user answer always do, and so does an
        exhausted plan (it may still grow). An ordinary passing step only every
        ``TASK_REPLAN_EVERY_N`` steps — reviewing after every step was the main
        source of endless «Plan updated» notices.
        """
        raw_plan = task.get("step_plan")
        plan: dict[str, Any] = raw_plan if isinstance(raw_plan, dict) else {}
        steps = plan.get("steps") or []
        if idx >= len(steps):
            return True
        last = next((r for r in get_task_steps(task["id"]) if int(r.get("seq") or 0) == idx), None)
        if last is not None and (
            last.get("status") in ("failed", "skipped")
            or last.get("kind") in ("question", "user_input")
            # Information-producing steps are the ones that discover new work
            # (scenes, facts, sources) — review them every time. Media steps
            # only materialize an already-known part, so they use the counter.
            or str(last.get("tool") or "") in ("llm", "rlm", "rag", "search", "crawl", "history")
        ):
            return True
        every = max(1, int(self._cfg("TASK_REPLAN_EVERY_N", 3)))
        return (idx - replanned) >= every

    def _step_start_blocked(self, task: dict, gate_open: bool | None = None) -> str | None:
        """The same three guards a step start gets, for the plan review."""
        task_id = task["id"]
        if float(task.get("accumulated_exec_seconds") or 0.0) >= float(
            self._cfg("TASK_TOTAL_BUDGET_S", TASK_TOTAL_BUDGET_S)
        ):
            return "expired"
        if not self._gate_value(gate_open):
            return "frozen"
        if self._redis_flag(f"task:cancelled:{task_id}"):
            return "cancelled"
        return None

    def _unknown_tool_from_failure(self, task_id: str, idx: int) -> str:
        """The invented tool name when step ``idx`` failed on it, else ``""``."""
        row = next((r for r in get_task_steps(task_id) if int(r.get("seq") or 0) == idx), None)
        error = str((row or {}).get("last_error") or "")
        if _UNKNOWN_CHAT_TOOL_MARKER not in error:
            return ""
        match = re.search(r"tool ['\"]([^'\"]+)['\"] is not in the chat catalogue", error)
        return match.group(1) if match else ""

    def _unanswerable_question_after_unknown_tool(self, task_id: str, idx: int, todo: list[dict]) -> bool:
        """Would the review hand the user a question no answer can resolve?

        Only the first new step counts: it is the one that acts on the failure.
        A question further down the tail follows corrective work that may well
        resolve the name, and that question can be legitimate.
        """
        if not todo or not todo[0].get("user_input_expected"):
            return False
        return bool(self._unknown_tool_from_failure(task_id, idx))

    def _apply_replan(
        self, task: dict, idx: int, new_steps: list[dict], meta: dict | None = None, reason_explicit: bool = True
    ) -> dict:
        """Replace the plan tail from ``idx`` on; forward-only.

        ``steps[:idx]`` is copied verbatim — an executed step is immutable.

        A redo of the just-consumed step is NOT a new plan position: the
        reviewer repeats the goal word for word and the existing row is
        re-opened. Appending a duplicate made the plan carry the same goal
        twice and reset the attempt budget of a fresh row (a scene could be
        generated six times through two «steps»).
        """
        task_id = task["id"]
        plan = self._plan_dict(task)
        steps = list(plan.get("steps") or [])
        todo = list(new_steps)
        reopen_pos: int | None = None
        redo_cand: dict | None = None
        if idx > 0 and idx - 1 < len(steps) and todo and self._is_redo_of(steps[idx - 1], todo[0]):
            row = next((r for r in get_task_steps(task_id) if int(r["seq"]) == idx), None)
            if row and row.get("status") in ("failed", "skipped"):
                reopen_pos = self._reopen_redo(row, todo[0])
                if reopen_pos is not None:
                    redo_cand = todo[0]
            # Either way the reviewer's duplicate is never a new plan position.
            todo = todo[1:]
        # A paraphrase is not new work: drop any step that repeats an executed
        # one (same tool + same lemma set), and any duplicate inside the tail.
        # Without this a reviewer that keeps re-describing a finished scene
        # grew the plan and regenerated the same pictures.
        from app.tasks.continuity import goal_signature

        seen = {(goal_signature(str(s.get("goal") or "")), str(s.get("tool") or "")) for s in steps[:idx]}
        deduped: list[dict] = []
        for s in todo:
            key = (goal_signature(str(s.get("goal") or "")), str(s.get("tool") or ""))
            if key in seen:
                logger.info("task %s: replan dropped a duplicate of an executed step: %s", task_id, s.get("goal"))
                continue
            seen.add(key)
            deduped.append(s)
        todo = deduped
        # Defence in depth: both plan parsers reject a ``chat_tool`` step with
        # no ``extra.tool``, but a redo/replan path can still carry one from an
        # older row. It fails at execution with «tool '' is not in the chat
        # catalogue» and costs an attempt (measured 2026-12-07, G09). Keep the
        # plan rather than install a step that cannot run.
        unrunnable = [
            s
            for s in todo
            if str(s.get("tool") or "") == "chat_tool"
            and not str((s.get("extra") or {}).get("tool") or "").strip()
        ]
        if unrunnable:
            logger.warning("task %s: replan proposed a chat_tool step without extra.tool — plan kept", task_id)
            return update_task(task_id, step_plan={**plan, "replanned_upto": idx}) or task
        if self._unanswerable_question_after_unknown_tool(task_id, idx, todo):
            # Measured 2026-11-27: the planner invented "network_check", both steps
            # failed on it, and the reviewer answered with "how should the report be
            # finished, the network tools are unavailable?" — a question the user
            # cannot answer, because the tool list is not theirs to change. The
            # reviewer had the catalogue and did not use it, so the task ends here
            # with the reason instead of waiting for an answer that cannot come.
            lang = task.get("lang") or "ru"
            self._fail_task(
                task_id,
                lang,
                _MSG_UNKNOWN_PLANNED_TOOL.format(tool=self._unknown_tool_from_failure(task_id, idx)),
            )
            self._publish_task_update(task_id)
            return get_task(task_id) or task
        if not todo and reopen_pos is None and not new_steps and not reason_explicit:
            # No steps AND no stated reason: treat the review as unusable.
            logger.info("task %s: replan produced no new steps and no reason — plan kept", task_id)
            return update_task(task_id, step_plan={**plan, "replanned_upto": idx}) or task
        if not todo and reopen_pos is None:
            # The reviewer explicitly said nothing remains (or its only proposal
            # was a duplicate of an executed / exhausted redo step): close the
            # plan at the executed prefix so the task can finalize instead of
            # carrying work the reviewer already cancelled.
            merged = list(steps[:idx])
            for pos, s in enumerate(merged):
                s["seq"] = pos + 1
            from app.tasks.store import delete_pending_steps_after

            delete_pending_steps_after(task_id, idx)
            revisions = list(plan.get("revisions") or [])
            revisions.append({"upto": idx, "total": len(merged)})
            update_task(
                task_id,
                step_plan={**plan, "steps": merged, "replanned_upto": idx, "revisions": revisions},
            )
            logger.info(f"task {task_id}: replan left no tail — plan closed at {len(merged)} steps")
            self._publish_task_update(task_id)
            return get_task(task_id) or task
        max_steps = int(self._cfg("TASK_MAX_STEPS", 40))
        if len(steps[:idx]) + len(todo) > max_steps:
            logger.warning(
                "task %s: replan would grow the plan to %d steps (limit %d) — plan kept",
                task_id,
                len(steps[:idx]) + len(todo),
                max_steps,
            )
            return update_task(task_id, step_plan={**plan, "replanned_upto": idx}) or task
        merged = list(steps[:idx]) + todo
        if reopen_pos is not None and redo_cand is not None:
            # The plan is what the next execution reads its arguments from, so a
            # corrected redo has to land here as well as on the row (see
            # ``_reopen_redo``). Without this the plan kept the arguments that had
            # already failed, and the redo failed the same way.
            reopened = dict(merged[reopen_pos])
            for field in ("goal", "checkpoint_criteria", "extra"):
                value = redo_cand.get(field)
                if value:
                    reopened[field] = value
            merged[reopen_pos] = reopened
        for pos, s in enumerate(merged):
            s["seq"] = pos + 1
        # Renumbering can turn a valid binding into a self-reference: the review
        # numbered step 5 as "6" and bound it to 5, the merge folded a redo and it
        # became step 5 pointing at itself. The writer then read no source and
        # refused with "nothing to write" (measured 2026-11-28).
        _clear_invalid_source_bindings(merged)
        from app.tasks.store import delete_pending_steps_after, move_extra_steps_after

        delete_pending_steps_after(task_id, idx)
        # The runtime appends the clarifying answer / the final summary ABOVE the
        # plan positions; move them out of the way of the grown tail first, or
        # the new step would take the answer's row (it is resolved by seq).
        move_extra_steps_after(task_id, idx, len(merged))
        self._create_plan_step_rows(task_id, todo, start_pos=idx, meta={})
        revisions = list(plan.get("revisions") or [])
        revisions.append({"upto": idx, "total": len(merged)})
        # Chat-style header of the notice, kept apart from the revisions list
        # (that list is a positional contract; the UI never walks it for meta).
        revision_meta = dict(plan.get("revision_meta") or {})
        if meta:
            revision_meta[str(idx)] = meta
        # Spec §6 replan safety: a rewrite that leaves pending generated-image
        # steps re-arms the sheet (new entities may exist that no card covers).
        pending_media = any(str(s.get("tool") or "") == "image_gen" for s in merged[idx:])
        update_task(
            task_id,
            step_plan={
                **plan,
                "steps": merged,
                "replanned_upto": idx,
                "revisions": revisions,
                **({"revision_meta": revision_meta} if revision_meta else {}),
            },
            **({"next_step_index": reopen_pos} if reopen_pos is not None else {}),
            **({"visual_bible_stale": True, "visual_bible_attempted": False} if pending_media else {}),
        )
        logger.info(f"task {task_id}: plan rewritten at index {idx} ({len(merged)} steps total)")
        self._publish_task_update(task_id)
        return get_task(task_id) or task

    @staticmethod
    def _is_redo_of(prev: dict | None, cand: dict) -> bool:
        """Is ``cand`` the reviewer's redo of the just-executed plan step?

        Exact normalized goal + the same tool: the reviewer is told to repeat a
        redo's goal word for word, so a paraphrase is a different step and is
        never folded into the previous one.
        """
        if not isinstance(prev, dict) or not isinstance(cand, dict):
            return False

        def norm(text: Any) -> str:
            return " ".join(str(text or "").split()).casefold()

        prev_goal = norm(prev.get("goal"))
        return (
            bool(prev_goal)
            and prev_goal == norm(cand.get("goal"))
            and str(prev.get("tool") or "") == str(cand.get("tool") or "")
        )

    def _reopen_redo(self, row: dict, cand: dict) -> int | None:
        """Re-open the failed row for a redo (no new plan position).

        Returns the plan position to resume from (``seq - 1``), or None when
        the redo budget is spent — a step that keeps failing must end failed
        rather than loop for ever behind a flat plan.
        """
        extra = dict(row.get("extra") or {})
        redos = int(extra.get("redos") or 0)
        redo_max = int(self._cfg("TASK_STEP_REDO_MAX", TASK_STEP_REDO_MAX))
        if redos >= redo_max:
            logger.warning(
                f"task step {row.get('seq')}: redo budget spent ({redos}/{redo_max}) — the repeated step is dropped"
            )
            return None
        extra["redos"] = redos + 1
        # The reviewer's rewrite is the fix, and its arguments are part of it: a
        # redo that kept the old empty `extra` asked for the tool "" again and
        # failed twice (measured 2026-11-28, "redo of a failed step re-opened"
        # followed by word-for-word the same refusal).
        cand_extra: dict[str, Any] = {}
        raw_extra = cand.get("extra")
        if isinstance(raw_extra, dict):
            cand_extra = dict(raw_extra)
        # The row's extra is partly runtime bookkeeping. A redo with an empty
        # candidate used to keep only that, losing the plan's `tool` and asking
        # for `""` again; the plan at this position is the authoritative copy
        # (measured 2026-12-07, G09).
        plan_extra: dict[str, Any] = {}
        try:
            task = get_task(str(row.get("task_id") or "")) or {}
            steps = self._plan_dict(task).get("steps") or []
            seq = int(row.get("seq") or 0)
            plan_step = next(
                (s for s in steps if isinstance(s, dict) and int(s.get("seq") or 0) == seq),
                None,
            )
            if isinstance(plan_step, dict):
                raw_plan_extra = plan_step.get("extra")
                if isinstance(raw_plan_extra, dict):
                    plan_extra = dict(raw_plan_extra)
        except Exception:
            plan_extra = {}
        update_step(
            row["id"],
            status="pending",
            result="",
            last_error="",
            attempts=0,
            goal=str(cand.get("goal") or row.get("goal") or ""),
            checkpoint_criteria=str(cand.get("checkpoint_criteria") or row.get("checkpoint_criteria") or ""),
            extra={**plan_extra, **extra, **cand_extra},
        )
        logger.info(f"task step {row.get('seq')}: redo of a failed step re-opened (redo {redos + 1}/{redo_max})")
        return int(row["seq"]) - 1

    def _plan_dict(self, task: dict) -> dict:
        """The task's step_plan as a dict (tolerant of the legacy list form)."""
        plan = task.get("step_plan") or {}
        return plan if isinstance(plan, dict) else {"steps": list(plan or [])}

    def _replan_phase(self, task: dict, idx: int) -> dict:
        """Review the remaining plan against what the executed steps produced.

        Never raises for a soft failure: an unusable reply is a «no change» and
        the task runs on. ``StepAborted`` (a user stop inside the streaming call)
        propagates to the caller, which cancels the task.
        """
        app = self._require_app()
        task_id = task["id"]
        lang = task.get("lang") or "ru"
        revisions = list(self._plan_dict(task).get("revisions") or [])
        max_revisions = int(self._cfg("TASK_MAX_REVISIONS", 8))
        if len(revisions) >= max_revisions:
            logger.info(
                "task %s: plan revision limit reached (%d/%d) — review skipped, plan frozen",
                task_id,
                len(revisions),
                max_revisions,
            )
            return update_task(task_id, step_plan={**self._plan_dict(task), "replanned_upto": idx}) or task
        params = self._replan_params(task, idx, lang)
        from app.utils import format_prompt

        with app.app_context():
            prompt = format_prompt("task_replan.template", params, lang=lang)
        if not prompt:
            logger.warning(f"task {task_id}: re-planner template unavailable — plan kept")
            return update_task(task_id, step_plan={**self._plan_dict(task), "replanned_upto": idx}) or task

        from app.tasks.events import publish_task_stage

        def _on_model_loaded(phase: str) -> None:
            if phase == "generating":
                publish_task_stage(app, task, "making_plan")

        cancel_check = lambda: self._redis_flag(f"task:cancelled:{task_id}")  # noqa: E731
        if not _model_ready("reasoning"):
            publish_task_stage(app, task, _load_stage())
        start = time.monotonic()
        try:
            raw = _run_replan(app, prompt, cancel_check, lang, status_callback=_on_model_loaded)
        except StepAborted:
            raise
        except Exception as e:
            # A transport error in the review is not a task failure.
            logger.warning(f"task {task_id}: re-planner call failed ({e}) — plan kept")
            raw = ""
        finally:
            publish_task_stage(app, task, None)
        self._add_budget(task_id, round(time.monotonic() - start, 2))

        parsed = _parse_replan(raw, idx)
        if parsed is None:
            logger.warning(
                "task %s: re-planner reply unusable (%d chars); head=%r tail=%r",
                task_id,
                len(raw or ""),
                (raw or "")[:300],
                (raw or "")[-300:],
            )
            return update_task(task_id, step_plan={**self._plan_dict(task), "replanned_upto": idx}) or task
        if parsed.get("changed"):
            parsed["steps"] = _sanitize_media_plan_goals({"steps": parsed["steps"]}, lang)["steps"]
        if not parsed["changed"]:
            return update_task(task_id, step_plan={**self._plan_dict(task), "replanned_upto": idx}) or task
        if _same_plan_tail(self._plan_dict(task).get("steps"), idx, parsed["steps"]):
            logger.info(f"task {task_id}: plan review returned the same tail — plan kept")
            return update_task(task_id, step_plan={**self._plan_dict(task), "replanned_upto": idx}) or task
        logger.info(
            "task %s: plan review accepted (reason: %s)",
            task_id,
            str(parsed.get("reason") or "")[:200],
        )
        return self._apply_replan(
            task,
            idx,
            parsed["steps"],
            meta=dict(_LAST_REPLAN_META),
            reason_explicit=bool(parsed.get("reason_explicit", True)),
        )

    def _create_plan_step_rows(
        self, task_id: str, plan_steps: list[dict], start_pos: int = 0, meta: dict | None = None
    ) -> None:
        """Create one step row per plan position (kind per capability class).

        ``start_pos`` offsets the row seq for a plan rewrite (the tail starts at
        the current plan index). ``meta`` overrides the header metadata stamped
        on a question row (``None`` = the task's planner meta, the plan phase;
        ``{}`` = no header, a review-created question).
        """
        # The plan carries the planner's own header metadata (a reasoning
        # call): a plan-typed clarifying question (user_input_expected step)
        # borrows it so its message shows the model + tokens + time too.
        task = get_task(task_id) or {}
        if meta is None:
            plan_meta = (
                (task.get("step_plan") or {}).get("plan_meta") if isinstance(task.get("step_plan"), dict) else None
            )
        else:
            plan_meta = meta
        plan_meta = plan_meta if isinstance(plan_meta, dict) else {}
        for pos, s in enumerate(plan_steps or []):
            kind = self._step_kind(s)
            sid = add_step(
                task_id=task_id,
                seq=start_pos + pos + 1,
                kind=kind,
                goal=str(s.get("goal", "")),
                tool=str(s.get("tool", "")),
                checkpoint_criteria=str(s.get("checkpoint_criteria", "")),
                extra=s.get("extra") if isinstance(s.get("extra"), dict) else {},
            )
            if kind == "question" and (plan_meta.get("model_name") or plan_meta.get("usage")):
                update_step(
                    sid,
                    extra={
                        "model_name": str(plan_meta.get("model_name") or ""),
                        "model_type": "reasoning",
                        "usage": dict(plan_meta.get("usage") or {}),
                        "exec_seconds": float(plan_meta.get("exec_seconds") or 0.0),
                    },
                )

    @staticmethod
    def _step_kind(step: dict) -> str:
        """Row kind for a plan step: question (user input) / subtask (queue) / direct."""
        if step.get("user_input_expected"):
            return "question"
        if str(step.get("tool", "")) in _SUBTASK_TOOLS:
            return "subtask"
        return "direct"

    def _fail_task(self, task_id: str, lang: str, message: str) -> None:
        """Terminal failure with a localized ⚠️ error step (order per M3:
        error step persisted first, then the terminal status write)."""
        from app.llamacpp_client import _tr

        self._clear_running_step(task_id)
        add_final_step(task_id, f"⚠️ {_tr(message, lang=lang)}", status="failed")
        update_task(task_id, status="failed", completed_at=_now_iso())
        logger.error(f"task {task_id} failed: {message}")

    # ── Direct steps ──────────────────────────────────────────────────

    def _verify_mode(self, task: dict, idx: int) -> str:
        """How this step is checked, from the depth profile (``app/depth.py``).

        ``each`` checks every step (the historical behaviour), ``off`` checks
        none, ``final`` checks only the last step of the plan. A cheap profile
        trades the per-step corrective retry for speed — and with it the ability
        of an intermediate step to ask the user a question, because the question
        arrives as a verifier verdict.
        """
        mode = str(self._cfg("DEPTH_VERIFY", "each")).strip().lower()
        if mode == "off":
            return "off"
        if mode == "final":
            steps = (task.get("step_plan") or {}).get("steps") or []
            return "each" if idx >= len(steps) - 1 else "off"
        return "each"

    def _step_row_for(self, task_id: str, idx: int, step: dict) -> dict:
        """The step row for plan position ``idx`` (created defensively if absent)."""
        want_seq = idx + 1
        for r in get_task_steps(task_id):
            if int(r["seq"]) == want_seq:
                return r
        sid = add_step(
            task_id=task_id,
            seq=want_seq,
            kind=self._step_kind(step),
            goal=str(step.get("goal", "")),
            tool=str(step.get("tool", "")),
            checkpoint_criteria=str(step.get("checkpoint_criteria", "")),
        )
        return get_step(sid)  # type: ignore[return-value]

    def _execute_direct(self, task: dict, idx: int, step: dict) -> str:
        """One direct step incl. corrective checkpoint retries (spec §3).

        Returns "continue" (move to the next step) or "stop" (abort → frozen).
        """
        app = self._require_app()
        task_id = task["id"]
        lang = task.get("lang") or "ru"
        row = self._step_row_for(task_id, idx, step)
        # The plan's own fields live in the plan, not in ``task_steps``: the
        # runner needs ``source_step`` and the step's ``extra`` (a document name
        # and format). Measured 2026-11-27: without them the writer named the
        # file after the whole goal, with a second suffix, and every checkpoint
        # retry added another copy.
        row["source_step"] = step.get("source_step")
        plan_extra: dict[str, Any] = dict(step["extra"]) if isinstance(step.get("extra"), dict) else {}
        row_extra: dict[str, Any] = dict(row["extra"]) if isinstance(row.get("extra"), dict) else {}
        # The plan is the authority on a step's arguments; the row carries runtime
        # state (attempts, usage, the redo counter). The other order let a stale
        # argument on the row shadow the corrected one from the plan.
        row["extra"] = {**row_extra, **plan_extra}
        max_attempts = int(self._cfg("TASK_STEP_MAX_ATTEMPTS", TASK_STEP_MAX_ATTEMPTS))
        plan_text = _plan_text(task.get("step_plan"))
        user_answers = self._user_answers_text(task_id)
        corrective_note = ""  # checkpoint mismatch carried into the retry digest

        def _step_cancel_check() -> bool:
            return self._redis_flag(f"{CANCEL_KEY_PREFIX}{row['id']}")

        while True:
            attempts = int(row.get("attempts") or 0)
            if attempts >= max_attempts:
                from app.llamacpp_client import _tr

                last_reason = str(corrective_note[:300]) if corrective_note else str(row.get("checkpoint_result") or "")
                if not last_reason:
                    # A tool that raised never wrote a checkpoint reason: without this
                    # the exhausted step says only "attempts exhausted" and the person
                    # reading the task cannot tell what refused (measured 2026-11-28).
                    last_reason = str(row.get("last_error") or "")[:300]
                user_error = _tr("step attempts exhausted", lang)
                if last_reason:
                    user_error += f": {last_reason[:300]}"
                update_step(
                    row["id"],
                    status="failed",
                    last_error=user_error,
                    finished_at=_now_iso(),
                )
                logger.warning(f"task {task_id} step {idx + 1} failed after {attempts} attempts — continuing")
                update_task(task_id, next_step_index=idx + 1)
                return "continue"  # the failure is carried into the context

            if self._redis_flag(f"{CANCEL_KEY_PREFIX}{row['id']}"):
                # Flag set by the chat hook (or a leftover): abort BEFORE running.
                self._clear_cancel_flag(row["id"])
                update_step(
                    row["id"],
                    status="interrupted",
                    interrupt_reason="chat",
                    finished_at=_now_iso(),
                )
                update_task(task_id, status="frozen", abort_reason="chat")
                return "stop"

            # Publish the running-step pointer BEFORE the row goes running so a
            # chat request arriving mid-stream can raise the cancel flag.
            self._publish_running_step(task_id, row["id"])
            self._current_step_id = row["id"]
            update_step(row["id"], status="running", started_at=_now_iso(), attempts=attempts + 1)
            digest = self._context_digest(
                task_id,
                idx,
                corrective_note=corrective_note,
                skills=(task.get("step_plan") or {}).get("skills") if isinstance(task.get("step_plan"), dict) else None,
                lang=task.get("lang") or "ru",
            )
            start = time.monotonic()
            try:
                outcome = run_direct_step(
                    app,
                    row,
                    digest,
                    _step_cancel_check,
                    user_id=task.get("user_id") or "",
                    lang=lang,
                    response_style=task.get("response_style") or "neutral",
                    task_request=self._task_request(task),
                    plan_text=plan_text,
                    user_answers=user_answers,
                    # ``None`` means "no attached documents — search all of the
                    # user's documents". An empty list is the explicit "the
                    # scope matched nothing" sentinel inside RagModule, so
                    # passing ``[]`` here made a task without attachments find
                    # nothing at all.
                    doc_ids=[str(d) for d in (task.get("doc_ids") or []) if d] or None,
                    verify=self._verify_mode(task, idx),
                    task_id=task_id,
                    task_images=[
                        part for part in (task.get("images") or []) if isinstance(part, dict) and part.get("file_path")
                    ],
                )
            except StepAborted:
                elapsed = round(time.monotonic() - start, 2)
                self._add_budget(task_id, elapsed)
                self._end_step(task_id, row["id"], status="interrupted", interrupt_reason="chat", exec_seconds=elapsed)
                update_task(task_id, status="frozen", abort_reason="chat")
                return "stop"
            except Exception as e:
                elapsed = round(time.monotonic() - start, 2)
                self._add_budget(task_id, elapsed)
                self._end_step(task_id, row["id"], status="failed", exec_seconds=elapsed, last_error=str(e)[:500])
                logger.error(f"task {task_id} step {idx + 1} raised: {e} — continuing with the next step")
                update_task(task_id, next_step_index=idx + 1)
                return "continue"

            elapsed = float(outcome.get("exec_seconds") or 0.0)
            # Chat-style header data (per step): model + real token usage.
            step_extra: dict[str, Any] = {}
            if outcome.get("model_name"):
                step_extra["model_name"] = str(outcome["model_name"])
            if outcome.get("usage"):
                step_extra["usage"] = {
                    "prompt_tokens": int(outcome["usage"].get("prompt_tokens") or 0),
                    "completion_tokens": int(outcome["usage"].get("completion_tokens") or 0),
                }
            checkpoint = outcome.get("checkpoint") or {}
            # The verifier is a separate model call: keep its tokens on the step
            # (the header total sums usage + checkpoint_usage).
            if checkpoint.get("usage"):
                step_extra["checkpoint_usage"] = {
                    "prompt_tokens": int(checkpoint["usage"].get("prompt_tokens") or 0),
                    "completion_tokens": int(checkpoint["usage"].get("completion_tokens") or 0),
                }
            # A corrective retry spends another call: keep the sum across all
            # attempts of this step so the task total never loses them.
            previous_extra = row.get("extra") or {}
            for usage_key in ("usage", "checkpoint_usage"):
                total = _merge_usage(
                    previous_extra.get(f"{usage_key}_total") or previous_extra.get(usage_key),
                    step_extra.get(usage_key),
                )
                if total:
                    step_extra[f"{usage_key}_total"] = total
            self._add_budget(task_id, elapsed + float(checkpoint.get("exec_seconds") or 0.0))
            # The step's displayed duration covers the tool/step call AND its
            # checkpoint verification, so the header's ⏱️/🚀 match the
            # model+tokens shown there (a tool step reports its verifier).
            step_seconds = round(elapsed + float(checkpoint.get("exec_seconds") or 0.0), 2)

            status = outcome.get("status")
            result = outcome.get("result") or ""
            if status == "passed":
                self._end_step(
                    task_id,
                    row["id"],
                    status="passed",
                    result=result,
                    exec_seconds=step_seconds,
                    extra=step_extra,
                    checkpoint_result=str(checkpoint.get("explanation", "")),
                    checkpoint_verdict=bool(checkpoint.get("verdict")),
                )
                if checkpoint:
                    self._log_attempt(row["id"], attempts + 1, True, str(checkpoint.get("explanation") or ""))
                update_task(task_id, next_step_index=idx + 1)
                self._maybe_extract_facts(task, row, result)
                # A planner-scheduled continuity step IS an extraction: the
                # sheet lands in the task row and the guard disarms (spec §3).
                if str(row.get("tool") or "") == "continuity":
                    bible = parse_bible(result)
                    if _bible_has_content(bible):
                        update_task(
                            task_id,
                            visual_bible=bible,
                            visual_bible_attempted=False,
                            visual_bible_stale=False,
                        )
                    else:
                        # Defensive: the runner already refuses invalid sheets.
                        update_task(task_id, visual_bible_attempted=True)
                    self._publish_task_update(task_id)
                return "continue"
            if status == "aborted":
                # Race-cancel on a fast tool: the result is kept but not trusted.
                self._end_step(
                    task_id,
                    row["id"],
                    status="interrupted",
                    interrupt_reason="chat",
                    result=result,
                    exec_seconds=elapsed,
                )
                update_task(task_id, status="frozen", abort_reason="chat")
                return "stop"
            if status == "error":
                # Tool failure (not a verifier rejection): step failed, task continues.
                self._end_step(
                    task_id,
                    row["id"],
                    status="failed",
                    result=result,
                    last_error=result[:500] or "tool error",
                    exec_seconds=elapsed,
                    extra=step_extra,
                )
                self._log_attempt(row["id"], attempts + 1, False, result[:500] or "tool error")
                if str(row.get("tool") or "") == "continuity":
                    # The same give-up policy as the inline guard (spec §3):
                    # stamp the flag so no extraction loop ever re-arms itself.
                    update_task(task_id, visual_bible_attempted=True)
                    self._publish_task_update(task_id)
                update_task(task_id, next_step_index=idx + 1)
                return "continue"

            # status == "failed": the checkpoint rejected the result — corrective
            # retry of the SAME step with the mismatch fed back into the next
            # attempt's context digest (I2). Special third verdict: user data
            # missing — a dedicated question row is appended (like plan
            # questions) and the direct step re-runs with the answer; the
            # attempt is NOT counted (an incomplete spec is not a model
            # failure).
            needs_input = checkpoint.get("needs_user_input") is True and str(checkpoint.get("question") or "").strip()
            if needs_input:
                question = str(checkpoint["question"]).strip()
                self._current_step_id = None
                self._clear_running_step(task_id)
                self._clear_cancel_flag(row["id"])
                # Reset the rejected attempt: the row re-runs from scratch.
                update_step(row["id"], status="pending", result="")
                with get_db() as conn:
                    c = conn.cursor()
                    c.execute("SELECT COALESCE(MAX(seq), 0) AS mx FROM task_steps WHERE task_id = %s", (task_id,))
                    next_seq = int(c.fetchone()["mx"] or 0) + 1
                q_id = add_step(task_id=task_id, seq=next_seq, kind="question", goal=question, parent_step_id=row["id"])
                # The question comes from the checkpoint verifier (short
                # reasoning call): carry its model + real token usage + time so
                # the question message renders the same chat-style header as
                # every other task message.
                q_extra: dict[str, Any] = {}
                q_extra["model_name"] = str(checkpoint.get("model_name") or "")
                q_extra["model_type"] = "reasoning"
                q_extra["usage"] = dict(checkpoint.get("usage") or {})
                q_extra["exec_seconds"] = float(checkpoint.get("exec_seconds") or 0.0)
                update_step(q_id, status="awaiting_user", result=question, started_at=_now_iso(), extra=q_extra)
                update_task(task_id, status="awaiting_user")
                self._publish_task_update(task_id)
                logger.info(f"task {task_id} step {idx + 1} needs user input — question asked")
                return "stop"
            self._end_step(
                task_id,
                row["id"],
                status="failed",
                result=result,
                exec_seconds=step_seconds,
                extra=step_extra,
                checkpoint_result=str(checkpoint.get("explanation", "")),
                checkpoint_verdict=False,
            )
            corrective_note = str(checkpoint.get("explanation") or "")
            self._log_attempt(row["id"], attempts + 1, False, corrective_note)
            logger.info(
                f"task {task_id} step {idx + 1} checkpoint rejected (attempt {attempts + 1}/{max_attempts})"
                f" — retrying with the mismatch in context"
            )
            row = get_step(row["id"]) or row

    def _task_request(self, task: dict) -> str:
        """The user's original request plus transcribed audio (module helper)."""
        return _request_text(task)

    def _user_answers_text(self, task_id: str) -> str:
        """Q&A pairs accumulated so far (fed to the step prompt)."""
        parts = []
        for r in get_task_steps(task_id):
            if r["kind"] == "question":
                parts.append(f"Q: {r['result'] or r['goal'] or ''}")
            elif r["kind"] == "user_input":
                parts.append(f"A: {r['result'] or ''}")
        return "\n".join(parts)[:4000]

    def _clear_task_stage(self, task: dict) -> None:
        """Clear the current task_stage banner for a completed subtask."""
        from app.tasks.events import publish_task_stage

        if not task:
            return
        app = self.app
        if app is None:
            return
        publish_task_stage(app, task, None)

    def _log_attempt(self, step_id: str, attempt: int, ok: bool, reason: str = "") -> None:
        """Record one verification attempt in the step's ``extra`` (UI log).

        Re-reads the row so a caller that just rewrote ``extra`` (a media
        retry merges media + note in one write) cannot lose the log. The log is
        what lets the task view explain, after the step was accepted, why the
        picture was redrawn — otherwise only the last reason survives.
        """
        row = get_step(step_id) or {}
        extra = dict(row.get("extra") or {})
        log = [e for e in (extra.get("attempts_log") or []) if isinstance(e, dict)]
        log.append(
            {
                "n": int(attempt or 0),
                "ok": bool(ok),
                "reason": str(reason or "")[:500],
                "at": _now_iso(),
            }
        )
        extra["attempts_log"] = log[-ATTEMPTS_LOG_MAX:]
        update_step(step_id, extra=extra)

    def _end_step(self, task_id: str, step_id: str, status: str, **fields: Any) -> None:
        """Close a step attempt: persist the final row state and retract the
        running-step pointer (the chat hook can no longer cancel it)."""
        self._current_step_id = None
        self._clear_running_step(task_id)
        self._clear_cancel_flag(step_id)
        update_step(step_id, status=status, finished_at=_now_iso(), **fields)

    def _skip_missing_source(
        self, task_id: str, step_id: str, idx: int, message: str, source_seq: int, lang: str
    ) -> None:
        """Close a step whose declared producer step produced no image.

        ``skipped`` (not ``failed``): nothing was attempted and nothing was
        spent — the step is a consequence of the upstream failure. The reason
        carries the producer's seq, reaches the user in the step message and
        travels into the final summary digest so the answer can explain it.
        """
        logger.warning(f"task {task_id} step {idx + 1}: skipped (step {source_seq} produced no image)")
        self._end_step(
            task_id,
            step_id,
            status="skipped",
            last_error=f"⚠️ {_tr(message, lang=lang, source=source_seq)}",
        )
        update_task(task_id, next_step_index=idx + 1)
        self._publish_task_update(task_id)

    def _context_digest(
        self,
        task_id: str,
        upto_idx: int,
        corrective_note: str = "",
        char_cap: int = 16000,
        skip_seqs: set[int] | None = None,
        skills: list[str] | None = None,
        lang: str = "ru",
    ) -> str:
        """Previous step results as the running context for the next step.

        ``corrective_note`` (I2): the checkpoint mismatch of the just-rejected
        attempt of THIS step, so the model fixes the actual problem on retry.
        """
        parts = []
        for r in get_task_steps(task_id):
            if int(r["seq"]) > upto_idx:
                continue
            if skip_seqs and int(r["seq"]) in skip_seqs:
                continue
            if r["kind"] in ("question", "user_input", "final", "plan"):
                continue
            if r["status"] in ("passed", "failed", "interrupted", "skipped"):
                body = _clean_step_result(r["result"] or "")[:8000]
                if r["status"] == "skipped":
                    body = f"[skipped: {r.get('last_error') or 'source image missing'}]"
                elif r["status"] == "failed":
                    if r.get("checkpoint_result") and r.get("checkpoint_verdict") is False:
                        body = f"[checkpoint rejected: {r.get('checkpoint_result')}] {body}"
                    else:
                        body = f"[failed: {r.get('last_error') or 'checkpoint rejected'}] {body}"
                parts.append(f"Step {r['seq']} ({r['tool'] or 'llm'}) — {r['goal']}: {body}")
        if corrective_note:
            parts.append(
                f"Corrective note: the verifier REJECTED the previous attempt of step {upto_idx + 1}. "
                f"Reason: {corrective_note[:1000]}. Fix the stated problem and redo this step."
            )
        return _context_with_skills("\n".join(parts)[:char_cap], skills, lang)

    def _add_budget(self, task_id: str, seconds: float) -> None:
        """Read-modify-write the task budget (single writer: the executor)."""
        task = get_task(task_id)
        if task is None:
            return
        accumulated = float(task.get("accumulated_exec_seconds") or 0.0) + float(seconds or 0.0)
        update_task(task_id, accumulated_exec_seconds=round(accumulated, 2))

    # ── Visual continuity sheet (spec §3, §6, §8) ──────────────────────

    def _ensure_visual_bible(self, task: dict, merge: bool = False) -> None:
        """Deterministic guard: the continuity sheet exists before the first
        generated image (spec §3).

        Runs the inline extraction when it is enabled AND wanted — nothing
        produced yet and never attempted (fresh) or a replan marked the sheet
        stale (merge) — AND the plan quality bar is met: a fresh sheet needs a
        plan with 2+ ``image_gen`` steps, a merge only any pending one.
        Edits-only plans never extract (an invented style must never alter
        the user's own photos). Never raises; aborts (chat preemption) leave
        every flag untouched, the resume simply re-extracts.
        """
        task_id = task["id"]
        try:
            if not bool(self._cfg("TASK_CONTINUITY_ENABLED", True)):
                return
            steps = list(self._plan_dict(task).get("steps") or [])
            gen_steps = [s for s in steps if str(s.get("tool") or "") == "image_gen"]
            bible = task.get("visual_bible") or {}
            attempted = bool(task.get("visual_bible_attempted"))
            stale = bool(task.get("visual_bible_stale"))
            if stale:
                idx = int(task.get("next_step_index") or 0)
                if not any(str(s.get("tool") or "") == "image_gen" for s in steps[idx:]):
                    return  # nothing left to keep identical — re-arm not needed
            elif attempted or _bible_has_content(bible):
                return  # sheet produced (or given up) for this plan generation
            elif len(gen_steps) < 2:
                return  # a single generated illustration needs no sheet
            self._extract_visual_bible(task, merge=merge)
        except StepAborted:
            logger.info(f"task {task_id}: continuity guard preempted (chat) — flags untouched")
        except Exception as e:  # noqa: BLE001 — the guard is infra, never fatal
            logger.warning(f"task {task_id}: continuity guard failed ({e}) — continuing")

    def _extract_visual_bible(self, task: dict, merge: bool = False) -> None:
        """One continuity extraction with the retry/give-up policy (spec §3+§8).

        ONE inline corrective retry (invalid JSON → «valid compact JSON»,
        oversized sheet → «make it more compact»); a still-over-budget sheet
        is accepted WHOLE (warning logged, never truncated); a second failure
        stamps ``visual_bible_attempted`` and publishes the localized notice
        (SSE stage ``continuity_failed``). Publishes the ``continuity`` stage
        while it runs. A merge extraction puts the existing sheet into the
        step's ``extra.existing_sheet`` — the template then demands existing
        ids/looks kept verbatim, style unchanged.
        """
        task_id = task["id"]
        lang = task.get("lang") or "ru"
        from app.tasks.events import publish_task_stage

        app = self.app
        if app is not None:
            publish_task_stage(app, task, "continuity")
        existing = task.get("visual_bible") or {}
        existing_sheet = existing if (merge and _bible_has_content(existing)) else None
        steps = list(self._plan_dict(task).get("steps") or [])
        media_goals = "\n".join(
            str(s.get("goal") or "") for s in steps
            if str(s.get("tool") or "") in ("image_gen", "image_edit")
        )
        digest = self._context_digest(
            task_id,
            int(task.get("next_step_index") or 0),
            skills=(task.get("step_plan") or {}).get("skills") if isinstance(task.get("step_plan"), dict) else None,
            lang=task.get("lang") or "ru",
        )
        budget = max(200, int(self._cfg("TASK_CONTINUITY_MAX_CHARS", TASK_CONTINUITY_MAX_CHARS)))
        try:
            corrective = ""
            for attempt in (1, 2):
                if corrective:
                    logger.warning(f"task {task_id}: continuity retry {attempt}: {corrective[:120]}")
                row = {
                    "id": f"continuity-inline-{task_id[:8]}-{attempt}",
                    "kind": "direct",
                    "tool": "continuity",
                    "goal": "Extract the visual continuity sheet",
                    "checkpoint_criteria": "",
                    "extra": {"existing_sheet": existing_sheet} if existing_sheet else {},
                }
                try:
                    raw = _continuity_extraction_call(
                        app,
                        row,
                        digest,
                        lambda: self._redis_flag(f"task:cancelled:{task_id}"),
                        lang=lang,
                        task_request=self._task_request(task),
                        plan_text=_plan_text(task.get("step_plan")) + (f"\n{corrective}" if corrective else ""),
                    )
                except StepAborted:
                    raise
                except Exception as e:
                    # Same give-up semantics as a parse failure: one inline
                    # corrective retry, then the flag stamps and the task goes on.
                    if attempt == 1:
                        corrective = _CONTINUITY_VALID_RETRY_NOTE
                        continue
                    logger.warning(f"task {task_id}: continuity core failed twice ({e})")
                    self._continuity_give_up(task, lang)
                    return
                parsed = parse_bible(str(raw or ""))
                if parsed is None or not _bible_has_content(parsed):
                    if attempt == 1:
                        corrective = _CONTINUITY_VALID_RETRY_NOTE
                        continue
                    self._continuity_give_up(task, lang)
                    return
                rendered = render_sheet(parsed, goal=self._task_request(task), criteria=media_goals)
                if len(rendered) > budget and attempt == 1:
                    corrective = _CONTINUITY_COMPACT_RETRY_NOTE
                    continue
                if len(rendered) > budget:
                    logger.warning(
                        f"task {task_id}: continuity sheet over budget "
                        f"({len(rendered)}/{budget} chars) — accepted whole, never truncated"
                    )
                update_task(
                    task_id, visual_bible=parsed, visual_bible_attempted=False, visual_bible_stale=False
                )
                self._publish_task_update(task_id)
                return
        except StepAborted:
            logger.info(f"task {task_id}: continuity extraction preempted (chat) — flags untouched")
            return
        except Exception as e:  # noqa: BLE001 — the task continues without a sheet
            logger.warning(f"task {task_id}: continuity extraction failed ({e}) — continuing")
            self._continuity_give_up(task, lang)
        finally:
            self._clear_task_stage(task)

    def _continuity_give_up(self, task: dict, lang: str) -> None:
        """Spec §3 give-up: stamp the flag (re-armed by replan/manual rebuild)
        and publish the localized give-up notice + a task update."""
        update_task(task["id"], visual_bible_attempted=True)
        from app.tasks.events import publish_task_stage

        app = self.app
        if app is not None:
            publish_task_stage(app, task, "continuity_failed")
            self._publish_task_update(task["id"])
        logger.warning(f"task {task['id']}: visual continuity extraction gave up — continuing without a sheet")

    # ── Clarifying question / subtask / terminal states ───────────────

    def _ask_user(self, task: dict, idx: int, step: dict) -> None:
        """question step: the question text lands in ``result``, task → awaiting_user,
        slot released (the cycle's selection loop picks the next task)."""
        task_id = task["id"]
        asked = [
            row
            for row in get_task_steps(task_id)
            if str(row.get("kind") or "") == "question"
            and str(row.get("status") or "") in ("awaiting_user", "answered", "passed")
        ]
        if len(asked) >= TASK_MAX_QUESTIONS:
            from app.llamacpp_client import _tr

            row = self._step_row_for(task_id, idx, step)
            self._clear_running_step(task_id)
            update_step(
                row["id"],
                status="skipped",
                result=_tr(_MSG_QUESTION_LIMIT, lang=str(task.get("lang") or "ru")),
            )
            logger.info(f"task {task_id}: question limit reached at step {idx + 1} — continuing")
            update_task(task_id, status="active", next_step_index=idx + 1)
            self._publish_task_update(task_id)
            return
        row = self._step_row_for(task_id, idx, step)
        self._clear_running_step(task_id)
        # started_at doubles as the message timestamp for the conversation
        # view (task_steps has no created_at — a row without started_at
        # rendered «📅 » with no time).
        update_step(row["id"], status="awaiting_user", result=str(step.get("goal", "")), started_at=_now_iso())
        update_task(task_id, status="awaiting_user")
        self._publish_task_update(task_id)
        logger.info(f"task {task_id} awaiting user input at step {idx + 1}")

    def _wait_for_attachments(self, task: dict, row: dict, gate_open: bool | None = None) -> bool:
        """Wait until the task's attached documents finished indexing.

        A scanned PDF has no text on disk (no ``.recognized_text`` sidecar)
        before its OCR finished, so the RLM corpus would be read empty — the
        same wait the rag step performs. The wait aborts as soon as the gate
        closes (a chat request), exactly like the per-step gate check: the step
        dies ``interrupted`` (``chat``) and re-executes on resume. Returns
        False when the wait was preempted, True when the documents settled.
        """
        app = self._require_app()
        try:
            wait_for_documents_indexed(
                app,
                str(task.get("user_id") or ""),
                [str(d) for d in (task.get("doc_ids") or [])],
                lambda: not self._gate_value(gate_open),
            )
        except StepAborted:
            self._end_step(task["id"], row["id"], status="interrupted", interrupt_reason="chat")
            update_task(task["id"], status="frozen", abort_reason="chat")
            return False
        return True

    def _repair_preserve(self, task: dict, step: dict, goal: str, include_style: bool = True) -> str:
        """What a repair edit must keep untouched (scene, style, named entities).

        ``include_style=False`` is used by a style polish: the target style is
        the change, so it must not be listed among the elements to preserve.
        """
        parts = [f"the scene: {goal}"]
        bible = task.get("visual_bible") or {}
        if _bible_has_content(bible):
            from app.tasks.continuity import select_cards

            style = str(bible.get("style") or "").strip()
            if style and include_style and bible.get("style_lock", True):
                parts.append(f"style: {style}")
            for card in select_cards(bible, goal, str(step.get("checkpoint_criteria") or "")):
                look = str(card.get("look") or "").strip()
                if look:
                    parts.append(look)
        return "; ".join(parts)[:800]

    @staticmethod
    def _step_question(task: dict, step: dict) -> str:
        """The question a media step asks: its own goal, then the request.

        The task title is the whole request; handing it to a step that only
        describes a snapshot made the model answer the parts other steps own
        ("save it to a document" → "I cannot create files"), measured 2026-11-27.
        """
        return str(step.get("goal") or task.get("title") or "")

    def _enqueue_subtask(self, task: dict, idx: int, step: dict, gate_open: bool | None = None) -> None:
        """Media/RLM subtask → the existing request queue with the task tag.

        Task 8 adds completion polling; the step loop breaks after enqueueing.
        """
        app = self._require_app()
        task_id = task["id"]
        tool = str(step.get("tool", ""))
        row = self._step_row_for(task_id, idx, step)
        row_extra = row.get("extra") or {}
        repair = row_extra.get("pending_action") == "repair"
        if repair:
            # The same plan step runs an edit of its own current artifact
            # before the next generation attempt.
            tool = "image_edit"
        task_type = _SUBTASK_TYPE.get(tool, "image_gen")
        goal = str(step.get("goal", ""))
        lang = task.get("lang") or "ru"
        # ``source_step`` (optional plan field): the seq of the producer step
        # whose artifact this media step consumes (None = no binding).
        source_step = _valid_source_step(step.get("source_step"), idx + 1)
        request_data: dict[str, Any] = {
            "type": task_type,
            # The queue handlers read the step's instruction from ``text`` (the
            # planner goal); ``prompt`` stays for the tools that look for it.
            "text": goal,
            "prompt": goal,
            # Gate hook excludes tagged requests from chat activity.
            "task_step_subtask": row["id"],
        }
        # Carry the context of ALL prior steps into the media prompt: the
        # generative model (image/video) needs the previous steps' results
        # (e.g. the searched course value, the generated image description)
        # to produce the correct output — without it image_gen draws "USD"
        # instead of "83,62" because it never saw the search result.
        cap = int(app.config.get("MEDIA_CONTEXT_CHARS") or 16000)
        source_text = self._source_step_text(task_id, source_step, lang=lang)[: max(0, cap - 4000)]
        previous = self._context_digest(
            task_id,
            idx,
            char_cap=max(0, cap - len(source_text)),
            skip_seqs={source_step} if (source_text and source_step is not None) else None,
            # No skills here: this text becomes an image or video prompt.
            skills=None,
            lang=lang,
        )
        context = "\n\n".join(p for p in (source_text, previous) if p.strip())[:cap]
        if context:
            request_data["task_context"] = context
        # Visual continuity: hand the rendered sheet to the media handler so the
        # image prompt keeps every generated scene identical (style + cards).
        if tool in ("image_gen", "image_edit"):
            bible = task.get("visual_bible") or {}
            if _bible_has_content(bible):
                from app.tasks.continuity import render_sheet

                request_data["visual_bible"] = render_sheet(
                    bible, goal, str(step.get("checkpoint_criteria") or "")
                )
                # Structured copy for the post-build check: the prompt builder
                # may drop an entity while rephrasing the free-text request.
                request_data["visual_bible_data"] = bible
                request_data["visual_bible_goal"] = goal
                request_data["visual_bible_criteria"] = str(step.get("checkpoint_criteria") or "")
        # Corrective retry: the previous attempt of THIS step was rejected by
        # the verifier — carry its reason into the media prompt so the generator
        # fixes the stated problem instead of repeating the rejected artifact.
        # Carried as a SEPARATE request_data key (NOT merged into text/prompt):
        # the media handlers append it to the model prompt themselves, while
        # text stays the clean step goal — putting it into text leaked it into
        # the step's visible result (the media envelope echoes `query`).
        # Repair already carries the defect in ``text`` — do not append it twice.
        corrective_note = "" if repair else str((row.get("extra") or {}).get("corrective_note") or "").strip()
        if corrective_note:
            request_data["corrective_note"] = corrective_note[:1000]
        if tool == "rlm":
            # RLM corpus = the task's attached documents; with none attached,
            # every indexed document of the user is analyzed (the same scope
            # rule the rag step follows).
            attached_ids = [str(d) for d in (task.get("doc_ids") or [])]
            doc_ids = attached_ids
            if not doc_ids:
                try:
                    from app.db import INDEX_STATUS_INDEXED, get_user_documents

                    doc_ids = [
                        str(d["id"])
                        for d in (get_user_documents(task.get("user_id") or "", include_shared=True) or [])
                        if d.get("index_status") == INDEX_STATUS_INDEXED and d.get("id")
                    ]
                except Exception as e:
                    logger.warning(f"rlm doc scope resolution failed for task {task_id}: {e}")
            elif not self._wait_for_attachments(task, row, gate_open):
                return  # a chat request preempted the wait — task frozen
            request_data["doc_ids"] = doc_ids
        if tool == "crawl":
            # The site address comes from the user's own request (the planner
            # keeps it verbatim in the goal); a bare domain is normalized to a
            # URL here, because the handler only understands http(s).
            request_data["url"] = _first_site(str(step.get("goal") or "")) or _first_site(str(task.get("title") or ""))
        if tool == "camera":
            # The goal names the room (one step per room); the handler resolves
            # the name against the user's available rooms. The question is the
            # step's own goal, not the task title: the title is the whole
            # request, so a step asked to "look and describe" was handed
            # "…and save it to a document" and answered that it cannot create
            # files — inside the description, which the checkpoint then passed
            # (measured 2026-11-27). The handler adds its own analysis framing,
            # so a bare "take a snapshot" goal no longer misroutes.
            request_data["room"] = str(step.get("goal") or "")
            request_data["task_question"] = self._step_question(task, step)
        if tool == "vision":
            # The attached images travel as base64 data (the stored files are
            # read back into data: URLs at enqueue time) — the sub-task runs
            # the same joint multimodal call the chat image path uses.
            request_data["images"] = self._task_image_parts(task)
            request_data["task_question"] = str(task.get("title") or step.get("goal") or "")
        if tool == "image_edit" and repair:
            # Repair mode: edit the step's OWN current artifact before another
            # generation attempt. The defect comes from the verifier.
            source = row_extra.get("repair_source")
            loaded = self._read_media_bytes(source) if isinstance(source, dict) else None
            if loaded is None:
                logger.warning(f"task {task_id} step {idx + 1}: repair source unreadable — failing the step")
                self._end_step(task_id, row["id"], status="failed", last_error="repair source unavailable")
                update_task(task_id, next_step_index=idx + 1)
                self._publish_task_update(task_id)
                return
            reason = str(row_extra.get("corrective_note") or "").strip()
            bible = task.get("visual_bible") or {}
            style_target = str(bible.get("style") or "").strip()
            style_polish = bool(row_extra.get("polish_style")) and bool(style_target) and bool(
                bible.get("style_lock", True)
            )
            preserve = self._repair_preserve(task, step, goal, include_style=not style_polish)
            if style_polish:
                # The target style is the change, not something to preserve —
                # the old (wrong) style must not survive the edit.
                repair_text = (
                    f"Polish this illustration. Apply the target style exactly: {style_target or 'the task style'}. "
                    f"Defect to fix: {reason or 'the style does not match the task'}. "
                    f"Preserve exactly: {preserve}. "
                    "Keep the composition and all depicted subjects unchanged."
                )
            else:
                prefix = "Polish" if row_extra.get("polish_used") else "Repair"
                repair_text = (
                    f"{prefix} this illustration. "
                    f"Defect to fix: {reason or 'a visual defect'}. "
                    f"Preserve exactly: {preserve}. "
                    "Change only the defect; keep the composition, lighting and illustration style unchanged."
                )
            request_data["file_data"] = self._media_to_raw_base64(loaded)
            request_data["file_name"] = os.path.basename(str(loaded.get("file_path") or "")) or str(
                loaded.get("file_name") or ""
            )
            request_data["file_type"] = str(loaded.get("file_type") or "image/png")
            request_data["repair"] = True
            request_data["tone_match"] = True
            request_data["text"] = repair_text
            request_data["prompt"] = repair_text
            request_data["repair_preserve"] = preserve
        elif tool == "image_edit":
            # The source to edit is, in order: the attached image the step goal
            # names (one step per image, like vision — the planner puts that
            # image's file name into the goal); any attached image (the first —
            # chat parity); an earlier step's artifact (``source_step`` pins ONE
            # producer step, else the latest prior image artifact — the live
            # defect: edit-step-wants-attached-image failed although step 1
            # had just generated the image). With neither source the step
            # fails locally — no multimodal call is spent on it.
            parts = self._task_image_parts(task)
            named = images_named_in_goal(parts, goal)
            if named:
                parts = named
            if parts:
                request_data["file_data"] = _strip_data_url(str(parts[0].get("data") or ""))
                request_data["file_name"] = str(parts[0].get("name") or "")
            else:
                media = self._prior_step_media(task_id, idx, source_seq=source_step)
                if media is None:
                    if source_step is not None:
                        self._skip_missing_source(task_id, row["id"], idx, _MSG_SKIP_EDIT_NO_SOURCE, source_step, lang)
                        return
                    logger.warning(f"task {task_id} step {idx + 1} (image_edit) has no source image")
                    self._end_step(
                        task_id,
                        row["id"],
                        status="failed",
                        last_error=f"⚠️ {_tr(_MSG_NO_EDIT_SOURCE, lang=lang)}",
                    )
                    update_task(task_id, next_step_index=idx + 1)
                    self._publish_task_update(task_id)
                    return
                request_data["file_data"] = self._media_to_raw_base64(media)
                request_data["file_name"] = os.path.basename(str(media.get("file_path") or "")) or str(
                    media.get("file_name") or ""
                )
        if tool == "video_gen":
            # Image+text pipeline when a PRIOR step produced an image artifact
            # (e.g. step 1 edited a photo, step 2 animates THE EDITED IMAGE —
            # the live defect made the video from the goal text instead).
            # ``source_step`` pins ONE producer step (a task may hold several
            # image artifacts; without it the latest before this step wins).
            # Chat parity: an UNBOUND request with no image stays text-to-video
            # (the goal text alone goes through); a step bound to a producer is
            # skipped below instead. The value is raw base64: the wrapper decodes it.
            media_img = self._prior_step_media_image(task_id, idx, source_seq=source_step)
            if media_img is not None:
                request_data["file_data"] = media_img  # Write-ahead (v12.6 fix): the step row must already say
            elif source_step is not None:
                # The plan bound this video to an image a named earlier step had
                # to produce and it never did: animating something else (or
                # nothing) is not what was asked — skip and say why. An unbound
                # video step keeps chat parity (text-to-video).
                self._skip_missing_source(task_id, row["id"], idx, _MSG_SKIP_VIDEO_NO_SOURCE, source_step, lang)
                return
        # ``subtask_queued`` BEFORE the request reaches the queue. An idle slow
        # worker dequeues it within milliseconds and its orphan guard drops a
        # tagged sub-task whose step is still 'pending' — every camera step then
        # died with "subtask result expired" and no snapshot was ever taken
        # (live log: "dequeued task … (type=camera_task)" 6 ms BEFORE the
        # executor's own "queued as subtask" line).
        # ``started_at`` is the step's budget clock and it starts HERE, when the
        # work is handed to the queue — ``_poll_subtask`` only stamps it on the
        # first poll, which the closed gate can delay by minutes: the result was
        # already waiting and a 2-minute RLM run was billed as ~0.02 s
        # (live: a 146 s task showed "⏱️ 9 s").
        # Publish stage immediately so the Tasks view shows a ticking counter
        # even while the slow worker might be busy with other work.
        from app.tasks.events import publish_task_stage

        stage_map = {
            "image_gen": "generating_image",
            "image_edit": "editing_image",
            "video_gen": "generating_video",
        }
        task_stage = stage_map.get(tool, "generating_image")
        publish_task_stage(app, task, task_stage)

        # The attempt is counted when the work is handed to the queue (the same
        # point a direct step counts it) — so a step rejected by its checkpoint
        # retries until TASK_STEP_MAX_ATTEMPTS is spent.
        update_step(
            row["id"],
            status="subtask_queued",
            started_at=_now_iso(),
            attempts=int(row.get("attempts") or 0) + 1,
            extra={
                **row_extra,
                "current_kind": "repair" if repair else "gen",
                "pending_action": None,
            },
        )
        try:
            queue = _get_request_queue()
            subtask_queue_id, _info = queue.add_request(
                user_id=task.get("user_id") or "",
                # The queue session id IS the task id (not ``task:<id>``): the
                # media the sub-task saves lands in the upload folder named after
                # the task, which /api/files resolves through the tasks table —
                # a «task:<id>» folder was rejected by save_uploaded_file (not a
                # UUID) and an unowned folder 403'd the task view's <img>.
                session_id=task_id,
                request_data=request_data,
                user_class=int(task.get("task_class") or 5),
                lang=task.get("lang") or "ru",
                task_type=task_type,
            )
        except Exception as e:
            logger.error(f"subtask enqueue failed for task {task_id} step {idx + 1}: {e}")
            self._end_step(task_id, row["id"], status="failed", last_error=str(e)[:500])
            update_task(task_id, next_step_index=idx + 1)
            return
        self._current_step_id = None
        self._clear_running_step(task_id)
        # Resume of an interrupted subtask: keep the superseded queue id(s) in
        # extra for the audit trail (the old request was cancelled on abort —
        # re-cancel defensively so a late worker completion can never be
        # mistaken for this step's result).
        # ALWAYS reset subtask_polls — a fresh enqueue starts its own poll
        # budget, regardless of how many cycles the previous attempt survived
        # (the first poll of a retry subtask that inherited 13+ polls would
        # immediately exceed TASK_SUBTASK_POLL_CYCLES and the worker hadn't
        # even dequeued the new request → "subtask result expired").
        # Re-read the row: ``row`` was captured BEFORE the enqueue update that
        # set ``current_kind`` and cleared ``pending_action``. Merging the old
        # copy here silently reverted both, so a repair edit was consumed as a
        # generation and its English repair prompt reached the step body.
        fresh_row = get_step(row["id"]) or row
        fresh_extra = fresh_row.get("extra") or {}
        merged_extra = {
            **{k: v for k, v in fresh_extra.items() if k not in ("subtask_polls", "corrective_note")},
            "subtask_queue_id": subtask_queue_id,
        }
        old_id = fresh_extra.get("subtask_queue_id")
        if old_id and str(old_id) != str(subtask_queue_id):
            merged_extra.setdefault("superseded_queue_ids", []).append(old_id)
            try:
                _get_request_queue().cancel_task(str(old_id))
            except Exception as e:
                logger.warning(f"old subtask re-cancel failed ({old_id}): {e}")
        update_step(row["id"], extra=merged_extra)
        logger.info(f"task {task_id} step {idx + 1} ({tool}) queued as subtask {subtask_queue_id}")

    # ── Subtask polling (Task 8) ──────────────────────────────────────

    def _peek_subtask_result(self, queue_id: str) -> dict | None:
        """Non-blocking peek of a subtask's queue result (the API bridge's key).

        Returns the stored envelope ``{"status": "completed"|"error", ...}``
        or None while the result is absent/queued. Test seam.
        """
        try:
            result = _get_request_queue().check_result(queue_id)
            return result if isinstance(result, dict) else None
        except Exception as e:
            logger.warning(f"subtask result peek failed ({queue_id}): {e}")
            return None

    def _subtask_alive(self, queue_id: str) -> bool | None:
        """Is the subtask still pending in the queue machinery?

        Two states count as alive: the worker holds it in a processing hash, or
        the id still WAITS in a queue list (slow/deferred — the guard parks
        tagged work there, and a subtask behind other queue work has not been
        picked up yet). Checking only the processing hashes would wrongly
        declare a merely-queued subtask expired once the poll budget runs out.

        Returns ``True``/``False`` when the queue ANSWERED, ``None`` when the
        probe itself failed (Redis hiccup, renamed key): a failed probe is not
        proof of death — live, a result landed 135 ms after a failed probe had
        expired the step. The caller bounds how long ``None`` may hold.
        """
        try:
            queue = _get_request_queue()
            for key in (
                queue.processing_key,
                queue.slow_processing_key,
                queue.background_processing_key,
                queue.crawl_processing_key,
            ):
                if queue.redis.hexists(key, queue_id):
                    return True
            for key in (
                queue.slow_queue_key,
                queue.queue_key,
                queue.background_queue_key,
                queue.crawl_queue_key,
                DEFERRED_SUBTASKS_KEY,
            ):
                if queue_id in (queue.redis.lrange(key, 0, -1) or []):
                    return True
            return False
        except Exception as e:
            logger.warning(f"subtask liveness check failed ({queue_id}): {e}")
            return None

    def _poll_budget_polls(self) -> int:
        """How many cycles a subtask result may stay absent before a liveness check."""
        return max(1, int(self._cfg("TASK_SUBTASK_POLL_CYCLES", 10)))

    def _poll_subtask(self, task: dict, idx: int, row: dict, gate_open: bool | None = None) -> str:
        """One poll of a subtask step's queue result (one peek per cycle).

        Returns:
          "done" — the step was consumed (passed / failed / expired) and the
                   caller advances to the next plan step;
          "hold" — the result is not ready yet; the caller yields the cycle so
                   the executor loop can re-check the gate and resume polling;
          "stop" — the subtask was aborted (chat) and the task is frozen.

        Budget approximation: the queue result carries no per-task exec
        duration, so ``now − step.started_at`` is the practical upper bound of
        the GPU work. ``TASK_SUBTASK_POLL_CYCLES`` bounds how many cycles a
        result may stay absent before a liveness check decides between "the
        worker is still on it" (keep waiting) and "the result expired" (fail).
        """
        task_id = task["id"]
        extra = dict(row.get("extra") or {})
        queue_id = extra.get("subtask_queue_id") or ""
        if not queue_id:
            # Defensive: a tagged row without a queue id cannot ever complete.
            self._end_step(task_id, row["id"], status="failed", last_error="subtask queue id missing")
            update_task(task_id, next_step_index=idx + 1)
            return "done"

        if row["status"] == "subtask_queued":
            # First poll flips the status; only stamp the start when absent
            # (an enqueued row may already carry a start for the budget clock).
            started = row.get("started_at") or _now_iso()
            update_step(row["id"], status="subtask_running", started_at=started)
            row = {**row, "status": "subtask_running", "started_at": started}
            # Announce the running state — the step's long GPU work otherwise
            # left the view silent until the result landed.
            self._publish_task_update(task_id)

        # Chat abort: the hook raised our cancel flag mid-subtask. The scheduler
        # gate is NOT consulted here — the subtask itself is what keeps the GPU
        # busy (RLM marks it for its whole run), so a closed gate would abort
        # the very work this poll is waiting for. A real chat request already
        # raised the per-step cancel flag above.
        if self._redis_flag(f"{CANCEL_KEY_PREFIX}{row['id']}"):
            return self._abort_subtask(task_id, idx, row, queue_id, reason="chat")

        stored = self._peek_subtask_result(queue_id)
        if stored is not None:
            return self._consume_subtask_result(task_id, idx, row, queue_id, stored)

        # No result yet: spend one poll from the cycle budget and keep waiting.
        polls = int(extra.get("subtask_polls") or 0) + 1
        extra["subtask_polls"] = polls
        update_step(row["id"], extra=extra)
        if polls < self._poll_budget_polls():
            return "hold"

        # Budget exhausted: a live worker still owns it (keep waiting); a gone
        # one means the result expired (fail the step and move on).
        alive = self._subtask_alive(queue_id)
        if alive is None:
            # The probe could not answer. "Unknown" is not "dead": failing here
            # would throw away work whose result may land milliseconds later
            # (live: the result was stored 135 ms after the step was expired).
            # Re-arm the poll budget and keep waiting — bounded, so a
            # persistently broken queue still frees the task (fail-closed).
            unknown = int(extra.get("subtask_alive_unknown") or 0) + 1
            if unknown <= max(1, int(self._cfg("TASK_SUBTASK_ALIVE_UNKNOWN_MAX", 3))):
                extra["subtask_alive_unknown"] = unknown
                extra["subtask_polls"] = 0
                update_step(row["id"], extra=extra)
                logger.warning(
                    f"task {task_id} step {idx + 1}: subtask liveness probe failed "
                    f"({unknown}/{int(self._cfg('TASK_SUBTASK_ALIVE_UNKNOWN_MAX', 3))}) — holding, not expiring"
                )
                return "hold"
            logger.warning(f"task {task_id} step {idx + 1}: liveness probe still failing — expiring subtask {queue_id}")
        elif alive:
            logger.info(f"task {task_id} step {idx + 1}: subtask {queue_id} still running — holding")
            return "hold"
        from app.llamacpp_client import _tr

        if extra.get("polish_used") and str(extra.get("current_kind") or "") == "repair":
            # The optional polish result expired; the accepted original is
            # still the best artifact and must not be lost.
            self._finish_best_effort(
                task, row, idx, self._subtask_seconds(row), str(row.get("goal") or ""), extra
            )
            return "done"
        lang = task.get("lang") or "ru"
        self._end_step(
            task_id,
            row["id"],
            status="failed",
            exec_seconds=self._subtask_seconds(row),
            last_error=_tr("Result of subtask expired while task was paused. Please restart the task.", lang),
        )
        update_task(task_id, next_step_index=idx + 1)
        return "done"

    def _subtask_seconds(self, row: dict) -> float:
        """Wall-clock approximation of a subtask's exec time (now − started_at)."""
        started = row.get("started_at")
        if not started:
            return 0.0
        try:
            started_dt = datetime.fromisoformat(str(started))
            if started_dt.tzinfo is None:
                started_dt = started_dt.replace(tzinfo=UTC)
            return round(max(0.0, (datetime.now(UTC) - started_dt).total_seconds()), 2)
        except (TypeError, ValueError):
            return 0.0

    def _abort_subtask(self, task_id: str, idx: int, row: dict, queue_id: str, reason: str) -> str:
        """Cancel the queue task, mark the step interrupted, freeze the task."""
        try:
            _get_request_queue().cancel_task(queue_id)
        except Exception as e:
            logger.warning(f"subtask cancel failed ({queue_id}): {e}")
        elapsed = self._subtask_seconds(row)
        self._add_budget(task_id, elapsed)
        task = get_task(task_id) or {}
        self._end_step(task_id, row["id"], status="interrupted", interrupt_reason=reason, exec_seconds=elapsed)
        self._clear_task_stage(task)
        update_task(task_id, status="frozen", abort_reason="chat")
        logger.info(f"task {task_id} step {idx + 1}: subtask aborted ({reason}) — frozen")
        return "stop"

    def _consume_subtask_result(self, task_id: str, idx: int, row: dict, queue_id: str, stored: dict) -> str:
        """A result envelope arrived: consume it into the step row.

        Error envelope (worker marked the task failed) ⇒ step failed (attempts
        NOT incremented — a queue failure is a tool error, spec §3), the task
        continues. Success ⇒ a normal checkpoint verifies the result against
        the step's checkpoint_criteria (spec §4), then the step passes with
        the media refs in extra["media"]; a rejected verification fails the
        step and the task continues.
        """
        app = self._require_app()
        task = get_task(task_id) or {}
        # Re-read the row: the poller may hand over the copy from before the
        # enqueue, which still says the previous attempt kind (a repair edit
        # was recorded as a generation).
        fresh_row = get_step(row["id"]) if row.get("id") else None
        if fresh_row:
            row = fresh_row
        current_kind = str((row.get("extra") or {}).get("current_kind") or "gen")
        step = {
            "goal": row.get("goal", ""),
            "checkpoint_criteria": row.get("checkpoint_criteria", ""),
        }
        elapsed = self._subtask_seconds(row)
        self._add_budget(task_id, elapsed)
        raw_result = stored.get("result")
        result_data: dict[str, Any] = raw_result if isinstance(raw_result, dict) else {}
        error_text = str(stored.get("error") or result_data.get("error") or "")
        is_error = stored.get("status") == "error" or bool(error_text)

        # Chat-style header media + meta (file refs, model name / type / token
        # usage) are collected BEFORE the error check: the envelope reports
        # which model produced the artifact, so even a step that FAILED (a
        # rejected checkpoint or a camera that answered but was then rejected)
        # keeps the image and its model/tokens in the conversation, exactly
        # like the chat header. The task view renders them regardless of the
        # step status.
        media: dict = {}
        for key in ("file_path", "file_name", "file_type", "file_size", "message_id"):
            value = stored.get(key) if key in stored else result_data.get(key)
            if value:
                media[key] = value
        meta: dict = {}
        for key in ("model_name", "model_type", "usage"):
            value = stored.get(key) if key in stored else result_data.get(key)
            if value:
                meta[key] = value
        backend: dict = {}
        for key in ("backend_prompt", "backend_params"):
            value = stored.get(key) if key in stored else result_data.get(key)
            if value:
                backend[key] = value
        merged_extra = {**(row.get("extra") or {}), "subtask_queue_id": queue_id, "media": media, **meta, **backend}

        if is_error:
            row_extra = row.get("extra") or {}
            if row_extra.get("polish_used") and current_kind == "repair":
                # The polish edit is optional: its failure must not discard the
                # image the validator already accepted. Keep the best candidate.
                logger.warning(
                    f"task {task_id} step {idx + 1}: polish edit failed ({error_text[:120]}) — keeping the best candidate"
                )
                self._finish_best_effort(task, row, idx, elapsed, str(row.get("goal") or ""), merged_extra)
                return "done"
            if media or meta:
                update_step(row["id"], extra=merged_extra)
            self._end_step(
                task_id,
                row["id"],
                status="failed",
                exec_seconds=elapsed,
                last_error=error_text[:500] or "subtask failed",
            )
            self._clear_task_stage(task)
            logger.warning(f"task {task_id} step {idx + 1}: subtask failed — continuing")
            update_task(task_id, next_step_index=idx + 1)
            return "done"

        response_text = str(stored.get("response") or result_data.get("response") or "")
        result_text = response_text or "done"
        if current_kind == "repair":
            # The media envelope echoes the technical repair instruction (with
            # the English prompt). Never show it as the step body — the step
            # keeps its own localized goal.
            result_text = str(row.get("goal") or "") or "done"
        # The verifier input is the step body plus, for an image artifact, a
        # description of the produced picture (the verifier is a text-only
        # reasoning call — see _describe_step_image).
        result_text, checkpoint_input = _artifact_result_text(result_text, media)
        image_note = ""
        if media.get("file_path"):
            # The artifact name ALWAYS reaches the verifier (a media step whose
            # description could not be produced must still be checkable against
            # "the file exists"). It stays out of the visible body: the image
            # card identifies the kept artifact, and a rejected polish name
            # must not replace it in the text.
            image_note, describe_seconds = self._describe_step_image(
                media,
                task.get("lang") or "ru",
                preview_data=str(stored.get("preview_data") or result_data.get("preview_data") or ""),
            )
            if describe_seconds:
                self._add_budget(task_id, describe_seconds)
            if image_note:
                checkpoint_input = checkpoint_input + "\n\n" + image_note
        # The continuity clause is added below (transient, by the cards the
        # step actually names). No generic «match the whole sheet» fallback:
        # it demanded entities the scene never contained and caused rewrites.
        # a normal checkpoint runs against the step's checkpoint_criteria
        # (e.g. "file exists, non-empty, matches expectation"). A verifier
        # rejection fails the step (the task continues), matching the
        # attempts-exhausted semantics of a direct step.
        # Universal artifact check (spec §10.3): a step type with an inspector,
        # a produced artifact and an available expected reference is judged in a
        # fixed order — the artifact against the expected content, then against
        # the instruction the generator received. A type without an inspector
        # (camera) or a failed description falls through to the criteria check.
        inspector = get_inspector(str(row.get("tool") or ""))
        artifact_step = bool(inspector and media.get("file_path"))
        # A corrective retry spends another call: keep the sum across all
        # attempts of this step so the task/administrator totals never lose
        # the rejected generations and their checkpoints.
        previous_extra = row.get("extra") or {}
        for usage_key in ("usage", "checkpoint_usage"):
            total = _merge_usage(
                previous_extra.get(f"{usage_key}_total") or previous_extra.get(usage_key),
                merged_extra.get(usage_key),
            )
            if total:
                merged_extra[f"{usage_key}_total"] = total
        # Spec §5: a TRANSIENT continuity clause travels into the checkpoint
        # input ONLY — the local ``step`` dict is never written back with
        # update_step, so the redo machinery keeps the planner's criteria.
        bible = task.get("visual_bible") or {}
        if _bible_has_content(bible) and str(row.get("tool") or "") in ("image_gen", "image_edit", "video_gen") and (
            artifact_step or str(step.get("checkpoint_criteria") or "").strip()
        ):
            clause = _continuity_clause(bible, str(step.get("goal") or ""), step.get("checkpoint_criteria") or "")
            if clause:
                step = {**step, "checkpoint_criteria": clause}
        checkpoint: dict = {}
        if artifact_step and not image_note:
            # A text verifier cannot see the picture: a failed description skips
            # the check instead of failing the step or burning an attempt.
            merged_extra["artifact_note"] = "description unavailable"
            logger.warning(f"task {task_id} step {idx + 1}: artifact description unavailable — check skipped")
        elif artifact_step:
            reference = self._source_reference(task_id, row, task)
            goal = str(row.get("goal") or "").strip()
            if reference or goal:
                checkpoint = run_media_checkpoint(
                    app,
                    step,
                    expected_reference=reference,
                    generation_prompt=str(merged_extra.get("backend_prompt") or ""),
                    artifact_description=image_note,
                    lang=task.get("lang") or "ru",
                )
                self._add_budget(task_id, float(checkpoint.get("exec_seconds") or 0.0))
                if checkpoint.get("usage"):
                    merged_extra["checkpoint_usage"] = {
                        "prompt_tokens": int(checkpoint["usage"].get("prompt_tokens") or 0),
                        "completion_tokens": int(checkpoint["usage"].get("completion_tokens") or 0),
                    }
        if not artifact_step and str(step.get("checkpoint_criteria", "") or "").strip():
            checkpoint = run_checkpoint(app, step, checkpoint_input, lang=task.get("lang") or "ru")
            self._add_budget(task_id, float(checkpoint.get("exec_seconds") or 0.0))
            if checkpoint.get("usage"):
                merged_extra["checkpoint_usage"] = {
                    "prompt_tokens": int(checkpoint["usage"].get("prompt_tokens") or 0),
                    "completion_tokens": int(checkpoint["usage"].get("completion_tokens") or 0),
                }
        # Every produced artifact is kept: the fallback pick needs ALL attempts,
        # not only the last (the last one is not always the closest).
        generations_used = int(previous_extra.get("generations_used") or 0)
        repairs_used = int(previous_extra.get("repairs_used") or 0)
        if current_kind == "repair":
            repairs_used += 1
            merged_extra["repairs_used"] = repairs_used
        else:
            generations_used += 1
            merged_extra["generations_used"] = generations_used
        if media.get("file_path"):
            merged_extra["candidates"] = [
                *(previous_extra.get("candidates") or []),
                {
                    "file_path": media.get("file_path"),
                    "file_name": media.get("file_name"),
                    "file_type": media.get("file_type"),
                    "file_size": media.get("file_size"),
                    "kind": current_kind,
                    "attempt": int(row.get("attempts") or 0),
                    "verdict": checkpoint.get("verdict") if checkpoint else None,
                    "severity": checkpoint.get("severity") if checkpoint else None,
                    "repairable": bool(checkpoint.get("repairable")) if checkpoint else False,
                    "score": checkpoint.get("score") if checkpoint else None,
                    "explanation": str(checkpoint.get("explanation") or "") if checkpoint else "",
                    "mismatches": (checkpoint.get("mismatches") or []) if checkpoint else [],
                    "at": _now_iso(),
                },
            ]
        max_attempts = int(self._cfg("TASK_STEP_MAX_ATTEMPTS", TASK_STEP_MAX_ATTEMPTS))
        max_repairs = int(self._cfg("TASK_STEP_MAX_REPAIRS", 3))
        if checkpoint and self._should_polish_accepted(row, checkpoint, previous_extra, current_kind, media):
            # The validator accepted the picture but named minor defects (wrong
            # style, lighting, a small detail). One corrective edit is worth a
            # try; if it is rejected below, the best of ALL candidates wins.
            note = _polish_note(checkpoint, task.get("lang") or "ru")
            update_step(
                row["id"],
                status="pending",
                result=result_text,
                extra={
                    **merged_extra,
                    "pending_action": "repair",
                    "repair_source": media,
                    "corrective_note": note,
                    "polish_used": True,
                    "polish_style": _is_style_polish(checkpoint),
                    "subtask_polls": 0,
                },
            )
            self._log_attempt(row["id"], int(row.get("attempts") or 0), True, note)
            logger.info(
                f"task {task_id} step {idx + 1}: accepted with minor defects — scheduling one polish edit"
            )
            return "done"
        if checkpoint and not checkpoint.get("verdict"):
            if previous_extra.get("polish_used") and current_kind == "repair":
                logger.info(
                    f"task {task_id} step {idx + 1}: polish edit rejected — keeping the best of all candidates"
                )
                self._finish_best_effort(task, row, idx, elapsed, result_text, merged_extra)
                return "done"
            reason = str(checkpoint.get("explanation", ""))
            attempts = int(row.get("attempts") or 0)
            # Anti-loop: the same rejection after a corrective retry means the
            # note did not change anything — another run would repeat it.
            from app.tasks.continuity import goal_signature

            previous_reason = str(previous_extra.get("corrective_note") or "")
            repeated = bool(reason and previous_reason) and goal_signature(reason) == goal_signature(previous_reason)
            if repeated and attempts < max_attempts:
                logger.warning(
                    f"task {task_id} step {idx + 1}: the same rejection repeated "
                    f"(attempt {attempts}/{max_attempts}) — accepting the artifact instead of regenerating"
                )
                merged_extra["artifact_note"] = "repeated rejection accepted"
                checkpoint = {**checkpoint, "verdict": True, "explanation": reason}
            if not repeated:
                repairable = bool(checkpoint.get("repairable"))
                if current_kind == "gen" and repairable and repairs_used < max_repairs:
                    action = "repair"
                elif generations_used < max_attempts:
                    action = "gen"
                else:
                    action = "best"
                if action == "repair":
                    # A local defect: one edit of THIS artifact before the next
                    # generation (cheaper than a full diffusion run).
                    update_step(
                        row["id"],
                        status="pending",
                        result=result_text,
                        extra={
                            **merged_extra,
                            "pending_action": "repair",
                            "repair_source": media,
                            "corrective_note": reason,
                            "subtask_polls": 0,
                        },
                    )
                    self._log_attempt(row["id"], attempts, False, reason)
                    logger.info(
                        f"task {task_id} step {idx + 1}: repairable defect — scheduling edit "
                        f"({repairs_used}/{max_repairs}) before the next generation"
                    )
                    return "done"
                if action == "gen":
                    update_step(
                        row["id"],
                        status="pending",
                        result=result_text,
                        extra={
                            **merged_extra,
                            "pending_action": "gen",
                            "corrective_note": reason,
                            "subtask_polls": 0,
                        },
                    )
                    self._log_attempt(row["id"], attempts, False, reason)
                    logger.warning(
                        f"task {task_id} step {idx + 1}: subtask checkpoint rejected "
                        f"(generation {generations_used}/{max_attempts}) — retrying with the mismatch in the prompt"
                    )
                    return "done"
                # All generations and repairs are spent: keep the closest one.
                # The last verdict is logged too, otherwise the view stops at
                # the previous attempt and under-reports the attempt count.
                self._log_attempt(row["id"], attempts, False, reason)
                self._finish_best_effort(task, row, idx, elapsed, result_text, merged_extra, checkpoint)
                return "done"
        if media.get("file_path"):
            self._prune_candidates(merged_extra, media, task.get("user_id"))
        self._end_step(
            task_id,
            row["id"],
            status="passed",
            exec_seconds=elapsed,
            result=result_text,
            checkpoint_result=str(checkpoint.get("explanation", "")),
            checkpoint_verdict=bool(checkpoint.get("verdict")) if checkpoint else None,
        )
        self._clear_task_stage(task)
        update_step(row["id"], extra=merged_extra)
        if checkpoint:
            self._log_attempt(row["id"], int(row.get("attempts") or 1), True, str(checkpoint.get("explanation") or ""))
        logger.info(f"task {task_id} step {idx + 1}: subtask completed ({queue_id})")
        update_task(task_id, next_step_index=idx + 1)
        return "done"

    def _extract_facts_text(self, task: dict, text: str) -> None:
        """Feed the user's long-term memory from a task answer (Tasks ↔ SLM, v12.6).

        Mirrors the chat's post-answer extraction: the queue schedules a
        ``memory_extract_task`` on the background queue, which only runs while the
        user queues are empty, so the executor never blocks on the model and the
        model is never loaded mid-conversation. Error fallbacks (the localized
        ⚠️ notice) and short texts are not memories.
        """
        text = str(text or "")
        if not text.strip() or len(text) <= 20 or text.strip().startswith("⚠️"):
            return
        app = self.app
        queue = getattr(app, "request_queue", None)
        schedule = getattr(queue, "add_memory_extract_task", None)
        if not callable(schedule):
            return
        try:
            schedule(
                task.get("user_id") or "",
                f"task:{task['id']}",
                task.get("title") or "",
                text[:3000],
                task.get("lang") or "ru",
            )
        except Exception as e:
            logger.warning(f"task {task['id']}: fact extraction thread failed to start: {e}")

    def _maybe_extract_facts(self, task: dict, row: dict, result_text: str) -> None:
        """Extract facts from a passed llm step's Q&A only (chat parity).

        Tool-produced fragments (search/rag/calculate) are data, not user facts.
        """
        if str(row.get("tool") or "llm") != "llm":
            return
        self._extract_facts_text(task, result_text)

    def _finalize(self, task: dict) -> None:
        """Plan exhausted → the final answer over the accumulated results.

        Order (M3): generate → persist the final step → terminal status, so a
        crash between steps cannot lose the summary.
        """
        app = self._require_app()
        task_id = task["id"]
        lang = task.get("lang") or "ru"
        final_meta: dict[str, Any] = {}
        failed_steps = [
            row for row in get_task_steps(task_id) if str(row.get("status") or "") == "failed"
        ]
        text = _run_final_summary(app, task, meta_out=final_meta)
        # The final answer is itself a reasoning call — its seconds count into
        # the task total even when the text is reused from the last step.
        self._add_budget(task_id, float(final_meta.get("exec_seconds") or 0.0))
        if not text:
            from app.llamacpp_client import _tr

            text = f"⚠️ {_tr(_FALLBACK_NO_FINAL, lang=lang)}"
        if failed_steps:
            # Measured 2026-11-27: a crawl step failed, the rest passed, and the
            # task reported success as if every source had been read. A partial
            # result is fine; presenting it as complete is not.
            from app.llamacpp_client import _tr

            notice = _tr(_PARTIAL_RESULT_NOTICE, lang=lang).format(count=len(failed_steps))
            text = f"⚠️ {notice}\n\n{text}"
        # The final summary must not repeat the last step's answer verbatim
        # (a one-step task's summary IS that answer — the user saw it twice).
        last_step = _last_meaningful_step(task_id)
        if last_step and _results_match(text, str(last_step.get("result") or "")):
            text = str(last_step.get("result") or "")
            # Reuse the step's header meta; its media is NOT reused — the
            # artifact belongs to the result card below, not to the answer.
            final_meta = {k: v for k, v in dict(last_step.get("extra") or {}).items() if k != "media"}
        self._clear_running_step(task_id)
        add_final_step(task_id, text, meta={**final_meta, **_final_extras(task_id, text)})
        self._extract_facts_text(task, text)
        update_task(task_id, status="completed", completed_at=_now_iso())
        logger.info(f"task {task_id} completed")
        self._publish_task_update(task_id)

    def _budget_expired(self, task: dict) -> None:
        """accumulated >= budget ⇒ expired + final summary from the results so far.

        Order (M3): summary persisted BEFORE the terminal status write.
        """
        app = self._require_app()
        task_id = task["id"]
        lang = task.get("lang") or "ru"
        final_meta: dict[str, Any] = {}
        text = _run_final_summary(app, task, meta_out=final_meta)
        if not text:
            from app.llamacpp_client import _tr

            text = f"⚠️ {_tr(_FALLBACK_BUDGET_NO_SUMMARY, lang=lang)}"
        self._clear_running_step(task_id)
        add_final_step(task_id, text, meta={**final_meta, **_final_extras(task_id, text)})
        self._extract_facts_text(task, text)
        update_task(task_id, status="expired", abort_reason="budget_expired", completed_at=_now_iso())
        logger.info(f"task {task_id} expired (budget) — final summary recorded")
        self._publish_task_update(task_id)

    def _cancel_task(self, task: dict) -> None:
        """User abort (API stop, Task 9): running step marked, terminal cancelled."""
        task_id = task["id"]
        running = get_running_step(task_id)
        if running:
            self._current_step_id = None
            update_step(
                running["id"],
                status="interrupted",
                interrupt_reason="user_cancel",
                finished_at=_now_iso(),
            )
        self._clear_running_step(task_id)
        update_task(task_id, status="cancelled", completed_at=_now_iso())
        logger.info(f"task {task_id} cancelled by user")
        self._publish_task_update(task_id)


# ── Module-level singleton (same pattern as the resource manager) ───────

_EXECUTOR: TaskExecutor | None = None
_executor_lock = threading.Lock()


def get_task_executor(app: FlaiApp | None = None) -> TaskExecutor:
    """Module-level singleton accessor (app required on the first call)."""
    global _EXECUTOR
    with _executor_lock:
        if _EXECUTOR is None:
            if app is None:
                raise RuntimeError("get_task_executor(app) requires the app on first call")
            _EXECUTOR = TaskExecutor(app=app)
        return _EXECUTOR


def stop_task_executor(timeout: float = 3.0) -> None:
    """Stop the singleton executor if one is running (graceful shutdown / tests)."""
    with _executor_lock:
        executor = _EXECUTOR
    if executor is not None:
        executor.stop(timeout=timeout)
