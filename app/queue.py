# app/queue.py
import ast
import contextlib
import hashlib
import hmac
import json
import os
import re
import re as _re
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import redis
from flask_babel import force_locale

from app import db, metrics_store
from modules.audio import AudioTooLongError

from .code_check import check_answer
from .db import (
    INDEX_STATUS_FAILED,
    INDEX_STATUS_INDEXED,
    INDEX_STATUS_INDEXING,
    INDEX_STATUS_PENDING,
    get_current_time_for_db,
    save_document,
    save_message,
    update_document_index_status,
)
from .engine.loop import LoopResult, Turn, run_tool_loop
from .engine.session import ChatSession
from .events import get_events_publisher
from .leaked_calls import LeakedCallFilter, parse_leaked_tool_calls
from .llamacpp_client import (
    _repetition_cutoff,
    _strip_generic_reasoning,
    _strip_thinking_tags,
    strip_repetition_loop,
)
from .model_config import get_model_config
from .model_status import answer_model_type
from .svg_answer import SvgBlockFilter
from .text_hygiene import normalize_answer_sentinels, sanitize_foreign_script_insertions
from .tools import (
    MAX_TOOL_ITERATIONS,
    ToolCallLoopGuard,
    cap_reached_message,
    execute_tool,
    get_tool_definitions,
    invalid_arguments_message,
    parse_tool_arguments,
    repeated_call_message,
    select_tool_definitions,
    transcript_safe_calls,
    unavailable_tool_message,
)
from .utils import (
    N_,
    begin_usage_account,
    check_document_quota,
    current_usage_account_id,
    estimate_tokens,
    finish_usage_account,
    format_prompt,
    format_rag_context,
    get_current_time_in_timezone,
    get_current_time_in_timezone_for_db,
    get_image_dimensions,
    save_uploaded_file,
)

_FILE_NAME_ONLY = _re.compile(
    r"[^\s/\\]+\.(?:md|markdown|txt|csv|json|svg|docx|xlsx|pdf|doc)\b",
    _re.IGNORECASE,
)


# Tools that put a file in the user's library: a turn where every call of one of
# them was refused must not end with "saved as X" (measured 2026-11-28: four
# refusals, then a confirmation naming a file that never existed).
_FILE_WRITING_TOOLS = frozenset({"write_document", "edit_document", "restore_document_version"})
_RUN_PYTHON_SAVED_RE = _re.compile(r"(?m)^(?:Saved documents|Сохранённые документы): ")
_DOCUMENT_NOT_SAVED_NOTICE = N_(
    "The file was not created: the write was refused by content validation. The text above is not saved."
)
_DOCUMENT_LEAKED_CALL_NOTICE = N_(
    "The file was not created: the answer printed the tool call as text. The text above is not a saved document."
)
# Retrieval tools return evidence, never an answer. A turn that ends without
# prose must not present their raw output as the reply: measured 2026-12-12,
# five rag_search rounds exhausted the loop, the model printed another call as
# text, and the chat showed five spreadsheet fragments as the "report".
_RETRIEVAL_TOOLS = frozenset({"rag_search", "web_search", "read_page", "history_search", "list_documents"})


_INSTRUCTION_SHINGLE = 8
_INSTRUCTION_LEAK_MIN = 12

# Models whose work must be serialized on the card. A task that needs one of
# them runs inside the worker's `_gpu_lock`; a task that does not must take the
# lock itself when it calls a model. Measured 2026-12-02: a transcription task
# was classified as "multimodal" through its audio `file_type`, the worker took
# the lock, and the pre-transcription router call took the same non-reentrant
# lock inside the task — the request sat at "waiting for GPU" forever.
_GPU_LOCK_MODELS = ("multimodal", "reasoning", "embedding", "wemm_video")


def _is_instructions_result(text: str) -> bool:
    """Did a result carry a skill body rather than work product?"""
    from app.tools import INSTRUCTIONS_PREFIX

    # The marker can follow a one-line preamble the model wrote before copying the
    # body, so match it anywhere, not only at the start.
    return INSTRUCTIONS_PREFIX in str(text or "")


def _repeats_instructions(text: str, bodies: list[str]) -> bool:
    """Does the answer reproduce a skill body it was given as instructions?

    Measured 2026-11-27: after two invalid drawings the model printed the skill's
    body as its answer. The check is on word sequences, not on headings, so a
    paraphrase of the instructions still passes — that is not what was measured.
    """
    if not bodies or not str(text or "").strip():
        return False

    def shingles(value: str) -> set[tuple[str, ...]]:
        words = re.findall(r"\w+", value.lower())
        size = _INSTRUCTION_SHINGLE
        return {tuple(words[i : i + size]) for i in range(max(0, len(words) - size + 1))}

    answer = shingles(str(text))
    if not answer:
        return False
    for body in bodies:
        body_shingles = shingles(body)
        if not body_shingles:
            continue
        shared = len(answer & body_shingles)
        # A leak is the body standing in for the answer, not an answer that
        # borrows a phrase: the share is measured against the shorter side, so a
        # long body does not need to be copied whole to be recognised.
        if shared >= _INSTRUCTION_LEAK_MIN and shared / min(len(answer), len(body_shingles)) >= 0.5:
            return True
    return False


def _tool_saved_file(name: str, result: str) -> bool:
    """Did this tool call leave at least one file in the user's library?"""
    text = str(result or "")
    if name in _FILE_WRITING_TOOLS:
        return not text.startswith("⚠️ ")
    if name == "run_python":
        return bool(_RUN_PYTHON_SAVED_RE.search(text))
    return False


def _turn_saved_any_file(executed_calls: list[tuple[str, str]]) -> bool:
    return any(_tool_saved_file(name, result) for name, result in executed_calls)


def _corrective_file_tool(tools_used: tuple[str, ...], allowed_tools: frozenset[str]) -> str:
    """Which tool the missing-file corrective round should force.

    A data task that already ran ``run_python`` without writing its output
    belongs to the interpreter: forcing ``write_document`` there produced a
    markdown apology instead of the requested chart and table (measured
    2026-12-21). Ordinary file requests keep the document writer.
    """
    if "run_python" in allowed_tools and "run_python" in tuple(tools_used):
        return "run_python"
    return "write_document"


def _needs_file_round(
    file_named: bool, tools_used: tuple[str, ...], executed_calls: list[tuple[str, str]]
) -> bool:
    """Does this turn owe the user one more round about a file?

    Either the request named a file that was never written, or every write was
    refused and the answer would otherwise stand as the last word on a file that
    does not exist.
    """
    if file_named and not _turn_saved_any_file(executed_calls):
        return True
    return _file_not_saved(executed_calls)


# A tool call whose arguments were left out of the next round. It is valid JSON on
# purpose: llama-server re-parses every call in the history, and a string cut as
# text is not JSON any more (see RedisRequestQueue._bound_tool_context).
_OMITTED_ARGUMENTS = json.dumps({"_omitted": "the arguments were left out to fit the context window"})

# String fields of a call whose value is replaced with a note (a written page, a
# table body): the small fields stay, so the model still sees what it called.
_ARGUMENT_VALUE_MAX_CHARS = 2000


def _bounded_arguments(arguments: str) -> str:
    """A call's arguments that fit the budget and still parse.

    Cutting the JSON string as text broke it, and llama-server refused the whole
    next request in 3 ms (measured 2026-12-10: a 14 KB page in one
    write_document call). The long values are replaced with a note instead and the
    call is serialized back: the name, the format and the shape survive, so the
    model does not read its own call as one it never made.
    """
    try:
        parsed = json.loads(arguments)
    except ValueError:
        return _OMITTED_ARGUMENTS
    if not isinstance(parsed, dict):
        return _OMITTED_ARGUMENTS
    shortened: dict[str, Any] = {}
    replaced = False
    for key, value in parsed.items():
        if isinstance(value, str) and len(value) > _ARGUMENT_VALUE_MAX_CHARS:
            shortened[key] = f"[left out to fit the context window: {len(value)} characters]"
            replaced = True
        else:
            shortened[key] = value
    return json.dumps(shortened, ensure_ascii=False) if replaced else _OMITTED_ARGUMENTS


def _saved_file_answer(executed_calls: list[tuple[str, str]]) -> str:
    """The writer's own result, for a round that failed after a file was written.

    Measured 2026-12-10: the model wrote a 14 KB page, the follow-up round was
    refused by llama-server, and the answer told the person the file was not
    created — while it sat in the library. The writer's result is the truthful
    answer when nothing else arrived.
    """
    for name, result in reversed(executed_calls):
        if _tool_saved_file(name, result):
            return str(result).strip()
    return ""


def _clip_has_audio(path: str) -> bool:
    """Whether a clip carries a soundtrack at all — a silent clip is a valid case."""
    import subprocess

    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", path],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0 and bool(probe.stdout.strip())


def _extract_clip_frames(path: str, count: int, work: Path) -> list[Path]:
    """``count`` stills, one per scene when the clip has that many, scaled to 768 px.

    A cut is where the picture changes, so a still taken there shows the new shot
    instead of the middle of the old one. The fallback is equidistant midpoints,
    which is all that could be done before scene detection existed.
    """
    import subprocess

    from app.video_frames import scene_cuts, select_frame_times

    frames: list[Path] = []
    length = 0.0
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
            capture_output=True,
            text=True,
            timeout=60,
        )
        length = float(out.stdout.strip() or 0) if out.returncode == 0 else 0.0
    except (OSError, ValueError, subprocess.SubprocessError):
        length = 0.0
    moments = select_frame_times(length, scene_cuts(path) if length > 0 else [], count) or [0.0]
    for index, moment in enumerate(moments):
        frame = Path(work) / f"frame-{index:02d}.jpg"
        try:
            result = subprocess.run(
                ["ffmpeg", "-y", "-ss", f"{moment:.3f}", "-i", path, "-frames:v", "1",
                 "-vf", "scale='min(768,iw)':-2", "-q:v", "2", str(frame)],
                capture_output=True,
                timeout=120,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode == 0 and frame.is_file() and frame.stat().st_size:
            frames.append(frame)
    return frames


def _file_not_saved(executed_calls: list[tuple[str, str]]) -> bool:
    """Did this turn try to write a file and fail every single time?

    A refused write followed by a successful retry is not a failure. Only a turn
    where nothing reached the library is one the answer must not call "saved".
    A drawing pasted into the answer is no longer a substitute for a file: it is
    shown, not stored, so it cannot make a failed write look successful.
    """
    file_calls = [(name, result) for name, result in executed_calls if name in _FILE_WRITING_TOOLS]
    if not file_calls:
        return False
    return not any(not str(result).startswith("⚠️ ") for _, result in file_calls)


def _refused_html_page(tool_calls: list[dict[str, Any]], result: str) -> str:
    """The page a refused write_document call already carried, if any.

    Measured 2026-12-07: the model produced a complete HTML page as the
    ``write_document`` arguments, the tool refused it (HTML is a chat block, not
    a document), and the retry emitted raw LF inside the generated JSON —
    llama-server answered 500 twice and the user got a generic tool-call error.
    The page existed all along in the refused call; return it so the turn can
    deliver it as a ```html block instead of asking the model again.
    """
    if not str(result).startswith("⚠️ "):
        return ""
    for call in tool_calls:
        function = call.get("function") or {}
        if function.get("name") != "write_document":
            continue
        arguments, usable = parse_tool_arguments(function.get("arguments"), None)
        if not usable:
            continue
        content = arguments.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        head = content.lstrip()[:500].lower()
        if "<!doctype html" in head or "<html" in head:
            return content
    return ""


_LEAKED_FILE_CALL = re.compile(
    r"(?im)^[\s`]*(?:write_document|edit_document|restore_document_version)\s*\("
)


def _leaked_file_call(text: str) -> bool:
    """Does the answer print a file-writing tool call instead of making it?

    Measured 2026-11-28 (E16): one drawing run answered with 6 466 characters of
    ``write_document(name=..., format="svg", content="<svg …`` and wrote no file.
    The raw call is a dump, not an answer, and the person must be told the file
    does not exist. Only a call that starts a line counts — a sentence that
    mentions the tool by name is prose.
    """
    return bool(_LEAKED_FILE_CALL.search(str(text or "")))


# A completed creation claim, not an intention: the infinitive "to save" in a
# plan is not a claim, the past tense is. Measured 2026-11-29 (E07): the answer
# said it had created a spreadsheet with no tool call and no row, and the
# corrective round did not fire because the request named no file.
_FILE_CLAIM_RE = re.compile(
    r"(?i)\b(?:создал[аи]?|создан[аоы]?|сохранил[аи]?|сохран[её]н[аоы]?|"
    r"записал[аи]?|записан[аоы]?|сформировал[аи]?|сформирован[аоы]?|"
    r"saved|created|wrote|written|generated)\b"
)


# A promise of an action that has not happened: "Now I'll ping the first one".
# Measured 2026-11-29 (D02): the loop accepted that sentence as the answer and
# ended the turn after the search, with no ping and no report. Measured again
# 2026-12-03: an answer that opened with the Russian "Now I will create the
# penalty PDF:" was accepted because the word for "now" was missing from the
# verb markers, so the corrective round never fired. The verb list is
# deliberately small and paired with a first-person future marker, so an answer
# that merely says "I'll explain" does not trigger a round.
_PROMISE_ACTION_RE = re.compile(
    r"(?i)(?:\b(?:i'?ll|i will|let me|i'?m going to)\b.{0,80}?"
    r"\b(?:ping|search|find|check|save|create|write|read|run|look)\b|"
    r"\b(?:сейчас|теперь|далее|затем|следом)\b.{0,80}?"
    r"\b(?:провер|найд|сохран|созда|запиш|посмотр|запущ|выполн)\w*\b|"
    # A bare first-person future at the start of the answer: measured
    # 2026-12-03, a reply opened with the Russian "I will check the plan:" and
    # nothing was performed.
    r"(?:^|[.!?]\s*)(?:проверю|найду|сохраню|создам|запишу|посмотрю|запущу|"
    r"выполню|оформлю|сгенерирую|переведу|сделаю)\b|"
    # A background task announced as done is the same empty promise: measured
    # 2026-12-13, a reply announced a background task scheduled for 16:35 while
    # no task existed.
    r"(?:задач\w*\s+(?:поставлен|создан|запущен|запланирован)\w*)|"
    r"(?:(?:поставил|создал|запустил|запланировал)\w*\s+(?:фонов\w*\s+)?задач\w*)|"
    r"(?:background\s+task\s+(?:has\s+been\s+)?(?:created|scheduled|started|queued))|"
    r"(?:(?:created|scheduled|started|queued)\s+(?:a\s+)?background\s+task))"
)


def _promises_action(text: str) -> bool:
    """Does the answer announce an action instead of performing it?"""
    return bool(_PROMISE_ACTION_RE.search(str(text or "")))


# "Save a report" names no file, so the file-name pattern missed it and the turn
# could end without writing anything (measured 2026-11-29, D02 run 3: the ping
# was reported, no file existed). The verb+noun pair is what marks the request
# as asking for a written artifact.
_SAVE_FILE_ASK_RE = re.compile(
    r"(?i)(?:\b(?:save|write|create|make|produce)\b.{0,60}?"
    r"\b(?:file|report|document|note|table|spreadsheet|diagram|list)\b|"
    r"\b(?:сохран|запиш|созда|оформ|сдела)\w*\b.{0,60}?"
    r"\b(?:файл|отчёт|документ|заметк|таблиц|схем|список)\w*)"
)


# An HTML page is answered as a ```html block, so "make it in one HTML file" is a
# format instruction, not a request for a document (v13.9). Without this carve-out
# the missing-writer round demanded write_document for a finished page and the
# turn ended on a stray tool call instead of the page (measured 2026-12-11).
_PAGE_ASK_RE = re.compile(r"(?i)(?:\bhtml\b|веб-?страниц|\bweb\s*page\b|страниц\w*\s+в\s+браузер)")
# The same words plus "save/keep" are a real document request ("save the page in
# your documents") and keep the writer round.
_PAGE_KEEP_RE = re.compile(r"(?i)(?:сохран|save|keep|остав).{0,40}(?:страниц|\bpage\b|\bhtml\b)")


def _file_asked(text: str) -> bool:
    """Does the request ask for a written artifact, with or without a file name?"""
    body = str(text or "")
    if _FILE_REQUEST.search(body):
        return True
    if not _SAVE_FILE_ASK_RE.search(body):
        return False
    return not (_PAGE_ASK_RE.search(body) and not _PAGE_KEEP_RE.search(body))


def _answer_claims_file(text: str) -> bool:
    """Does the answer say it created a file? (The library is checked separately.)

    A negated claim — the localized "the file was not created" notice — is not a
    claim: without this the guard would fire on its own warning sentence.
    """
    body = str(text or "")
    if not _FILE_REQUEST.search(body):
        return False
    for match in _FILE_CLAIM_RE.finditer(body):
        prefix = body[max(0, match.start() - 12) : match.start()].casefold()
        if re.search(r"(?:не|not)\s*$", prefix) or prefix.rstrip().endswith("n't"):
            continue
        return True
    return False


def _requested_file_name(text: str) -> str:
    """The file name a message asks to save, without the words around it."""
    quoted = _re.search(r"[\"«“„']([^\"»”'«]{1,80})[\"»”']", str(text or ""))
    if quoted and _FILE_NAME_ONLY.fullmatch(quoted.group(1).strip()):
        return quoted.group(1).strip()
    matches = _FILE_NAME_ONLY.findall(str(text or ""))
    return matches[-1] if matches else ""


_FILE_REQUEST = _re.compile(
    r"\b[\w\- .()]{1,60}\.(?:md|markdown|txt|csv|json|svg|docx|xlsx|pdf|doc)\b",
    _re.IGNORECASE,
)

# A chat edit that explicitly asks to change the picture's lighting or colour
# must not be tone-matched back to the source; every other chat edit is.

_EDIT_TONE_CHANGE_RE = re.compile(
    r"(?:ярч|темн|светл|контраст|насыщ|освещ|экспозиц|оттен|тепле|холодн|"
    r"ч[её]рно-?\s*бел|монохром|black\s+and\s+white|"
    r"bright|dark|light|contrast|saturat|exposure|colou?r|tone|warm|cool|hue|shade|"
    r"monochrome|grayscale)\w*",
    re.IGNORECASE,
)


def _parse_remember_json(llm_response: str) -> list[str]:
    """Parse remember response JSON: {"confirmed": true, "facts": [...]}"""
    try:
        # Extract JSON from response
        start = llm_response.find("{")
        end = llm_response.rfind("}") + 1
        if start == -1 or end <= start:
            return []
        data = json.loads(llm_response[start:end])
        if data.get("confirmed"):
            return data.get("facts", [])  # type: ignore[no-any-return]
        return []
    except Exception:
        return []


def _publish_document_index_event(app, user_id: str, doc_id: str, index_status: str) -> None:
    """Publish a document_indexed event to the user's SSE stream (module-level)."""
    publisher = get_events_publisher()
    if publisher is None:
        return
    publisher.publish(
        user_id,
        "document_indexed",
        {
            "doc_id": doc_id,
            "index_status": index_status,
        },
    )


def _run_document_indexing(
    app,
    doc_id: str,
    file_path: str,
    user_id: str,
    indexing_started_at: str | None,
    publish: Callable[[str], None],
    lang: str = "ru",
) -> tuple[bool, str, str, bool]:
    """Extract, chunk, embed and upsert one document; mark it INDEXED on success.

    The indexing core shared by the index_document queue task and the crawl task
    (which owns its own worker thread and indexes its freshly saved document
    synchronously). The caller owns the INDEXING status — it decides whether
    ``indexing_started_at`` is set or preserved — the FAILED status, the
    scanned-PDF OCR requeue and the SSE publish, so none of them is touched here.
    ``publish`` is called with a document index status once indexing succeeds.

    Returns ``(success, message, embedding_model, raised)``. ``raised`` is True
    when ``rag.index_document()`` threw, so a caller never mistakes an exception
    text for a scanned-PDF extraction failure.
    """
    rag = app.modules.get("rag")
    if not rag or not rag.available:
        error_msg = app.modules["base"]._("RAG module unavailable", lang)
        return False, error_msg, "unknown", False
    try:
        success, message = rag.index_document(user_id, doc_id, file_path)
    except Exception as e:
        app.logger.error(f"Indexing failed for doc {doc_id}: {e}")
        return False, str(e), "unknown", True
    if not success:
        return False, message, "unknown", False
    config = get_model_config("embedding")
    embedding_model = config.get("model_name", "unknown") if config else "unknown"
    update_document_index_status(
        doc_id,
        INDEX_STATUS_INDEXED,
        indexed_at=get_current_time_for_db(),
        indexing_started_at=indexing_started_at,
        embedding_model=embedding_model,
    )
    publish(INDEX_STATUS_INDEXED)
    # Extraction runs on the background queue, so the answer never waits for it.
    try:
        from app.config import graph_auto_extract_enabled

        queue = getattr(app, "request_queue", None)
        if queue is not None and graph_auto_extract_enabled(app):
            queue.enqueue_graph_extract(user_id, doc_id, 0)
    except Exception as exc:  # noqa: BLE001 — indexing succeeded either way
        app.logger.warning(f"graph: extraction not queued for {doc_id}: {exc}")
    return True, message, embedding_model, False


TOOL_STAGES: dict[str, str] = {
    "get_current_time": "getting_time",
    "calculator": "calculating",
    "time_calc": "calculating_date",
    "web_search": "searching_web",
    "rag_search": "searching_documents",
    "history_search": "searching_history",
    "camera_snapshot": "capturing_snapshot",
    "write_document": "writing_document",
    "edit_document": "editing_document",
    "restore_document_version": "restoring_document",
    "separate_stems": "separating_stems",
    "view_image": "viewing_image",
    "run_python": "running_code",
}


# `"format"` as it appears in a streamed argument string, before the JSON is complete.
_FORMAT_IN_STREAM = re.compile(r'"format"\s*:\s*"([A-Za-z0-9]+)"')


def tool_stage_from_prefix(tool_name: str, arguments: str = "") -> str | None:
    """The stage for a call whose arguments are still streaming, or None to wait.

    A drawing must not be announced as "writing a document" for the 25 seconds the
    model spends composing it. The format is the second field the model writes, so
    the answer arrives about a second into the stream; until then there is nothing
    honest to show and the previous stage stays. None means "call me again" — the
    caller stops asking once a stage comes back.
    """
    if tool_name == "write_document":
        found = _FORMAT_IN_STREAM.search(arguments or "")
        if found and found.group(1).lower() == "svg":
            return "creating_svg"
        # A document is a document from the first moment; the format only decides
        # whether it is a drawing. Measured: a call without a format key showed no
        # status at all for the whole generation.
        return "writing_document"
    return TOOL_STAGES.get(tool_name)


def tool_stage(tool_name: str, arguments: dict[str, Any] | None = None) -> str | None:
    """The progress stage for a finished call, or None when it needs no announcement."""
    if tool_name == "write_document" and (arguments or {}).get("format") == "svg":
        return "creating_svg"
    return TOOL_STAGES.get(tool_name)


def _chat_tools_for_turn(
    task: dict[str, Any] | None,
    tool_selection: tuple[str, ...] | None,
    lang: str = "ru",
    *,
    expose_tools: bool = True,
) -> list[dict[str, Any]] | None:
    """Tools offered to the chat loop for one turn.

    A dictated audio message carries no typed text (``display_text`` is present
    and empty), so its kernel selection is replaced with the full catalogue minus
    ``isolate_voice``. A normal web/API turn has no ``display_text`` key at all —
    it must keep the kernel's narrowed selection; rebuilding the full catalogue
    there exposed ``generate_music`` on every web message.
    """
    if not expose_tools:
        return None
    tools: list[dict[str, Any]] | None = select_tool_definitions(tool_selection, lang)
    data = (task or {}).get("data") or {}
    if "display_text" in data and not str(data.get("display_text") or "").strip():
        full = select_tool_definitions(None, lang) or []
        tools = [item for item in full if item["function"]["name"] != "isolate_voice"] or None
    return tools


class RedisRequestQueue:
    """Redis-based request queue with JSON serialization for security."""

    # Set while a chat session is being deleted: its requests must not start.
    SESSION_CANCEL_KEY_PREFIX = "session:cancelled:"

    def __init__(self, app, start_workers: bool = True):
        self.app = app
        self.logger = app.logger
        self.redis = redis.from_url(
            app.config["REDIS_URL"],
            decode_responses=True,
            socket_timeout=30,
            socket_connect_timeout=3,
            retry_on_timeout=True,
        )
        self.queue_key = "request_queue"
        self.slow_queue_key = "slow_request_queue"
        self.background_queue_key = "background_queue"
        self.crawl_queue_key = self.queue_key + ":crawl"
        self.processing_key = "processing_requests"
        self.slow_processing_key = "slow_processing_requests"
        self.background_processing_key = "background_processing"
        self.crawl_processing_key = self.crawl_queue_key + ":processing"
        self.results_key = "request_results"
        self.user_requests_key = "user_requests"
        # HMAC key for signing serialized data (prevent tampering)
        self.hmac_key = app.config.get("SECRET_KEY", "fallback-key").encode("utf-8")

        # NEW: Serialize ALL GPU-heavy operations globally to prevent OOM
        self._gpu_lock = threading.Lock()
        self._gpu_lock_local = threading.local()
        self._video_unload_lock = threading.Lock()
        # Shutdown event for graceful termination (created here so
        # stop_workers() is safe even when workers were never started, e.g. CLI).
        self._shutdown_event = threading.Event()
        # Per-thread count of pops that skipped a lower waiting class (app/priority.py).
        self._pop_state = threading.local()

        # Clean stale processing entries from previous runs (e.g. after container restart).
        # Workers are recreated — old in-flight tasks are orphaned and would show ⚡ forever.
        for stale_key in (self.processing_key, self.slow_processing_key, self.background_processing_key):
            stale_count = self.redis.hlen(stale_key)
            if stale_count:
                self.redis.delete(stale_key)
                self.app.logger.info(f"Cleaned {stale_count} stale entries from {stale_key}")
        # Reset user counts — tasks were orphaned above, counts would be inflated.
        self.redis.delete(f"{self.queue_key}:user_counts")

        if start_workers:
            self._migrate_ready_queues()
            self.start_worker()
        else:
            self.app.logger.info("RedisRequestQueue: workers NOT started (CLI/non-server process)")

    def _serialize(self, data: dict) -> str:
        """Serialize data to JSON with HMAC signature."""
        json_str = json.dumps(data, ensure_ascii=False)
        signature = hmac.new(self.hmac_key, json_str.encode("utf-8"), hashlib.sha256).hexdigest()
        return json.dumps({"data": json_str, "sig": signature}, ensure_ascii=False)

    def _deserialize(self, signed_json: str) -> dict | None:
        """Deserialize JSON with HMAC verification."""
        try:
            wrapper = json.loads(signed_json)
            json_str = wrapper["data"]
            stored_sig = wrapper["sig"]
            # Verify signature
            expected_sig = hmac.new(self.hmac_key, json_str.encode("utf-8"), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(stored_sig, expected_sig):
                self.logger.error("HMAC signature mismatch - possible tampering")
                return None
            return json.loads(json_str)  # type: ignore[no-any-return]
        except (json.JSONDecodeError, KeyError, TypeError) as e:
            self.logger.error(f"Failed to deserialize data: {e}")
            return None

    # ── Ready queue: a class orders it, a quantum bounds the wait ─────────────
    # The lanes used to be plain Redis lists, so a task's class lived only in its
    # payload. app/priority.py holds the policy and the properties it keeps; this
    # block is the Redis half of it.

    def _ready_key(self, queue_key: str) -> str:
        """The sorted set holding one lane's waiting tasks.

        A separate key rather than the list itself: an upgrade must be able to see
        the old list untouched, and a rollback must not read a sorted set as one.
        """
        return f"{queue_key}:ready"

    def _next_seq(self) -> int:
        return int(self.redis.incr(f"{self.queue_key}:seq"))

    def _enqueue_ready(self, queue_key: str, serialized: Any, user_class: Any = None) -> None:
        """Put a serialized task into its lane with the score its class earns."""
        from app.priority import score_for

        if user_class is None:
            user_class = (self._deserialize(serialized) or {}).get("user_class")
        self.redis.zadd(self._ready_key(queue_key), {serialized: score_for(user_class, self._next_seq())})

    def _ready_len(self, queue_key: str) -> int:
        return int(self.redis.zcard(self._ready_key(queue_key)) or 0)

    def _ready_entries(self, queue_key: str) -> list[Any]:
        return list(self.redis.zrange(self._ready_key(queue_key), 0, -1) or [])

    def _ready_position(self, queue_key: str, score: int) -> int:
        """How many tasks, this one included, sort no later than ``score``."""
        return int(self.redis.zcount(self._ready_key(queue_key), "-inf", score) or 0)

    def _pop_state_for(self) -> dict[str, int]:
        state = getattr(self._pop_state, "skipped", None)
        if state is None:
            state = {}
            self._pop_state.skipped = state
        return state

    def _take_lowest_class(self, ready_key: str) -> Any | None:
        """Take the oldest task of the lowest waiting class, if one is there."""
        from app.priority import band, class_of

        last = self.redis.zrange(ready_key, -1, -1, withscores=True) or []
        if not last:
            return None
        low, high = band(class_of(last[0][1]))
        candidates = self.redis.zrangebyscore(ready_key, low, high, start=0, num=1)
        if not candidates:
            return None
        if int(self.redis.zrem(ready_key, candidates[0]) or 0) != 1:
            return None  # another worker took it first
        return candidates[0]

    def _pop_ready(self, queue_key: str, timeout: int) -> Any | None:
        """Pop the next task of one lane: class order, with the quantum override.

        The override is what turns "class 0 goes first" into a bound: at
        ``QUANTUM`` consecutive pops that skipped a class, that class is served
        whether or not something better is waiting.
        """
        from app.priority import QUANTUM, class_of

        ready_key = self._ready_key(queue_key)
        state = self._pop_state_for()
        if state.get(ready_key, 0) + 1 >= QUANTUM:
            taken = self._take_lowest_class(ready_key)
            if taken is not None:
                state[ready_key] = 0
                return taken

        item = self.redis.bzpopmin(ready_key, timeout=timeout)
        if not item or not isinstance(item, (tuple, list)) or len(item) < 3:
            return None
        member, score = item[1], item[2]
        waiting = self.redis.zrange(ready_key, -1, -1, withscores=True) or []
        skipped_lower = bool(waiting) and class_of(waiting[0][1]) > class_of(score)
        state[ready_key] = state.get(ready_key, 0) + 1 if skipped_lower else 0
        return member

    def _migrate_ready_queues(self) -> int:
        """Move tasks left in the old FIFO lists into the ready sets, once.

        Idempotent: a lane that is not a list is skipped, and the old key is
        deleted only after every entry has been added.
        """
        moved = 0
        for lane in (self.queue_key, self.slow_queue_key, self.background_queue_key, self.crawl_queue_key):
            try:
                kind = self.redis.type(lane)
                if isinstance(kind, bytes):
                    kind = kind.decode("utf-8", "ignore")
                if kind != "list":
                    continue
                entries = self.redis.lrange(lane, 0, -1) or []
                for raw in entries:
                    self._enqueue_ready(lane, raw)
                self.redis.delete(lane)
                moved += len(entries)
            except Exception as exc:  # noqa: BLE001 - a stale list must not block startup
                self.app.logger.warning(f"Ready-queue migration failed for {lane}: {exc}")
        if moved:
            self.app.logger.info(f"Ready-queue migration: moved {moved} waiting task(s) into the priority sets")
        return moved

    def start_worker(self):
        """Start worker threads for the fast, slow and crawl task queues."""
        # Idempotence guard: two sets of worker threads would both blpop the
        # same queue and race for tasks (duplicate processing, missing logs).
        if getattr(self, "_workers_started", False):
            return
        self._workers_started = True
        self.app.logger.info("RedisRequestQueue: starting fast, slow and crawl workers")

        # NEW: Global GPU serialization locks
        if not hasattr(self, "_gpu_lock"):
            self._gpu_lock = threading.Lock()
        if not hasattr(self, "_gpu_lock_local"):
            self._gpu_lock_local = threading.local()
        if not hasattr(self, "_video_unload_lock"):
            self._video_unload_lock = threading.Lock()
        # Fast worker — text, audio, RAG, camera
        fast_thread = threading.Thread(target=self._worker_loop_fast, name="fast-worker", daemon=False)
        fast_thread.start()
        self._fast_worker_thread = fast_thread
        # Slow worker — image generation/editing
        slow_thread = threading.Thread(target=self._worker_loop_slow, name="slow-worker", daemon=False)
        slow_thread.start()
        self._slow_worker_thread = slow_thread
        # Crawl worker — site crawling (CPU-only HTTP, no GPU lock)
        crawl_thread = threading.Thread(target=self._worker_loop_crawl, name="crawl-worker", daemon=False)
        crawl_thread.start()
        self._crawl_worker_thread = crawl_thread
        self.app.logger.info("RedisRequestQueue: workers started (fast + slow + crawl)")

    def is_gpu_task_active(self) -> bool:
        """True while a worker holds the global GPU lock.

        The watchdog uses this to skip health checks during long in-flight
        model calls (a multimodal chat spans minutes), which would otherwise
        time out against the busy model and be miscounted as crash-loop
        failures. Plain calls take ``_gpu_lock`` but never set the
        ResourceManager busy flags.
        """
        try:
            return bool(self._gpu_lock and self._gpu_lock.locked())
        except Exception:
            return False

    @contextlib.contextmanager
    def gpu_lock_guard(self):
        """Hold the global GPU lock, reentrant on the thread that already holds it.

        Chat workers hold the lock for the whole request; a tool that calls the
        vision model inside that request must not deadlock on the same lock. A
        background-task step runs outside a worker and acquires the lock here so
        its vision work still goes through the serialized GPU gate.
        """
        depth = getattr(self._gpu_lock_local, "depth", 0)
        if depth:
            self._gpu_lock_local.depth = depth + 1
            try:
                yield
            finally:
                self._gpu_lock_local.depth = depth
            return
        with self._gpu_lock:
            self._gpu_lock_local.depth = 1
            try:
                yield
            finally:
                self._gpu_lock_local.depth = 0

    def stop_workers(self, timeout=30):
        """Signal workers to stop and wait for them to finish."""
        if not getattr(self, "_workers_started", False):
            return
        self.app.logger.info("RedisRequestQueue: signaling workers to stop")
        self._shutdown_event.set()
        if hasattr(self, "_fast_worker_thread"):
            self._fast_worker_thread.join(timeout=timeout)
        if hasattr(self, "_slow_worker_thread"):
            self._slow_worker_thread.join(timeout=timeout)
        if hasattr(self, "_crawl_worker_thread"):
            self._crawl_worker_thread.join(timeout=timeout)
        self.app.logger.info("RedisRequestQueue: workers stopped")

    # Task types that do NOT represent user chat activity for the Tasks
    # scheduler gate: stateless API service calls, background fact tasks and
    # document indexing/description. Everything else arriving through
    # add_request() counts as chat activity (text/image/video/RLM/reasoning/
    # crawl/transcribe-with-answer/api_image_edit).
    _NON_CHAT_ACTIVITY_TYPES = frozenset(
        {
            "api_embedding",
            "api_transcribe",
            "index_document",
            "reindex_all_embeddings",
            "describe_document_image",
            "describe_document_pdf",
            "fact_extraction_task",
            "fact_merge_task",
            "memory_extract_task",
            "session_summary_task",
            "graph_extract_task",
            "service_run",
        }
    )

    def _mark_chat_activity(self, task: dict[str, Any]) -> None:
        """Record chat activity for the Tasks gate; swallow any Redis error."""
        from app.tasks.gate import chat_activity_now

        if task.get("type") in self._NON_CHAT_ACTIVITY_TYPES:
            return
        data = task.get("data", {})
        # API service types (embeddings/transcriptions) and document indexing
        # travel in data.type, not top-level task_type.
        if data.get("type") in self._NON_CHAT_ACTIVITY_TYPES:
            return
        # Media sub-tasks of the Tasks subsystem must not keep the gate closed.
        if data.get("task_step_subtask"):
            return
        try:
            chat_activity_now(self.redis)
            # Any user-facing request preempts a memory extraction: it is the
            # lowest-priority GPU job and a half-generated extraction is worth
            # nothing, so the task is re-queued and runs after the quiet window.
            quiet_s = int(self.app.config.get("MEMORY_EXTRACT_QUIET_S", 45))
            self.redis.set(self.MEMORY_EXTRACT_INTERRUPT_KEY, "1", ex=quiet_s)
            self.redis.set(self.GRAPH_EXTRACT_INTERRUPT_KEY, "1", ex=quiet_s)
            # Mid-step abort (v12.6): every running task step must die when a
            # chat request arrives. The executor publishes one pointer per
            # running task (task:running_step:<task_id> + the
            # task:active_running_steps SET); this hook turns them into
            # step-cancel flags the runner polls between stream chunks.
            self._raise_step_cancel_flags()
        except Exception as e:
            self.logger.warning(f"chat activity signal failed: {e}")

    def background_gate_open(self) -> bool:
        """True when only idle work is waiting and no chat has been seen recently.

        Memory extraction is the lowest-priority GPU job: any queued chat or API
        request goes first, and a request in the last ``MEMORY_EXTRACT_QUIET_S``
        seconds keeps it parked in the queue (the extractor aborts its own
        generation mid-stream and re-queues, so nothing half-written survives).
        """
        try:
            return (
                self._ready_len(self.background_queue_key) > 0
                and self._ready_len(self.queue_key) == 0
                and self._ready_len(self.slow_queue_key) == 0
                and not self.redis.exists(self.MEMORY_EXTRACT_INTERRUPT_KEY)
            )
        except Exception as e:
            self.logger.debug(f"background gate check failed: {e}")
            return False

    def _drop_orphan_subtask(self, task: dict[str, Any]) -> bool:
        """Drop a Tasks-subsystem media sub-task whose step is gone (v12.6).

        Stop/delete cancels the queued request, but a request the worker already
        dequeued would keep running as an orphan — holding the slow worker, the
        GPU lock and (RLM) ``is_gpu_busy()``, which starved the next task's steps
        and left it looking hung after a running task was removed. The step row
        is the source of truth: a tagged sub-task whose step no longer exists, or
        is no longer queued or running, is discarded. Fail-open on any error so a
        transient DB hiccup never drops live work.
        """
        step_id = (task.get("data") or {}).get("task_step_subtask")
        if not step_id:
            return False
        try:
            from app.tasks.store import get_step

            status = str((get_step(str(step_id)) or {}).get("status") or "")
            if status not in ("subtask_queued", "subtask_running"):
                self.logger.info(
                    f"Orphan subtask dropped: step {step_id} status={status or 'missing'} "
                    f"(request {str(task.get('id'))[:12]})"
                )
                return True
            return False
        except Exception as e:
            self.logger.warning(f"Orphan subtask check failed (processing normally): {e}")
            return False

    def _defer_subtask_if_gate_closed(self, task: dict[str, Any]) -> bool:
        """Slow-worker gate guard for Tasks-subsystem media sub-tasks (v12.6).

        Returns True when the dequeued task was deferred to
        ``task:deferred_subtasks`` (the worker must NOT process it) and False
        when it should run normally. Only tagged subtask requests
        (``data.task_step_subtask`` with ``user_class >= 3``) are subject —
        chat NEVER hits this path. Any failure inside the guard is fail-open:
        the task is processed normally.
        """
        try:
            data = task.get("data", {})
            step_id = data.get("task_step_subtask")
            if not step_id or (task.get("user_class") or 0) < 3:
                return False

            from app.resource_manager import get_resource_manager
            from app.tasks.executor import DEFERRED_SUBTASKS_KEY
            from app.tasks.gate import is_gate_open

            quiet_s = int(self.app.config.get("TASK_QUIET_PERIOD_S", 15))
            gate_open = is_gate_open(
                self.redis,
                quiet_s=quiet_s,
                gpu_busy=lambda: get_resource_manager().is_gpu_busy(),
                queues_empty=lambda: all(
                    self._ready_len(key) == 0
                    for key in (
                        self.queue_key,
                        self.slow_queue_key,
                        self.background_queue_key,
                        self.crawl_queue_key,
                    )
                ),
            )
            if gate_open:
                return False

            serialized = self._serialize(task)
            self.redis.rpush(DEFERRED_SUBTASKS_KEY, serialized)
            self.logger.info(
                f"Gate closed: deferred subtask {str(task.get('id'))[:12]} (step {step_id}) for later requeue"
            )
            return True
        except Exception as e:
            self.logger.warning(f"Subtask gate guard failed (processing task normally): {e}")
            return False

    def requeue_deferred_subtasks(self) -> int:
        """Move deferred subtasks back onto the slow queue once the gate opens.

        Called by the TaskExecutor once per cycle (Task 8b). Returns the number
        of requeued tasks; 0 when the gate is closed, the list is empty or the
        operation failed (fail-open).
        """
        try:
            from app.resource_manager import get_resource_manager
            from app.tasks.executor import DEFERRED_SUBTASKS_KEY
            from app.tasks.gate import is_gate_open

            quiet_s = int(self.app.config.get("TASK_QUIET_PERIOD_S", 15))
            gate_open = is_gate_open(
                self.redis,
                quiet_s=quiet_s,
                gpu_busy=lambda: get_resource_manager().is_gpu_busy(),
                queues_empty=lambda: all(
                    self._ready_len(key) == 0
                    for key in (
                        self.queue_key,
                        self.slow_queue_key,
                        self.background_queue_key,
                        self.crawl_queue_key,
                    )
                ),
            )
            if not gate_open:
                return 0

            count = 0
            while True:
                serialized = self.redis.lpop(DEFERRED_SUBTASKS_KEY)
                if not serialized:
                    break
                if not isinstance(serialized, (bytes, bytearray, str)):
                    # A client answering objects is not a queue that emptied:
                    # the executor calls this every cycle, and a truthy
                    # non-payload kept the thread inside this loop forever.
                    self.logger.warning("Deferred subtask requeue: queue answered a non-payload, stopping")
                    break
                self._enqueue_ready(self.slow_queue_key, serialized)
                count += 1
            if count:
                self.logger.info(f"Gate open: requeued {count} deferred subtask(s) onto the slow queue")
            return count
        except Exception as e:
            self.logger.warning(f"Deferred subtask requeue failed: {e}")
            return 0

    def _raise_step_cancel_flags(self) -> None:
        """Raise task:step_cancel:<step_id> for every published running step.

        Best effort only — a Redis failure here must never break chat.
        """
        try:
            from app.tasks.executor import (
                CANCEL_FLAG_TTL_S,
                CANCEL_KEY_PREFIX,
                RUNNING_STEP_KEY_PREFIX,
                RUNNING_STEPS_SET,
            )

            task_ids = self.redis.smembers(RUNNING_STEPS_SET)
            for raw in task_ids or []:
                task_id = raw.decode("utf-8", "ignore") if isinstance(raw, bytes) else raw
                step_id = self.redis.get(f"{RUNNING_STEP_KEY_PREFIX}{task_id}")
                if not step_id:
                    continue
                if isinstance(step_id, bytes):
                    step_id = step_id.decode("utf-8", "ignore")
                self.redis.set(f"{CANCEL_KEY_PREFIX}{step_id}", "1", ex=CANCEL_FLAG_TTL_S)
                self.logger.info(f"chat activity: cancel flag raised for task step {step_id}")
        except Exception as e:
            self.logger.warning(f"step cancel flag raise failed: {e}")

    def add_service_run(self, run_id: str, user_id: str, task_class: int, lang: str = "ru") -> str:
        """Queue one scheduler run; the run id travels with the task."""
        task_id, _task = self.add_request(
            user_id,
            "system",
            {"type": "service_run", "run_id": run_id},
            task_class,
            lang,
            "service_run",
        )
        return task_id

    def _process_service_run(self, task: dict[str, Any]) -> dict[str, Any]:
        """Execute one action: a short tool loop, then a row the tick delivers."""
        from app import scheduler_runs

        run_id = str((task.get("data") or {}).get("run_id") or "")
        if not run_id:
            self.logger.warning("service_run: no run id in the task")
            return {"status": "error"}

        try:
            from app.scheduler_runner import run_service_action
        except Exception:  # noqa: BLE001 - a run without its runner fails in its own row
            self.logger.exception("service_run: the runner is not available")
            scheduler_runs.finish_run(
                run_id, scheduler_runs.STATUS_FAILED, error="the runner is not available"
            )
            return {"status": "error"}

        if scheduler_runs.mark_running(run_id) is None:
            # Cancelled or already claimed while it waited: nothing to do, nothing to say.
            self.logger.info(f"service_run {run_id} is no longer queued, skipping")
            return {"status": "skipped"}
        return run_service_action(self.app, run_id)

    def _classify_task(self, task: dict[str, Any]) -> str:
        """Classify task as 'fast' or 'slow' for queue routing."""
        # Check top-level type first (for reindex_all from add_reindex_all_task)
        task_type = task.get("type", "")
        if task_type == "crawl_task":
            return "crawl"  # Dedicated crawl executor — CPU-only, no GPU lock
        if task_type == "api_image_edit":
            return "slow"
        if task_type in ("video_understand", "video_frames"):
            return "slow"  # a clip: the sidecar, or stills on the resident model
        if task_type in ("index_document", "reindex_all_embeddings"):
            return "slow"  # Indexing can be slow
        if task_type == "service_run":
            return "slow"  # the scheduler's action: a short tool loop on the GPU
        if task_type == "fact_merge_task":
            return "background"  # Background task — runs only in idle, no GPU lock
        if task_type == "memory_extract_task":
            return "background"  # LLM extraction — idle only, takes the GPU lock itself
        if task_type == "graph_extract_task":
            return "background"  # knowledge-graph extraction — idle only, one chunk per task
        if task_type == "session_summary_task":
            return "background"  # rolling summary refresh — idle only, GPU lock
        if task_type == "fact_extraction_task":
            return "slow"  # LLM-based extraction is slow
        # Also check type inside data (for index_document from documents.py)
        request_data = task.get("data", {})
        req_type = request_data.get("type", "text")
        if req_type == "crawl_task":
            return "crawl"  # Dedicated crawl executor — CPU-only, no GPU lock
        if req_type == "voice_isolate":
            return "crawl"  # CPU sidecar, no GPU lock — same lane as the crawler
        if req_type == "stem_separate":
            return "crawl"  # Demucs sidecar on the CPU lane, no GPU lock
        if req_type in ("index_document", "reindex_all_embeddings", "describe_document_image", "describe_document_pdf"):
            return "slow"  # Indexing can be slow
        if req_type == "doc_chat":
            return "slow"  # Index the attached document first, then re-queue the question
        request_data = task.get("data", {})
        req_type = request_data.get("type", "text")
        file_type = request_data.get("file_type", "")
        message_text = request_data.get("text", "")

        # Audio is fast
        if file_type and file_type.startswith("audio/"):
            return "fast"
        # Image with text comment — could be editing (slow) or analysis (fast)
        # We'll classify as slow initially — the multimodal model will decide later
        if req_type == "image" and file_type and file_type.startswith("image/"):
            if message_text and message_text.strip():
                return "slow"
            return "fast"
        # Image generation (re-queued from router) is slow
        if req_type in ("image_gen", "api_image_edit") or task_type == "api_image_edit":
            return "slow"
        if req_type == "rlm_analysis":
            return "slow"
        # Tasks-subsystem vision step: the joint multimodal call holds the GPU —
        # slow queue (gate guard + _gpu_lock, same as the camera sub-task).
        if req_type in ("vision_task", "camera_task"):
            return "slow"
        if req_type == "reasoning_task":
            return "slow"
        # Text tasks are fast
        if req_type in ("text", "voice_dialog"):
            return "fast"
        # Embeddings are short GPU calls — keep them off the slow worker that
        # serves user-facing video/image generation.
        if req_type == "api_embedding":
            return "fast"
        # Video tasks are slow
        if req_type == "video":
            return "slow"
        # A song is one GPU task, like a video clip.
        if req_type == "music_gen":
            return "slow"
        # Muxing an attached audio file is ffmpeg: no GPU, so it must not wait
        # behind a render or evict the chat model.
        if req_type == "media_mux":
            return "fast"
        # Transcription is medium — use fast queue. Match the request type as
        # well: an audio file sent as application/octet-stream has no audio/*
        # file_type, fell through to the slow lane and blocked it for hours
        # (measured 2026-12-07, F31).
        if task_type == "transcribe_audio" or req_type == "transcribe_audio":
            return "fast"
        # The API variant is the same Whisper call without a chat session.
        if req_type == "api_transcribe":
            return "fast"
        # Default to slow for safety
        return "slow"

    def add_request(
        self,
        user_id: str,
        session_id: str,
        request_data: dict[str, Any],
        user_class: int,
        lang: str = "ru",
        task_type: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Add a request to the appropriate queue (fast or slow)."""
        branch = db.current_message_branch_context()
        if branch is not None:
            if request_data.get("answer_parent_id") is None and branch.get("parent_id") is not None:
                request_data["answer_parent_id"] = branch["parent_id"]
            if branch.get("activate"):
                request_data.setdefault("activate_branch", True)
            if branch.get("skip_memory_extract"):
                request_data.setdefault("skip_memory_extract", True)
        task_id = str(uuid.uuid4())
        task = {
            "id": task_id,
            "user_id": user_id,
            "session_id": session_id,
            "data": request_data,
            "user_class": user_class,
            "lang": lang,
            "timestamp": time.time(),
        }
        if task_type:
            task["type"] = task_type

        # Indexing is the lowest-priority slow-queue work: a media render or a
        # chat turn goes first. The class is forced even when a caller passed
        # the account's user class.
        indexing_types = (
            "index_document",
            "reindex_all_embeddings",
            "describe_document_image",
            "describe_document_pdf",
        )
        if (task.get("type") or request_data.get("type")) in indexing_types:
            task["user_class"] = 5
            user_class = 5

        # Classify and route to appropriate queue
        queue_type = self._classify_task(task)
        if queue_type == "background":
            queue_key = self.background_queue_key
        elif queue_type == "slow":
            queue_key = self.slow_queue_key
        elif queue_type == "crawl":
            queue_key = self.crawl_queue_key
        else:
            queue_key = self.queue_key

        serialized = self._serialize(task)

        # Chat activity signal for the Tasks scheduler gate (v12.6): every
        # chat-bearing enqueue refreshes the sliding window. Not counted:
        # stateless API service types (embeddings, transcriptions), background
        # fact tasks, document indexing/description, and Tasks-subsystem media
        # sub-tasks (task_step_subtask tag). Redis failure must never break chat.
        self._mark_chat_activity(task)

        # Atomic: ZADD + HINCRBY in the same pipeline so get_user_queue_counts()
        # never sees a task in the queue before the hash counter is updated. The
        # class is resolved into the score here, once, so a worker never has to
        # read a payload to rank a task (app/priority.py).
        from app.priority import score_for

        user_count_key = f"{self.queue_key}:user_counts"
        score = score_for(user_class, self._next_seq())
        pipe = self.redis.pipeline()
        pipe.zadd(self._ready_key(queue_key), {serialized: score})
        pipe.hincrby(user_count_key, user_id, 1)
        pipe.hincrby(user_count_key, "__total__", 1)
        pipe.execute()

        # Tasks that sort no later than this one include this one.
        position = self._ready_position(queue_key, score)

        return task_id, {
            "position": position,
            "estimated_seconds": self._estimate_wait(queue_type, position),
            "queue_type": queue_type,
        }

    def add_api_image_edit(
        self,
        user_id: str,
        session_id: str,
        request_data: dict[str, Any],
        user_class: int,
        lang: str = "ru",
    ) -> tuple[str, dict[str, Any]]:
        """Queue an explicit API image edit as a slow worker task."""
        return self.add_request(
            user_id,
            session_id,
            request_data,
            user_class,
            lang=lang,
            task_type="api_image_edit",
        )

    def add_reindex_all_task(self, lang: str = "ru") -> str:
        """Add a reindex-all task to the slow queue."""
        task_id = str(uuid.uuid4())
        task = {
            "id": task_id,
            "user_id": "system",
            "session_id": "system",
            "type": "reindex_all_embeddings",
            "data": {},
            "user_class": 5,  # Lowest priority: a reindex must not block chat or media
            "lang": lang,
            "timestamp": time.time(),
        }
        serialized = self._serialize(task)
        self._enqueue_ready(self.slow_queue_key, serialized, user_class=5)
        self.app.logger.info(f"Reindex task added: {task_id}")
        return task_id

    def _estimate_wait(self, queue_type: str, position: int) -> int:
        """Estimate wait time in seconds based on queue type and position."""
        if queue_type == "slow":
            return position * 300
        if queue_type == "crawl":
            return position * 60  # a site crawl takes minutes
        return position * 3

    def get_user_queue_counts(self, user_id: str) -> tuple[int, int]:
        """Get user's queue count and total queue+processing length."""
        fast_total = self._ready_len(self.queue_key)
        slow_total = self._ready_len(self.slow_queue_key)
        crawl_total = self._ready_len(self.crawl_queue_key)
        fast_proc = self.redis.hlen(self.processing_key)
        slow_proc = self.redis.hlen(self.slow_processing_key)
        crawl_proc = self.redis.hlen(self.crawl_processing_key)
        total = fast_total + slow_total + crawl_total + fast_proc + slow_proc + crawl_proc
        if total == 0:
            # Reset user counter to prevent stale "1/1" display after all
            # tasks finish (race between blpop and hset to processing creates
            # a window where total=0 but user_count>0 in the hash).
            user_count_key = f"{self.queue_key}:user_counts"
            self.redis.hset(user_count_key, user_id, 0)
            return 0, 0

        user_count_key = f"{self.queue_key}:user_counts"
        raw_count = self.redis.hget(user_count_key, user_id)
        user_count = int(raw_count) if raw_count else 0

        # Cap user_count to total — prevents impossible displays like "2/1"
        # and negative values from background task counter drift.
        return max(0, min(user_count, total)), total

    def _decrement_user_queue_count(self, user_id: str):
        """Decrement user's queue count (O(1))."""
        user_count_key = f"{self.queue_key}:user_counts"
        pipe = self.redis.pipeline()
        pipe.hincrby(user_count_key, user_id, -1)
        pipe.hincrby(user_count_key, "__total__", -1)
        pipe.execute()

    def _get_model_for_task(self, task: dict[str, Any]) -> str:
        """Determine which llama.cpp model a task will need."""
        task_type = task.get("type", "")
        data = task.get("data", {})
        req_type = data.get("type", "")
        file_type = data.get("file_type", "")
        action_type = data.get("action_type", "")

        if task_type in ("index_document", "reindex_all_embeddings"):
            # Embedding runs on the GPU. Without the lock a concurrent chat task
            # unloaded the embedding model between chunks (measured 2026-12-06:
            # "group: model unloaded", index_document failed after three retries).
            return "embedding"
        if task_type == "video_understand":
            # The sidecar needs the card on a CUDA host and nothing on a CPU one.
            return "wemm_video" if self._wemm_needs_gpu() else "none"
        if task_type == "video_frames":
            # The resident multimodal model reads the stills; on a CPU host there
            # is no card to lock.
            return "multimodal" if self._wemm_needs_gpu() else "none"
        if task_type == "crawl_task" or req_type == "crawl_task":
            return "none"  # Crawler is CPU-only; the reasoning answer is re-queued separately
        if task_type in ("memory_extract_task", "session_summary_task", "graph_extract_task"):
            return "multimodal"  # all three run on the resident model
        if task_type == "service_run":
            return "multimodal"  # the run's tools are the chat catalogue
        if task_type == "camera_task":
            return "multimodal"  # snapshot analysis via the resident multimodal model
        if task_type == "vision_task":
            return "multimodal"  # attached-image analysis via the resident multimodal model
        if task_type == "api_image_edit":
            return "multimodal"
        if req_type in ("describe_document_image", "describe_document_pdf"):
            return "multimodal"
        if req_type == "api_image_edit" or task_type == "api_image_edit":
            return "multimodal"
        if task_type == "media_mux" or req_type == "media_mux":
            return "none"
        # Transcription is Whisper, never the chat model: the audio `file_type`
        # rule below must not claim it (that sent the task under the GPU lock).
        if task_type == "transcribe_audio" or req_type == "transcribe_audio":
            return "whisper" if getattr(self.app, "config", {}).get("WHISPER_GPU") else "none"
        if req_type == "api_transcribe":
            return "whisper" if getattr(self.app, "config", {}).get("WHISPER_GPU") else "none"

        if action_type == "rag":
            return "reasoning"

        if action_type == "search":
            return "none"

        # reasoning_web starts with a CPU-only web search, then re-queues a
        # reasoning task on the slow worker.
        if action_type == "reasoning_web":
            return "none"

        if file_type and file_type.startswith("audio/"):
            return "multimodal"

        if req_type == "image" and file_type and file_type.startswith("image/"):
            return "multimodal"
        if req_type == "image_gen":
            return "multimodal"
        if req_type == "rlm_analysis" or task_type == "rlm_analysis":
            return "reasoning"
        if req_type == "reasoning_task":
            return "reasoning"
        if req_type == "doc_chat":
            return "none"  # indexing phase takes no llama.cpp model

        if req_type in ("text", "voice_dialog"):
            return "multimodal"

        if req_type == "api_embedding":
            return "embedding"

        return "multimodal"

    def _wemm_needs_gpu(self) -> bool:
        """True when the WeMM sidecar can use the card on this host."""
        try:
            from app.resource_manager import get_resource_manager

            return bool(getattr(get_resource_manager().hardware, "cuda_detected", False))
        except Exception:  # noqa: BLE001 - a doubtful host is treated as CPU-only
            return False

    def _cleanup_vram_after_task(self, task: dict[str, Any]) -> None:
        """Free VRAM after a GPU-using task completes.

        Only unloads LTX-Video pipeline and restarts its container for video tasks.
        llama.cpp models (reasoning, embedding) are NOT unloaded here — llama-swap
        unloads them after their TTL. The multimodal model (router + chat + vision)
        is reloaded in the background so the next router call is instant.
        """
        try:
            from app.resource_manager import get_resource_manager

            rm = get_resource_manager()
            req_type = task.get("data", {}).get("type", "")
            if req_type == "video":
                # The video handler releases the wrapper's worker before it
                # preloads the chat model and restarts the container itself when
                # that release failed, so this path stays a plain unload: an
                # unconditional restart here ran after every video and cost 11 s
                # of a held GPU lock.
                rm.unload_video_pipeline()
            # Invalidate active model tracking in ALL llamacpp instances
            for module_name in ("base", "multimodal", "rag"):
                module = self.app.modules.get(module_name)
                if module and hasattr(module, "llamacpp"):
                    module.llamacpp.reset_active_model()
            # Preload multimodal model in background so the next router call is instant
            self._preload_chat_model_background()
        except Exception as e:
            self.logger.debug(f"VRAM cleanup after task: {e}")

    def _preload_chat_model_background(self) -> None:
        """Bring the chat model back after a task, in a daemon thread.

        Called after every task by ``_cleanup_vram_after_task()``. The load goes
        through ``warm_up_chat_model()`` like the startup warm-up: this path used
        to post a completion request straight to llama-swap, so when it ran ~5 s
        after a reasoning answer the chat model started next to the reasoning
        model that still held 12.9 GB, llama.cpp kept the weights in RAM, and the
        next answer ran at 6.7 tok/s (measured 2026-11-05 02:03).
        """

        def _run() -> None:
            from app.warmup import warm_up_chat_model

            # Hold the lock for the whole warm-up, without waiting: a task that
            # starts in this window would otherwise be evicted mid-run — measured
            # 2026-12-03, the preload released the music sidecar while a song was
            # generating and the answer was "Music generation failed". A busy card
            # means "skip"; the next request loads through the gate anyway.
            if not self._gpu_lock.acquire(blocking=False):
                self.logger.debug("Skipping background preload: a GPU task holds the lock")
                return
            try:
                with self.app.app_context():
                    # The model has ttl 0 and is usually still resident: an
                    # unconditional warm-up would send a completion request after
                    # EVERY task, and llama-swap answers 429 while a model loads —
                    # measured 2026-11-05, that is how a real request ended with
                    # "Model crashed during startup" (llama-swap: starting
                    # reasoning failed: upstream command exited prematurely).
                    if self._chat_model_is_resident():
                        self.logger.debug("Skipping background preload: the chat model is resident")
                        return
                    if warm_up_chat_model(self.app, timeout=120):
                        self.logger.info("Multimodal model preloaded in background after non-multimodal task")
                    else:
                        self.logger.debug("Background multimodal preload did not reach the running state")
            except Exception as e:
                self.logger.debug(f"Background multimodal preload failed: {e}")
            finally:
                self._gpu_lock.release()

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()

    def _chat_model_is_resident(self) -> bool:
        """True when the multimodal model is already in llama-swap's ``/running``."""
        try:
            import requests as req

            from app.config import setting
            from app.model_config import get_model_config

            url = str(setting("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")).rstrip("/")
            response = req.get(f"{url}/running", timeout=3)
            if response.status_code != 200:
                return False
            config = get_model_config("multimodal")
            model_name = config.get("model_name", "") if config else ""
            return bool(model_name) and any(model_name in entry.get("cmd", "") for entry in response.json().get("running", []))
        except Exception:
            return False

    def _reasoning_model_is_resident(self) -> bool:
        """True when the model that answers reasoning is loaded and ready."""
        from app.model_status import model_is_ready

        return model_is_ready("reasoning")

    def _model_load_stage(self) -> str:
        """Stage name for a model that is actually being loaded.

        Single-model mode loads the same weights for every role, so "loading the
        reasoning model" would name a role that does not exist separately there.
        """
        from app.model_status import universal_mode_active

        return "loading_model" if universal_mode_active() else "loading_reasoning_model"

    def _preload_multimodal_sync(self, timeout: int = 60) -> None:
        """Synchronously ensure the multimodal model is resident in VRAM.

        Used at the end of a reasoning task — the user requires that after the
        reasoning answer the multimodal (router + chat + vision) model is loaded
        back immediately, so the next router call is instant. The load itself
        lives in ``app.warmup`` so the startup warm-up and this path share one
        implementation — and, like the warm-up, it goes through
        ``ensure_vram_for()`` first: llama-swap would otherwise start the model
        next to the reasoning model that still holds the card, and llama.cpp
        keeps whatever does not fit in RAM (measured: 2 587 MB of a 5 700 MB
        model on the card, 7 tok/s for hours, nothing logged).
        """
        from app.warmup import warm_up_chat_model

        if not warm_up_chat_model(self.app, timeout=timeout):
            self.logger.debug("Multimodal sync preload did not reach the running state")

    def _finalize_dropped_service_run(self, task: dict[str, Any], reason: str) -> bool:
        """Close the run a task carried when the queue drops that task unexecuted.

        The queue can drop a task before it starts — it waited too long, or the person
        cancelled the chat. A run left `queued` would hold the item's overlap rule until
        the lateness sweep, silencing every firing in between, so the row is closed here
        with the reason it never ran.
        """
        if task.get("type") != "service_run" and task.get("data", {}).get("type") != "service_run":
            return False
        run_id = str((task.get("data") or {}).get("run_id") or "")
        if not run_id:
            return False
        from app import scheduler_runs

        moved = scheduler_runs.finish_run(
            run_id,
            scheduler_runs.STATUS_CANCELLED,
            error=reason,
            from_statuses=(scheduler_runs.STATUS_QUEUED,),
        )
        if moved:
            self.app.logger.info(f"service run {run_id} closed before it started ({reason})")
        return moved

    def _record_queue_stats(self, task: dict[str, Any], started_at: float, finished_at: float) -> None:
        """Running wait and run counters per task type, for the Monitoring tab.

        Wait is measured from enqueue to the moment processing starts, so it
        includes the GPU lock; run is the task itself. Both are sums, turned into
        averages by the reader. A stats failure is never a task failure.
        """
        task_type = str((task.get("data") or {}).get("type") or task.get("type") or "unknown")
        queued_at = float(task.get("timestamp") or started_at)
        wait_ms = max(0, int((started_at - queued_at) * 1000))
        run_ms = max(0, int((finished_at - started_at) * 1000))
        key = f"queue:stats:{task_type}"
        try:
            pipe = self.redis.pipeline()
            pipe.hincrby(key, "count", 1)
            pipe.hincrby(key, "wait_ms", wait_ms)
            pipe.hincrby(key, "run_ms", run_ms)
            pipe.hset(key, mapping={"last_wait_ms": wait_ms, "last_ms": run_ms})
            pipe.expire(key, 24 * 3600)
            pipe.execute()
        except Exception as exc:  # noqa: BLE001 - statistics must not fail a task
            self.logger.debug(f"queue stats unavailable: {exc}")

    def _process_single_task(self, task: dict[str, Any], processing_key: str) -> None:
        """Process a single task: move to processing, execute, store result, cleanup."""
        task_id = task.get("id")
        if not task_id:
            return
        is_background = self._is_background_task(task)
        if self._drop_cancelled_task(task):
            metrics_store.stage_done(str(task_id))
            return
        publish_result = not is_background and task.get("data", {}).get("type") not in (
            "api_embedding",
            "api_transcribe",
        )

        processing_ttl = max(
            self.app.config.get("QUEUE_MAX_WAIT_TIME", 300) + 60,
            max(
                self.app.config.get("SD_CLI_TIMEOUT", 900),
                self.app.config.get("LLM_TIMEOUT", 600),
                self.app.config.get("LTX_VIDEO_TIMEOUT", 600),
                self.app.config.get("SD_CPP_TIMEOUT", 900),
            )
            + 120,
        )
        self.redis.hset(processing_key, task_id, self._serialize({**task, "moved_at": time.time()}))
        self.redis.expire(processing_key, processing_ttl)

        queue_time = time.time() - task.get("timestamp", time.time())
        max_wait_time = self.app.config.get("QUEUE_MAX_WAIT_TIME", 300)
        if queue_time > max_wait_time and not is_background:
            self.app.logger.warning(f"Task {task_id} waited too long in queue ({queue_time:.1f}s). Cancelling.")
            with self.app.app_context():
                template = self.app.modules["base"]._(
                    "Request cancelled - too long in queue ({queue_time:.1f}s)", lang=task.get("lang", "ru")
                )
            error_text = template.format(queue_time=queue_time)
            result_ttl = self.app.config.get("REDIS_RESULT_TTL", 3600)
            self.redis.hset(
                self.results_key,
                task_id,
                self._serialize(
                    {
                        "status": "error",
                        "error": error_text,
                        "result": {"session_id": task.get("session_id")},
                        "timestamp": time.time(),
                    }
                ),
            )
            self.redis.expire(self.results_key, result_ttl)
            pipe = self.redis.pipeline()
            pipe.hdel(processing_key, task_id)
            user_id = task.get("user_id")
            if user_id:
                pipe.srem(f"{self.user_requests_key}:{user_id}", task_id)
                pipe.hincrby(f"{self.queue_key}:user_counts", user_id, -1)
                pipe.hincrby(f"{self.queue_key}:user_counts", "__total__", -1)
            pipe.execute()
            self._finalize_dropped_service_run(task, "queue_timeout")
            if publish_result:
                self._publish_result_event(task, "error", {"error": error_text, "session_id": task.get("session_id")})
            metrics_store.stage_done(str(task_id))
            return

        final_result = None
        started_at: float | None = None
        branch_data = task.get("data") or {}
        branch_parent = branch_data.get("answer_parent_id", branch_data.get("current_message_id"))
        try:
            branch_parent_id = int(branch_parent) if branch_parent is not None else None
        except (TypeError, ValueError):
            branch_parent_id = None
        branch_token = db.set_message_branch_context(
            branch_parent_id,
            activate=bool(branch_data.get("activate_branch")),
            session_id=task.get("session_id"),
            skip_memory_extract=bool(branch_data.get("skip_memory_extract")),
        )
        try:
            with self.app.app_context():
                started_at = time.time()
                result_data = self._process_request(task)
                final_result = result_data
                if "session_id" not in result_data and task.get("session_id"):
                    result_data["session_id"] = task.get("session_id")
                self.redis.hset(
                    self.results_key,
                    task_id,
                    self._serialize({"status": "completed", "result": result_data, "timestamp": time.time()}),
                )
                self.redis.expire(self.results_key, self.app.config.get("REDIS_RESULT_TTL", 3600))
                self.app.logger.info(f"Task {task_id} completed successfully for session {task.get('session_id')}")
                if publish_result:
                    self._publish_result_event(task, "completed", result_data)
        except Exception as e:
            self.app.logger.error(f"Error processing task {task_id}: {e}", exc_info=True)
            is_api_transcribe = (task.get("data") or {}).get("type") == "api_transcribe"
            error_text = self._failure_text_for_task(task)
            self.redis.hset(
                self.results_key,
                task_id,
                self._serialize(
                    {
                        "status": "error",
                        "error": error_text,
                        "result": {"error": error_text, "session_id": task.get("session_id")},
                        "timestamp": time.time(),
                    }
                ),
            )
            self.redis.expire(self.results_key, self.app.config.get("REDIS_RESULT_TTL", 3600))
            if publish_result and not is_api_transcribe:
                self._publish_result_event(task, "error", {"error": error_text, "session_id": task.get("session_id")})
        finally:
            # Drop any leftover usage account (early error return, requeue that
            # did not consume it). The thread-local must not leak into the next
            # task processed by this worker thread.
            db.reset_message_branch_context(branch_token)
            metrics_store.stage_done(str(task_id))
            finish_usage_account()
            pipe = self.redis.pipeline()
            pipe.hdel(processing_key, task_id)
            user_id = task.get("user_id")
            if user_id:
                pipe.srem(f"{self.user_requests_key}:{user_id}", task_id)
                if not is_background:
                    pipe.hincrby(f"{self.queue_key}:user_counts", user_id, -1)
                    pipe.hincrby(f"{self.queue_key}:user_counts", "__total__", -1)
            pipe.execute()
            if started_at is not None:
                finished_at = time.time()
                self._charge_gpu_budget(task, finished_at - started_at)
                self._record_queue_stats(task, started_at, finished_at)

        # Skip VRAM cleanup if task was requeued — next worker needs current GPU state.
        # E.g.: image_chat → [-VIDEO-] → requeue → slow worker uses same multimodal model.
        if final_result is not None and final_result.get("status") == "queued":
            self.logger.debug(f"Skipping VRAM cleanup: task {task_id} requeued (status=queued)")
        else:
            current_model = self._get_model_for_task(task)
            # Chat model stays hot in VRAM (TTL=1 year) — only cleanup non-chat models.
            req_type = task.get("data", {}).get("type", "")
            if current_model in ("reasoning", "multimodal", "embedding") or req_type in ("video", "video_understand"):
                self._cleanup_vram_after_task(task)

    def _worker_loop_fast(self):
        """Worker for fast queue (text, audio, RAG, camera, image chat)."""
        self.app.logger.info("Fast worker started")
        while not self._shutdown_event.is_set():
            try:
                task_data = self._pop_ready(self.queue_key, timeout=5)
                if not task_data:
                    continue
                task = self._deserialize(task_data)
                if task is None:
                    self.logger.error("Fast worker: failed to deserialize task")
                    continue
                self.app.logger.info(
                    f"Fast worker: dequeued task {str(task.get('id'))[:12]} "
                    f"(type={task.get('data', {}).get('type') or task.get('type', '')})"
                )

                # GPU tasks must serialize with slow worker
                model = self._get_model_for_task(task)
                if model in _GPU_LOCK_MODELS:
                    # Announce the wait before taking the lock: the lock can be
                    # held for minutes by a video or image task, and without this
                    # event the chat shows nothing until the work actually starts
                    # (measured 2026-11-29: 68 s of silence).
                    self._publish_stream_event(task, "task_progress", {"stage": "waiting_for_gpu"})
                    wait_started = time.monotonic()
                    with self.gpu_lock_guard():
                        metrics_store.observe_gpu_lock_wait("fast", time.monotonic() - wait_started)
                        self._process_single_task(task, self.processing_key)
                else:
                    self._process_single_task(task, self.processing_key)
            except Exception as e:
                self.logger.error(f"Fast worker error: {e}")
                time.sleep(1)
        self.app.logger.info("Fast worker stopped gracefully")

    def _worker_loop_slow(self):
        """Worker for slow queue (image/video generation, editing)."""
        self.app.logger.info("Slow worker started")
        while not self._shutdown_event.is_set():
            try:
                # Priority 1: slow queue (user-facing GPU tasks)
                task_data = self._pop_ready(self.slow_queue_key, timeout=1)
                if task_data:
                    task = self._deserialize(task_data)
                    if task is None:
                        self.logger.error("Slow worker: failed to deserialize task")
                        continue
                    self.app.logger.info(
                        f"Slow worker: dequeued task {str(task.get('id'))[:12]} "
                        f"(type={task.get('data', {}).get('type') or task.get('type', '')})"
                    )
                    # Tasks-subsystem sub-tasks wait while the scheduler gate
                    # is closed (chat activity / busy GPU / occupied queues).
                    # A sub-task whose step was removed or is no longer queued
                    # (the task was stopped/deleted meanwhile) is dropped
                    # outright — it would otherwise run as an orphan and starve
                    # the next task.
                    if self._drop_orphan_subtask(task):
                        continue
                    if self._defer_subtask_if_gate_closed(task):
                        continue
                    # The user-facing slow queue waits on the same lock a chat
                    # turn holds; announce it before the wait, not after.
                    self._publish_stream_event(task, "task_progress", {"stage": "waiting_for_gpu"})
                    wait_started = time.monotonic()
                    with self.gpu_lock_guard():
                        metrics_store.observe_gpu_lock_wait("slow", time.monotonic() - wait_started)
                        self._process_single_task(task, self.slow_processing_key)
                    continue

                # Priority 2: background queue (idle only — any chat or API
                # request in the quiet window keeps it parked)
                if self.background_gate_open():
                    task_data = self._pop_ready(self.background_queue_key, timeout=5)
                    if task_data:
                        task = self._deserialize(task_data)
                        if task is None:
                            self.logger.error("Slow worker: failed to deserialize background task")
                            continue
                        # Every other branch logs what it took: without this line a
                        # background job ran with no trace of having been dequeued,
                        # which is exactly what made a failed search unexplainable.
                        self.logger.info(
                            f"Slow worker: dequeued background task {str(task.get('id'))[:12]} "
                            f"(type={task.get('type') or task.get('data', {}).get('type', '')})"
                        )
                        # Background tasks are CPU-only except the LLM fact
                        # extraction, which needs the resident model and must
                        # therefore wait for the GPU like any other call.
                        if task.get("type") in ("memory_extract_task", "session_summary_task", "graph_extract_task"):
                            wait_started = time.monotonic()
                            with self.gpu_lock_guard():
                                metrics_store.observe_gpu_lock_wait("background", time.monotonic() - wait_started)
                                self._process_single_task(task, self.background_processing_key)
                        else:
                            self._process_single_task(task, self.background_processing_key)
                        continue

            except Exception as e:
                self.logger.error(f"Slow worker error: {e}")
                time.sleep(1)
        self.app.logger.info("Slow worker stopped gracefully")

    def _worker_loop_crawl(self):
        """Worker for the CPU-only lane: site study and voice isolation.

        Neither takes ``_gpu_lock`` — they must not block or wait for models; only
        the indexing phase inside _process_crawl_task does. The lane is shared
        instead of adding a fourth thread for one short sidecar call.
        """
        self.app.logger.info("Crawl worker started")
        while not self._shutdown_event.is_set():
            try:
                task_data = self._pop_ready(self.crawl_queue_key, timeout=5)
                if not task_data:
                    continue
                task = self._deserialize(task_data)
                if task is None:
                    self.logger.error("Crawl worker: failed to deserialize task")
                    continue
                self.app.logger.info(
                    f"Crawl worker: dequeued task {str(task.get('id'))[:12]} "
                    f"(type={task.get('data', {}).get('type') or task.get('type', '')})"
                )
                # A crawl step of a stopped/deleted task must not run (it would
                # replace the user's document as an orphan).
                if self._drop_orphan_subtask(task):
                    continue
                # The HTTP crawl must not hold the GPU lock; the task takes it
                # itself for the embedding phase of indexing.
                self._process_single_task(task, self.crawl_processing_key)
            except Exception as e:
                self.logger.error(f"Crawl worker error: {e}")
                time.sleep(1)
        self.app.logger.info("Crawl worker stopped gracefully")

    def _get_model_name(self, module_type: str) -> str | None:
        config = get_model_config(module_type)
        return config.get("model_name") if config else None

    def _try_rag_answer(
        self,
        query: str,
        session_id: str,
        user_id: str,
        lang: str,
        strict: bool = False,
        response_style: str = "neutral",
        token_callback: Callable[[str], None] | None = None,
    ) -> tuple[str | None, str | None]:
        """Attempt to answer using RAG."""
        rag = self.app.modules.get("rag")
        if rag and rag.available:
            if strict:
                threshold = self.app.config.get("RAG_RELEVANCE_THRESHOLD_REASONING", 0.5)
            else:
                threshold = self.app.config.get("RAG_RELEVANCE_THRESHOLD_DEFAULT", 0.3)
            answer, error, model_name = rag.generate_answer(
                user_id,
                query,
                session_id,
                lang=lang,
                threshold=threshold,
                response_style=response_style,
                token_callback=token_callback,
            )
            if answer is not None and error is None:
                return answer, model_name
            if error:
                self.logger.warning(
                    f"RAG generate_answer returned error: {error} for query: {query[:80]}... user_id={user_id}"
                )
        return None, None

    def _request_error_status(self, error: str, lang: str) -> int | None:
        """The HTTP status for a request-validation error, or None.

        The prompt-size guard returns one of two localized sentences — the
        session-history one when history is the bulk of the prompt, a generic
        request one otherwise; both are matched by their msgid (not a
        hardcoded phrase list) so this stays correct in both languages.
        Measured 2026-11-29 (E14): an over-long request answered 500 although
        nothing on the server had failed.
        """
        base = self.app.modules.get("base")
        if base is None:
            return None
        too_long_messages = (
            str(base._("Request too long, please shorten the request", lang)),
            str(base._("Session history is too long — start a new chat", lang)),
        )
        error_text = str(error or "")
        return 400 if any(message and message in error_text for message in too_long_messages) else None

    def _charge_gpu_budget(self, task: dict[str, Any], seconds: float) -> None:
        """Add the time a task really held the card to the account's daily total."""
        from app.config import setting
        from app.gpu_budget import BUDGETED_TYPES, budget_type, charge

        task_type = budget_type(task)
        if task_type not in BUDGETED_TYPES:
            return
        if int(setting("GPU_BUDGET_MINUTES_PER_DAY", 0) or 0) <= 0:
            return
        day = str(get_current_time_in_timezone_for_db(self.app) or "")[:10]
        charge(self.redis, str(task.get("user_id") or ""), task_type, seconds, day)

    def _gpu_budget_refusal(self, task: dict[str, Any], task_type: str) -> dict[str, Any] | None:
        """Refuse a media task when the account's daily GPU allowance cannot pay for it.

        The check runs before any work: a task that would only be billed after it
        finished is not a budget, it is a report. ``0`` minutes disables it.
        """
        from app.config import setting
        from app.gpu_budget import check

        limit = int(setting("GPU_BUDGET_MINUTES_PER_DAY", 0) or 0)
        if limit <= 0:
            return None
        login = str(task.get("user_id") or "")
        day = str(get_current_time_in_timezone_for_db(self.app) or "")[:10]
        allowed, used = check(self.redis, login, task_type, limit, day)
        if allowed:
            return None
        lang = str(task.get("lang") or "ru")
        template = self.app.modules["base"]._(
            "Daily GPU budget is used up: {used} of {limit} minutes today. It resets tomorrow.", lang=lang
        )
        text = template.format(used=used // 60, limit=limit)
        self.app.logger.info(f"GPU budget refused task {task.get('id')} ({task_type}) for {login}: {used}s of {limit}m")
        return self._build_error_response(str(task.get("session_id") or ""), text, 0, lang)

    @staticmethod
    def _is_cancelled_error(error: str, lang: str, app: Any = None) -> bool:
        """Whether the error is a user cancellation, which gets no diagnosis."""
        text = str(error or "").strip()
        if text.startswith("⚠️"):
            text = text[len("⚠️") :].strip()
        msgids = (
            "Task cancelled",
            "Task cancelled.",
            "Request cancelled - too long in queue ({queue_time:.1f}s)",
            "The action was cancelled",
        )
        prefixes = [msgid.split("{", 1)[0].strip() for msgid in msgids]
        modules = getattr(app, "modules", None) if app is not None else None
        base = modules.get("base") if isinstance(modules, dict) else None
        if base is not None:
            for msgid in msgids:
                try:
                    localized = str(base._(msgid, lang=lang) or "")
                except Exception:
                    continue
                token = localized.split("{", 1)[0].strip()
                if token:
                    prefixes.append(token)
        return any(prefix and text.startswith(prefix) for prefix in prefixes)

    def _append_failure_diagnosis(
        self,
        error: str,
        lang: str,
        diagnostic_topic: str | None,
        task: dict[str, Any] | None,
        user_id: str | None,
        *,
        is_task_session: bool = False,
    ) -> str:
        """Append the localized failure diagnosis block when the topic applies.

        A missing topic, an API request, a background-task session, a cancellation
        or any exception from diagnostics leaves the original error untouched.
        """
        if not diagnostic_topic or is_task_session:
            return error
        is_api = bool(((task or {}).get("data") or {}).get("api_request"))
        if is_api or self._is_cancelled_error(error, lang, self.app):
            return error
        login = user_id or (task or {}).get("user_id")
        try:
            from app import help_checks

            diagnosed = help_checks.append_diagnosis(
                error, diagnostic_topic, login=login, lang=lang, app=self.app
            )
        except Exception:
            return error
        return str(diagnosed) if diagnosed else error

    def _diagnosed_error_text(
        self,
        session_id: str,
        error: str,
        lang: str,
        diagnostic_topic: str,
        task: dict[str, Any] | None,
        user_id: str | None,
    ) -> str:
        """Append failure diagnosis for error paths that save their own message."""
        try:
            from .tasks.store import get_task

            is_task_session = bool(session_id) and get_task(str(session_id)) is not None
        except Exception:
            is_task_session = False
        return self._append_failure_diagnosis(
            error, lang, diagnostic_topic, task, user_id, is_task_session=is_task_session
        )

    def _failure_text_for_task(self, task: dict[str, Any]) -> str:
        """Unexpected-failure text for a task, with its mapped diagnosis when one applies."""
        error_text = self._task_failure_text(task)
        task_type = task.get("type") or (task.get("data") or {}).get("type")
        if not task_type:
            return error_text
        try:
            from app.help_topics import topic_for_task_type

            topic = topic_for_task_type(str(task_type))
        except Exception:
            topic = None
        if not topic:
            return error_text
        try:
            context = (
                self.app.app_context()
                if callable(getattr(self.app, "app_context", None))
                else contextlib.nullcontext()
            )
            with context:
                return self._diagnosed_error_text(
                    str(task.get("session_id") or ""),
                    error_text,
                    str(task.get("lang") or "ru"),
                    topic,
                    task,
                    task.get("user_id"),
                )
        except Exception:
            return error_text

    def _build_error_response(
        self,
        session_id: str,
        error: str,
        process_time: float,
        lang: str,
        http_status: int | None = None,
        diagnostic_topic: str | None = None,
        task: dict[str, Any] | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        """Build a standardized error response dict and save to DB.

        response_time is stored in DB (for analytics) but intentionally omitted
        from the returned dict so the client does not render ⏱️/🚀/🤖 in the
        error message header.

        A sub-task of a FLAI Task runs with the task id as its session, and nothing
        ever reads a chat message written there — the task view renders steps.
        Persisting one leaks an orphan ``messages`` row per failed step (15 found
        live), so it is skipped for a task session.

        ``diagnostic_topic`` adds the read-only failure diagnosis block below the
        original error for ordinary web-chat requests only.
        """
        from .db import save_message
        from .tasks.store import get_task

        completion_time = get_current_time_in_timezone_for_db(self.app)
        msg_id = None
        try:
            is_task_session = bool(session_id) and get_task(str(session_id)) is not None
        except Exception as e:  # noqa: BLE001 — persistence must not mask the error
            self.app.logger.warning(f"task session lookup failed ({session_id}): {e}")
            is_task_session = False
        error = self._append_failure_diagnosis(
            error,
            lang,
            diagnostic_topic,
            task,
            user_id,
            is_task_session=is_task_session,
        )
        prefix = "" if error.startswith("⚠️") else "⚠️ "
        if not is_task_session:
            msg_id = save_message(
                session_id,
                "assistant",
                prefix + error,
                model_name="system",
                response_time=str(process_time),
                model_type="system",
            )
        return {
            "error": prefix + error,
            # The same text as an answer: the API layer treats a persisted chat
            # error as an answer (200 with the localized warning), and a result
            # without this key was answered with HTTP 500 (measured 2026-12-06,
            # a model that could not form a tool call after two retries).
            "response": prefix + error,
            # A subsystem that already knows the right status (camera: 404 for an
            # unknown room, 403 for a denied one, 503 when the service is down)
            # passes it on, so the OpenAI-compatible API can answer 4xx instead of
            # a blanket 500 (measured 2026-11-28: an unknown room returned 500).
            **({"http_status": int(http_status)} if http_status else {}),
            "session_id": session_id,
            "assistant_timestamp": completion_time,
            "is_error": True,
            "message_id": msg_id,
            "model_used": "system",
            "model_type": "system",
        }

    @staticmethod
    def _rag_scope(data: dict) -> list[str] | None:
        """Documents retrieval may look at: the user's filter plus attachments.

        ``None`` means "no filter"; an empty list means the filter matched
        nothing and the search must return nothing. A document attached to the
        message is always visible, even when the filter points elsewhere.
        """
        scope = data.get("scope_docs")
        attached = [str(value) for value in (data.get("doc_ids") or []) if value]
        if scope is None:
            return attached or None
        return sorted(set(str(value) for value in scope) | set(attached))

    @staticmethod
    def _is_llm_error_string(text: str) -> bool:
        """Check if a string from call_llamacpp/chat_stream is an error message.

        Uses prefix matching (not substring) to avoid false positives when the
        LLM generates code containing words like "Error:", "Timeout", "GPU memory".
        Backend errors always START with these phrases — never appear at position 0
        in LLM-generated code or explanations.

        Also handles streaming: if the accumulated text contains "⚠️ " followed
        by an error indicator, it's an error even if it doesn't start the string.
        The "⚠️ " marker is only added by _format_user_error(), never by the LLM.
        """
        if not isinstance(text, str):
            return False
        # Level 1: "⚠️ " prefix catches most errors from _format_user_error()
        if text.startswith("⚠️"):
            return True
        # Level 2: Specific prefix patterns for errors returned as plain strings
        # from call_llamacpp(), chat_stream(), process_reasoning(), and queue.py _().
        # Both English and Russian variants are listed.
        error_prefixes = (
            # GPU memory errors (en + ru)
            "GPU memory ",  # "GPU memory unavailable..."
            "Память GPU ",  # RU error: "GPU memory unavailable..."
            "Проверка памяти GPU",  # RU error: "GPU memory check failed"
            # Timeout (en + ru)
            "Timeout (",  # "Timeout (300s) when calling..."
            "Таймаут (",  # RU error: "Timeout (300 s) during a call..."
            # Connection errors (en + ru)
            "Could not connect",  # "Could not connect to llama-server/swap"
            "Не удалось подключиться",  # RU error
            # Service availability (en + ru)
            "Service temporarily unavailable",  # circuit breaker
            "Сервис временно недоступен",  # RU error
            # Model configuration (en + ru)
            "Model configuration missing",
            "Model for ",  # "Model for chat not configured"
            "Модель для ",  # RU error prefix
            "не настроена",  # RU error: "Model for chat is not configured"
            # Generic errors (en + ru)
            "Error: ",  # "Error: <exception>" (en, note trailing space)
            "Ошибка: ",  # RU error: "Error: <exception>" (note the trailing space)
            "Internal error:",  # "Internal error: no response from model"
            "Внутренняя ошибка:",  # RU error
            "HTTP error",  # "HTTP error 400" (en)
            "Ошибка HTTP",  # RU error
            # Request errors (en + ru)
            "Request too long",  # "Request too long, please shorten the request"
            "Запрос слишком длинный",  # RU error
            "Session history is too long",  # "Session history is too long — start a new chat"
            "История сессии слишком длинна",  # RU error
            "Request cancelled",  # "Request cancelled - too long in queue"
            "Запрос отменён",  # RU error
            # Model response errors (en + ru)
            "Model returned empty response",
            "Модель вернула пустой ответ",  # RU error
            # Reasoning errors (en + ru)
            "Reasoning model unavailable:",  # "Reasoning model unavailable: GPU memory..."
            "Модель рассуждения недоступна:",  # RU error prefix
            "Reasoning failed:",  # "Reasoning failed: GPU memory exhausted..."
            "Рассуждение не удалось:",  # RU error prefix
            # Video generation errors (en + ru)
            "Video generation failed:",  # "Video generation failed: GPU memory..."
            "Генерация видео не удалась:",  # RU error prefix
            # Prompt template errors (en + ru)
            "Error loading prompt template",
            "Ошибка загрузки шаблона промпта",  # RU error
            # CUDA OOM (from llama.cpp directly, not translated)
            "CUDA out of memory",
            # llama-swap specific (Go binary, not translated)
            "upstream command exited",
            "exited prematurely",
            "unable to start process",
        )
        if any(text.startswith(pfx) for pfx in error_prefixes):
            return True
        # Level 3: Streaming errors — "⚠️ " marker appears after normal tokens.
        # The "⚠️ " prefix is only added by _format_user_error(), never by LLM.
        # So if we find "⚠️ " followed by an error prefix, it's definitely an error.
        if "⚠️ " in text:
            idx = text.index("⚠️ ")
            tail = text[idx + 3 :]  # skip "⚠️ "
            if any(tail.startswith(pfx) for pfx in error_prefixes):
                return True
        return False

    @staticmethod
    def _strip_thinking_tags(text: str) -> str:
        """Remove thinking/reasoning blocks from model output.

        Primary filtering happens in llamacpp_client.py at the backend level.
        This is a safety net for responses saved to DB.
        """
        return _strip_thinking_tags(text)

    @staticmethod
    def _strip_generic_reasoning(text: str) -> str:
        """Strip plain-text chain-of-thought reasoning as a safety net for DB.

        Mirrors ``llamacpp_client._strip_generic_reasoning`` — strips
        step-by-step reasoning markers (e.g. "Let me think:", "Final Answer
        Generation:") and returns only the answer text after the last marker.
        """
        return _strip_generic_reasoning(text)

    def _build_success_response(
        self,
        session_id: str,
        response: str,
        model_used: str,
        process_time: float | dict[str, float],
        message_id=None,
        extra: dict | None = None,
    ) -> dict[str, Any]:
        """Build a standardized success response dict."""
        result: dict[str, Any] = {
            "response": response,
            "session_id": session_id,
            "model_used": model_used,
            "assistant_timestamp": get_current_time_in_timezone_for_db(self.app),
            "response_time": process_time,
            "is_error": False,
        }
        if message_id is not None:
            result["message_id"] = message_id
        if extra:
            result.update(extra)
            if result.get("model_type"):
                # The live answer and the stored one must agree: the header is
                # painted from this dict long before any reload reads the row.
                result["model_type"] = answer_model_type(result["model_type"])
        return result

    @staticmethod
    def _is_task_subtask(task: dict[str, Any] | None) -> bool:
        """Is this queue request a Tasks-subsystem step (a tagged sub-task)?"""
        return bool(task and (task.get("data") or {}).get("task_step_subtask"))

    def _subtask_envelope(
        self,
        task: dict[str, Any] | None,
        session_id: str,
        response: str,
        file_path: str | None,
        media: dict[str, Any],
        meta: dict[str, Any] | None = None,
        backend: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Result envelope for a Tasks-subsystem step (media / RLM), else None.

        A task step has no chat session, so its artifact is returned in the
        result envelope (the executor stores it in the step's extra and the task
        view renders it) instead of being persisted as a chat message — the
        camera, vision and crawl sub-tasks have always worked that way. The
        normal chat path returns None and saves the message as before. ``meta``
        carries the chat-style header fields (model name / type / token usage)
        the executor merges into the step's extra.
        """
        if not self._is_task_subtask(task):
            return None
        envelope: dict[str, Any] = {"status": "completed", "session_id": session_id, "response": response}
        if file_path:
            envelope.update(
                {
                    "file_path": file_path,
                    "file_name": media.get("file_name"),
                    "file_type": media.get("file_type"),
                    "file_size": media.get("file_size"),
                }
            )
            preview = media.get("preview_data")
            if preview:
                envelope["preview_data"] = preview
        if meta:
            envelope.update(meta)
        if backend:
            # What the backend was told (spec Part C): the verifier compares the
            # produced artifact with this exact instruction.
            envelope["backend_prompt"] = str(backend.get("prompt") or "")
            envelope["backend_params"] = dict(backend.get("params") or {})
        return envelope

    @staticmethod
    def _subtask_usage_meta() -> dict[str, int] | None:
        """Real token totals of the current per-request account, or None.

        Camera and vision sub-tasks bill through the account opened in
        ``_process_request`` (their multimodal calls record into it); without
        this peek the totals were dropped by the worker's cleanup clause and
        the step header showed no tokens.
        """
        from app.utils import peek_usage_account

        totals = peek_usage_account() or {}
        usage = {
            "prompt_tokens": int(totals.get("prompt_tokens") or 0),
            "completion_tokens": int(totals.get("completion_tokens") or 0),
        }
        return usage if (usage["prompt_tokens"] or usage["completion_tokens"]) else None

    def _subtask_model_meta(self, model_name: str, model_type: str, with_usage: bool = False) -> dict[str, Any]:
        """Chat-style header metadata for a task-step envelope.

        ``model_type`` doubles as the emoji key in the task view (multimodal/
        image_gen/image_edit/video/rlm); the model name is the same value the
        chat message of that kind shows (multimodal/reasoning via
        get_model_config, image_gen/image_edit/video via their config).
        """
        meta: dict[str, Any] = {
            "model_name": str(model_name or ""),
            "model_type": answer_model_type(model_type),
        }
        usage = self._subtask_usage_meta() if with_usage else None
        if usage:
            meta["usage"] = usage
        return meta

    def _unload_video_pipeline(self) -> bool:
        """Unload LTX-Video pipeline to free VRAM after generation.

        Returns True when the wrapper confirmed the release (its pipeline is
        gone and its worker's CUDA context is released). False means the caller
        still has to restart the container to get the memory back.
        """
        try:
            from app.resource_manager import get_resource_manager

            rm = get_resource_manager()
            return rm.unload_video_pipeline()
        except Exception:
            return True

    def _get_vram_needed(self, model_type: str) -> int:
        """Dynamic VRAM threshold for a model type (weights + KV cache + overhead)."""
        from app.resource_manager import get_resource_manager

        rm = get_resource_manager()
        return rm.get_vram_needed_mb(model_type)

    def _save_and_respond(
        self,
        session_id: str,
        text: str,
        model_name: str,
        process_time: float | dict[str, float],
        is_error: bool = False,
        file_data=None,
        file_type=None,
        file_name=None,
        file_path=None,
        extra: dict | None = None,
        response_style: str = "neutral",
        user_id: str | None = None,
        consume_usage: bool = True,
    ) -> dict[str, Any]:
        """Save assistant message to DB and return response dict.

        For error replies (is_error=True) the response_style and
        completion_tokens fields are intentionally omitted from the result
        dict so the client does not render 🚀/🤖/⏱️ in the message header.

        ``consume_usage=False`` keeps the per-request usage account open for
        later messages of the same task (camera: snapshot + description pair);
        the last message consumes the totals.
        """
        cleaned_text = normalize_answer_sentinels(sanitize_foreign_script_insertions(text))
        if cleaned_text != text:
            self.app.logger.warning("answer cleanup: repaired glued foreign-script or sentinel text")
            text = cleaned_text
        # Consume the per-request usage account (real token counters wired by
        # the chat/reasoning/RLM processors). When it carries the submission
        # time, the reported duration is the FULL request time (queue wait +
        # load + generation), matching the seconds shown in the live header.
        usage = finish_usage_account() if consume_usage else None
        # prompt_tokens is the billed sum of every LLM call in the request;
        # context_tokens is the newest call's prompt — what the context badge
        # reports. They differ whenever the router or a tool round ran.
        context_tokens = int((usage or {}).get("last_prompt_tokens") or 0) or None
        if usage and usage.get("completion_tokens"):
            completion_tokens = usage["completion_tokens"]
            prompt_tokens = usage["prompt_tokens"] or 0
        else:
            completion_tokens = estimate_tokens(text) if text else 0
            prompt_tokens = None
        if usage and usage.get("submitted_at"):
            process_time = round(time.time() - usage["submitted_at"], 1)
        resp_time = process_time if isinstance(process_time, dict) else str(process_time)
        msg_id = save_message(
            session_id,
            "assistant",
            text,
            file_data=file_data,
            file_type=file_type,
            file_name=file_name,
            file_path=file_path,
            model_name=model_name,
            response_time=resp_time,
            response_style=response_style,
            user_id=user_id,
            completion_tokens=completion_tokens,
            prompt_tokens=prompt_tokens,
            context_tokens=context_tokens,
            model_type=answer_model_type((extra or {}).get("model_type")),
        )
        result = self._build_success_response(
            session_id, text, model_name, process_time, message_id=msg_id, extra=extra
        )
        try:
            branch_info = db.get_branch_info_for_message(session_id, msg_id)
            if branch_info:
                result["branch"] = branch_info
        except Exception:  # noqa: BLE001 - branch metadata is cosmetic
            pass
        if is_error:
            # Strip style/tokens/response_time so the client header shows only
            # the model name (e.g. "system") — no ⏱️/🚀/🤖 decorations.
            result.pop("response_style", None)
            result.pop("completion_tokens", None)
            result.pop("prompt_tokens", None)
            result.pop("context_tokens", None)
            result.pop("response_time", None)
        else:
            result["response_style"] = response_style
            result["completion_tokens"] = completion_tokens
            result["prompt_tokens"] = prompt_tokens
            result["context_tokens"] = context_tokens
        return result

    # ── VRAM guard & GPU management ──────────────────────────────────────

    def _log_gpu_state_before_op(self, op_name: str, needed_mb: int):
        """Log current GPU state before an operation for debugging."""
        from app.resource_manager import get_resource_manager

        rm = get_resource_manager()
        rm.log_gpu_memory(f"{op_name}-pre")

        try:
            import requests as req

            swap_url = self.app.config.get("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")
            resp = req.get(f"{swap_url.rstrip('/')}/running", timeout=5)
            if resp.status_code == 200:
                data = resp.json()
                loaded_models = len(data.get("running", []))
                self.logger.info(
                    f"[{op_name}] Before: VRAM={rm.hardware.available_vram_mb}MB, "
                    f"loaded_llama_models={loaded_models}, need={needed_mb}MB"
                )
        except Exception as e:
            self.logger.debug(f"Failed to check llama-swap: {e}")

    def _check_vram_ready(self, needed_mb: int) -> bool:
        """Verify that sufficient free VRAM is available by polling platform_detect."""
        try:
            from app.platform_detect import query_free_vram_mb
            from app.resource_manager import get_resource_manager

            rm = get_resource_manager()
            if rm.hardware.platform == "cpu":
                return True
            free = query_free_vram_mb(rm.hardware.platform)
            if free is not None:
                ready = free >= needed_mb
                if not ready:
                    self.logger.warning(f"VRAM check failed after unload: {free}MB free, need {needed_mb}MB")
                return ready
        except Exception as e:
            self.logger.error(f"VRAM verification failed: {e}")
        return False

    def _wait_for_vram_full(
        self, timeout: int | None = None, video_params: dict[str, Any] | None = None
    ) -> bool:
        """Wait until ALL LLM models are unloaded AND sufficient GPU VRAM is free.

        Unlike _wait_for_vram() which only checks a fixed MB threshold,
        this verifies via llama-swap /running endpoint AND requires
        enough VRAM for the video pipeline (estimated from file sizes
        or measured peak) — preventing OOM when video tries to load.

        Active unload synchronization: if models remain loaded in
        llama-swap after the initial POST /unload, re-triggers unload
        every poll cycle until /running reports 0.

        The deadline defaults to ``VRAM_WAIT_TIMEOUT_S`` (120 s) — a busy GPU
        is waited out, not reported as unavailable.
        """
        if timeout is None:
            timeout = int(self.app.config.get("VRAM_WAIT_TIMEOUT_S", 120))
        from app.resource_manager import get_resource_manager

        rm = get_resource_manager()
        llamacpp_url = self.app.config.get("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")
        video_module = self.app.modules.get("video")
        # Re-read the live backend: the attribute is cached by the last request,
        # and a stale "wan" asks for 15 GB before a 3 GB LTX clip.
        video_backend = video_module.current_backend() if video_module is not None else None
        min_free = (
            rm.estimate_video_vram_needed(
                video_params.get("width") if video_params else None,
                video_params.get("height") if video_params else None,
                video_params.get("num_frames") if video_params else None,
                backend=video_backend,
            )
            if video_params
            else rm.estimate_video_vram_needed(backend=video_backend)
        )

        self._unload_llamacpp_models()

        if rm.hardware.platform == "cpu":
            self.logger.info("VRAM skip: CPU platform — no GPU memory to wait for")
            return True

        deadline = time.time() + timeout

        while time.time() < deadline:
            rm._poll_vram()
            free = rm.hardware.available_vram_mb

            # Check llama-swap /running for loaded models
            loaded_count = -1  # unknown
            try:
                import requests as req

                resp = req.get(f"{llamacpp_url.rstrip('/')}/running", timeout=5)
                if resp.status_code == 200:
                    loaded_count = len(resp.json().get("running", []))
            except Exception:
                pass

            if loaded_count == 0 and free >= min_free:
                self.logger.info(f"VRAM full-ready: {free}MB free, 0 LLM models loaded, need ≥{min_free}MB")
                return True

            if loaded_count == 0:
                self.logger.info(f"VRAM: {free}MB free, need {min_free}MB — waiting for deallocation...")
            else:
                self.logger.info(f"VRAM: {free}MB free, {loaded_count} model(s) loaded — re-triggering unload...")
                self._unload_llamacpp_models()
            time.sleep(1)

        self.logger.warning(f"VRAM wait timeout ({timeout}s): {free}MB free, need {min_free}MB, models={loaded_count}")
        return False

    def _gpu_refusal_message(self, lang: str, fallback: str = "") -> str:
        """Localized reason for a refused model load.

        The generic "GPU memory unavailable" is wrong when the model itself would
        fit but the layers left on the CPU exceed the RAM; the resource manager
        records why it refused and this turns that into a user-facing sentence.
        """
        base = self.app.modules["base"]
        try:
            from app.resource_manager import get_resource_manager

            refusal = getattr(get_resource_manager(), "last_refusal", None) or {}
        except Exception:
            refusal = {}
        if refusal.get("code") == "ram_short":
            message: str = base._(
                "Not enough RAM for the model layers left on the CPU: {needed} MB needed, "
                "{available} MB available.",
                lang=lang,
            )
            return message.format(needed=refusal.get("needed_mb"), available=refusal.get("available_mb"))
        fallback_message: str = base._(fallback or "GPU memory unavailable. Try again in a moment.", lang=lang)
        return fallback_message

    def _unload_llamacpp_models(self):
        """Unload all llama.cpp models via llama-swap proxy.

        Must be called BEFORE any GPU-heavy operation (video, image gen, reasoning)
        to ensure no LLMs block VRAM availability.
        """
        from app.resource_manager import get_resource_manager

        rm = get_resource_manager()
        success = rm.unload_llamacpp_model()

        # Invalidate active model tracking in ALL llamacpp instances —
        # models were unloaded externally and _ensure_vram skip would be stale.
        for module_name in ("base", "multimodal", "rag"):
            module = self.app.modules.get(module_name)
            if module and hasattr(module, "llamacpp"):
                module.llamacpp.reset_active_model()

        if not success:
            self.logger.warning("Failed to unload llama.cpp models, proceeding anyway")

        return success

    def _apply_video_limits(
        self, task: dict[str, Any] | None, prompt_data: dict[str, Any] | None, lang: str, session_id: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Apply backend caps and, on CPU-only hosts, downgrade to fit RAM.

        Backend caps first: Wan 2.2 5B was trained on 121 frames (5 s), so a
        10-second request is shortened with a user-facing notice. Then the CPU
        planner runs — it is a no-op on a GPU host. Called AFTER the multimodal
        model was unloaded, so available RAM reflects real headroom. Notices are
        persisted via save_message() (rendered through the message_new SSE
        event); returns None when generation is impossible even at the fallback
        resolution.
        """
        video_module = self.app.modules.get("video")
        if not prompt_data or not video_module:
            return prompt_data, None

        notices: list[str] = []
        limited, limit_notice = video_module.apply_backend_limits(prompt_data, lang=lang)
        if limit_notice:
            prompt_data = limited
            notices.append(limit_notice)

        override, notice, error = video_module.plan_cpu_generation(prompt_data, lang=lang)
        if error:
            return None, error

        if override:
            prompt_data = {**prompt_data, **override}

        if notice:
            notices.append(notice)

        for notice_text in notices:
            # Persist via save_message() only: it publishes a message_new SSE
            # event carrying the REAL DB id, so the client dedups (displayedMessageIds)
            # and a later loadMessages() skips the row. Publishing a separate
            # "notice" SSE event with a synthetic id here used to render a second
            # copy of the same notice (observed on CPU video degrade).
            try:
                save_message(session_id, "assistant", notice_text, model_name="system", response_time="0")
            except Exception:
                self.logger.warning("Failed to persist video notice", exc_info=True)

        return prompt_data, None

    def _wait_for_vram(self, needed_mb: int = 6000, timeout: int | None = None) -> bool:
        """Block until at least ``needed_mb`` MB of VRAM is free AND no LLM tasks are running.

        First unloads llama.cpp models, then polls VRAM and llama-swap /running endpoint
        until sufficient space available AND no LLM processes occupy memory.
        Returns True on success, False if still insufficient after timeout.

        ``timeout`` bounds a genuinely stuck GPU only — it is NOT a "give up on a
        busy GPU" switch. The default comes from ``VRAM_WAIT_TIMEOUT_S`` (120 s):
        a hardcoded 30 s deadline turned a GPU that was still unloading a 12 GB
        model into «GPU memory unavailable. Try again in a moment.» and a failed
        task step.
        """
        if timeout is None:
            timeout = int(self.app.config.get("VRAM_WAIT_TIMEOUT_S", 120))
        self._unload_llamacpp_models()
        from app.resource_manager import get_resource_manager

        rm = get_resource_manager()
        if rm.hardware.platform == "cpu":
            self.logger.info("VRAM skip: CPU platform — no GPU memory to wait for")
            return True

        deadline = time.time() + timeout
        swap_url = self.app.config.get("LLAMA_SWAP_URL", "http://flai-llamaswap:8080")

        while time.time() < deadline:
            try:
                import requests as req

                resp = req.get(f"{swap_url.rstrip('/')}/running", timeout=5)
                if resp.status_code == 200:
                    data = resp.json()
                    running = data.get("running", [])
                    if len(running) > 0:
                        # Models reloaded by llama-swap (TTL) — unload again (no limit)
                        self.logger.info(f"VRAM: {len(running)} model(s) still running during wait, unloading again")
                        self._unload_llamacpp_models()
                        time.sleep(1)
                        continue
                    # len(running) == 0
                    from app.platform_detect import query_free_vram_mb
                    from app.resource_manager import get_resource_manager

                    rm = get_resource_manager()
                    free = query_free_vram_mb(rm.hardware.platform)
                    if free is not None and free >= needed_mb:
                        self.logger.info(f"VRAM check OK: {free}MB free, 0 LLM models loaded (needed={needed_mb}MB)")
                        return True
                    if free is not None:
                        self.logger.info(f"VRAM: {free}MB free, need {needed_mb}MB — waiting for CUDA dealloc...")

                self.app.logger.info(f"VRAM: waiting... (needed={needed_mb}MB, timeout={timeout}s)")
            except Exception as e:
                self.app.logger.debug(f"VRAM poll error: {e}")
            time.sleep(1)

        self.logger.error(f"VRAM wait timeout ({timeout}s) — insufficient VRAM, returning False")
        return False

    # ── Task handlers extracted from _process_request ──

    def _append_no_text_clause(self, prompt_data: dict, key: str = "prompt") -> dict:
        """Keep lettering out unless the request explicitly asked for it."""
        prompt = str(prompt_data.get(key) or "").rstrip()
        if prompt and "without any text" not in prompt.lower():
            prompt_data[key] = (
                prompt
                + ", clean illustration without any text, letters, numbers, captions or watermarks"
            )
        return prompt_data

    def _ensure_prompt_entities(self, task: dict | None, prompt_data: dict | None) -> dict | None:
        """Keep continuity entities in the final SD prompt.

        The multimodal prompt builder rephrases free text and can drop a named
        character or prop; the executor carries the sheet in ``data``, so the
        selected cards whose look is missing are appended before diffusion.
        """
        if not isinstance(prompt_data, dict):
            return prompt_data
        data = (task or {}).get("data") or {}
        bible = data.get("visual_bible_data")
        if not isinstance(bible, dict):
            return prompt_data
        key = "prompt" if "prompt" in prompt_data else "edit_prompt"
        prompt = str(prompt_data.get(key) or "")
        if not prompt:
            return prompt_data
        from app.tasks.continuity import ensure_entities_in_prompt, ensure_style_in_prompt

        prompt_data[key] = ensure_entities_in_prompt(
            prompt,
            bible,
            str(data.get("visual_bible_goal") or ""),
            str(data.get("visual_bible_criteria") or ""),
        )
        prompt_data[key] = ensure_style_in_prompt(prompt_data[key], bible)
        return prompt_data

    def _process_image_edit_task(
        self,
        message_text: str,
        file_data: str,
        file_type: str,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
        task: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Handle image editing request (image uploaded + edit comment)."""
        data = (task or {}).get("data") or {}

        # Pre-operation monitoring and VRAM cleanup
        self._log_gpu_state_before_op("sd-edit", 8000)

        # Unload ALL GPU resources before multimodal model
        self._unload_llamacpp_models()
        self._unload_video_pipeline()

        self._publish_stream_event(task, "task_progress", {"stage": "preparing_gpu"})

        if task and self._is_task_cancelled(task["id"]):
            self._publish_stream_event(task, "stream_cancelled")
            return self._build_error_response(
                session_id, self.app.modules["base"]._("Task cancelled", lang=lang), 0, lang,
                diagnostic_topic="images",
                task=task,
                user_id=user_id,
            )

        # Wait for guaranteed free VRAM (multimodal model needs ~8GB with KV cache)
        if not self._wait_for_vram(self._get_vram_needed("multimodal")):
            error_msg = self.app.modules["base"]._("GPU memory unavailable. Try again in a moment.", lang=lang)
            return self._build_error_response(session_id, error_msg, 0, lang, diagnostic_topic="images", task=task, user_id=user_id)

        mm_start = time.time()
        if task:
            from app.model_status import model_is_ready

        if not model_is_ready("multimodal"):
            self._publish_stream_event(task, "task_progress", {"stage": "loading_model"})
        self._publish_stream_event(task, "task_progress", {"stage": "analyzing_image"})
        # Corrective retry: append the verifier's reason to the edit prompt only,
        # never to `message_text` itself (the media envelope below echoes it).
        edit_prompt = message_text
        corrective_note = str(data.get("corrective_note") or "").strip()
        if corrective_note:
            from app.llamacpp_client import _tr

            with force_locale(lang):
                corrective_label = _tr("Fix the stated problem and redo this step.", lang)
            edit_prompt = f"{message_text}\n\n{corrective_note}. {corrective_label}"
        task_context = str(data.get("task_context") or "").strip()
        if task_context:
            edit_prompt = f"{edit_prompt}\n\nContext so far:\n{task_context}"
        continuity_sheet = str(data.get("visual_bible") or "").strip()
        if continuity_sheet:
            edit_prompt = f"{continuity_sheet}\n\n{edit_prompt}"
        # Prompt hygiene (spec §9a): the same source-marker strip as image_gen
        # (assembled text sanitized right before the prompt builder).
        from app.tasks.continuity import sanitize_reference_markers, strip_speech_for_image, wants_text_in_image

        edit_prompt = sanitize_reference_markers(edit_prompt)
        explicit_text = wants_text_in_image(edit_prompt)
        if not explicit_text:
            edit_prompt = strip_speech_for_image(edit_prompt)
        edit_data, error = self.app.modules["multimodal"].generate_edit_params(edit_prompt, file_data, lang=lang)
        mm_time = round(time.time() - mm_start, 1)
        if error:
            return self._build_error_response(session_id, error, mm_time, lang, diagnostic_topic="images", task=task, user_id=user_id)
        # Repair mode: keep the edit local (low strength) so the rest of the
        # illustration survives; a full-strength edit would redraw the scene.
        if bool(data.get("repair")) and isinstance(edit_data, dict):
            try:
                strength = float(edit_data.get("strength") or 0.42)
            except (TypeError, ValueError):
                strength = 0.42
            edit_data["strength"] = min(0.5, max(0.35, strength))
        if isinstance(edit_data, dict):
            if data.get("repair"):
                # Repair/polish edits must keep the source's exposure/contrast;
                # sd_cpp corrects the model's global lightening after the run.
                edit_data["tone_match"] = True
            elif not _EDIT_TONE_CHANGE_RE.search(message_text or ""):
                # Chat edit: preserve the source look unless the user explicitly
                # asks to change lighting/colour (then the requested change wins).
                edit_data["tone_match"] = True
        edit_data = self._ensure_prompt_entities(task, edit_data)
        if isinstance(edit_data, dict) and not explicit_text:
            edit_data = self._append_no_text_clause(edit_data, "edit_prompt")

        if task and self._is_task_cancelled(task["id"]):
            self._publish_stream_event(task, "stream_cancelled")
            return self._build_error_response(
                session_id, self.app.modules["base"]._("Task cancelled", lang=lang), mm_time, lang,
                diagnostic_topic="images",
                task=task,
                user_id=user_id,
            )

        edit_start = time.time()
        if task:
            self._publish_stream_event(task, "task_progress", {"stage": "editing_image"})

        # Unload multimodal model before SD — frees ~7.5GB VRAM for diffusion
        self._unload_llamacpp_models()
        self._unload_video_pipeline()

        image_result = self.app.modules["image"].edit_image(
            edit_data,
            file_data,
            lang=lang,
            task_id=task.get("id") if task else None,
            user_id=user_id,
            session_id=session_id,
        )
        edit_time = round(time.time() - edit_start, 1)

        if not image_result["success"]:
            self._preload_multimodal_sync()
            return self._build_error_response(
                session_id,
                image_result.get("error", self.app.modules["base"]._("Image editing failed", lang=lang)),
                mm_time + edit_time,
                lang,
                diagnostic_topic="images",
                task=task,
                user_id=user_id,
            )

        # Show a notice when the image was downscaled — either the large-source
        # 1024px cap or the CPU-mode halving (which additionally shrinks output).
        resize_notice = None
        resize_notice_id = None
        cpu_dg = image_result.get("cpu_degrade") or {}
        if cpu_dg.get("degraded"):
            orig_w, orig_h = cpu_dg["original_size"]
            new_w, new_h = cpu_dg["new_size"]
            with force_locale(lang):
                resize_text = (
                    self.app.modules["base"]
                    ._(
                        "CPU mode: reduced resolution {new_w}×{new_h} (requested {orig_w}×{orig_h}).",
                        lang=lang,
                    )
                    .format(new_w=new_w, new_h=new_h, orig_w=orig_w, orig_h=orig_h)
                )
            if not self._is_task_subtask(task):
                resize_notice_id = save_message(
                    session_id, "assistant", resize_text, model_name="system", response_time="0"
                )
            resize_notice = resize_text
        elif image_result.get("resized") and image_result.get("original_size") and image_result.get("new_size"):
            orig_w, orig_h = image_result["original_size"]
            new_w, new_h = image_result["new_size"]
            lang_for_msg = lang
            with force_locale(lang_for_msg):
                resize_text = (
                    self.app.modules["base"]
                    ._(
                        "Maximum resolution for editing is {max_w}×{max_h}. "
                        "The image has been resized from {orig_w}×{orig_h} to {new_w}×{new_h}.",
                        lang=lang_for_msg,
                    )
                    .format(max_w=1024, max_h=1024, orig_w=orig_w, orig_h=orig_h, new_w=new_w, new_h=new_h)
                )
            if not self._is_task_subtask(task):
                resize_notice_id = save_message(
                    session_id, "assistant", resize_text, model_name="system", response_time="0"
                )
            resize_notice = resize_text

        # Reload multimodal model for next interaction
        self._preload_multimodal_sync()

        template = self.app.modules["base"]._("Image edited from request: {query}", lang=lang)
        prefix = "🎨 " + template.replace("{query}", "")
        message_text_out = json.dumps({"prefix": prefix, "text": message_text}, ensure_ascii=False)
        file_path = None
        if image_result.get("image_data"):
            self.app.logger.info(f"Edit: saving image, data length={len(image_result['image_data'])}")
            file_path = save_uploaded_file(
                file_data=image_result["image_data"],
                filename=image_result["file_name"],
                session_id=session_id,
                upload_folder=self.app.config["UPLOAD_FOLDER"],
                user_id=user_id,
            )
            self.app.logger.info(f"Edit: saved to file_path={file_path}")
        else:
            self.app.logger.warning("Edit: no image_data in result")

        extra = {
            "task_id": task.get("id") if task else None,
            "file_path": file_path,
            "file_name": image_result["file_name"],
            "file_size": image_result["file_size"],
            "file_type": image_result["file_type"],
            "mm_time": mm_time,
            "gen_time": edit_time,
            "mm_model": image_result.get("mm_model"),
            "gen_model": "flux-2-klein-4b",
            "response_time": {
                "mm_time": mm_time,
                "gen_time": edit_time,
                "mm_model": image_result.get("mm_model"),
                "gen_model": "flux-2-klein-4b",
            },
            "resize_notice": resize_notice,
            "resize_notice_id": resize_notice_id,
        }
        subtask_result = self._subtask_envelope(
            task,
            session_id,
            message_text,
            file_path,
            image_result,
            meta=self._subtask_model_meta("flux-2-klein-4b", "image_edit", with_usage=True),
            backend={
                "prompt": str(edit_data.get("prompt") or ""),
                "params": {k: v for k, v in edit_data.items() if k != "prompt"},
            },
        )
        if subtask_result is not None:
            return subtask_result
        return self._save_and_respond(
            session_id,
            message_text_out,
            "flux-2-klein-4b",
            {"mm_time": mm_time, "gen_time": edit_time},  # type: ignore[arg-type]
            file_data=None,
            file_type=image_result["file_type"],
            file_name=image_result["file_name"],
            file_path=file_path,
            extra={**extra, "model_type": "image_edit"},
            response_style=response_style,
        )

    def _process_image_gen_task(
        self,
        query: str,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
        task: dict[str, Any] | None = None,
        images: list[str] | None = None,
    ) -> dict[str, Any]:
        """Handle image generation from text (router action_type='image').

        ``images`` are attached example images («draw something similar»):
        each one is described by the multimodal model and the descriptions are
        prepended to the SD prompt as reference examples. SD itself still
        receives text only."""
        data = (task or {}).get("data") or {}
        if "image" not in self.app.modules:
            return self._build_error_response(
                session_id, self.app.modules["base"]._("Image generation module unavailable", lang=lang), 0, lang,
                diagnostic_topic="images",
                task=task,
                user_id=user_id,
            )
        image_module = self.app.modules["image"]
        if not image_module.available:
            # A probe failure is NOT proof the service is down: the wrapper is
            # single-threaded and cannot answer /health while it renders (live:
            # steps died in ~5 s with «Image generation module unavailable»
            # during a running generation). Re-probe once for a stale flag, then
            # attempt the request — a genuinely dead service reports itself.
            image_module.check_availability()
            if not image_module.available:
                self.app.logger.warning("sd-wrapper health probe failed — attempting the generation anyway")

        # Pre-operation monitoring and VRAM cleanup
        self._log_gpu_state_before_op("sd-gen", 8000)

        # Unload ALL GPU resources before multimodal model
        self._unload_llamacpp_models()
        self._unload_video_pipeline()

        self._publish_stream_event(task, "task_progress", {"stage": "preparing_gpu"})

        if task and self._is_task_cancelled(task["id"]):
            self._publish_stream_event(task, "stream_cancelled")
            return self._build_error_response(
                session_id, self.app.modules["base"]._("Task cancelled", lang=lang), 0, lang,
                diagnostic_topic="images",
                task=task,
                user_id=user_id,
            )

        # Wait for guaranteed free VRAM (multimodal model needs ~8GB with KV cache)
        if not self._wait_for_vram(self._get_vram_needed("multimodal")):
            error_msg = self.app.modules["base"]._("GPU memory unavailable. Try again in a moment.", lang=lang)
            return self._build_error_response(session_id, error_msg, 0, lang, diagnostic_topic="images", task=task, user_id=user_id)

        if not self._check_vram_ready(self._get_vram_needed("multimodal")):
            error_msg = self.app.modules["base"]._("GPU memory check failed. Please try again.", lang=lang)
            return self._build_error_response(session_id, error_msg, 0, lang, diagnostic_topic="images", task=task, user_id=user_id)

        mm_start = time.time()
        if task:
            self._publish_stream_event(task, "task_progress", {"stage": "analyzing_prompt"})
        # Attached example images: describe each one so the SD prompt can
        # reference them ("draw something similar"). Real aspect ratio of each
        # example is appended so the SD format matches the reference.
        example_sections = self._collect_reference_examples(images, lang)
        if example_sections:
            self.app.logger.info(f"Image gen: {len(example_sections)} example descriptions collected")
        generation_query = query
        if example_sections:
            from flask_babel import gettext as _

            with force_locale(lang):
                examples_header = _("Reference examples (draw something similar):")
            generation_query = f"{query}\n\n{examples_header}\n" + "\n".join(example_sections)
        # Corrective retry: the verifier rejected the previous attempt — pass
        # its reason into the SD prompt so the generator fixes the issue. It is
        # appended to the PROMPT only (generation_query), never to `query` —
        # the media envelope echoes `query` and would leak it into the step.
        corrective_note = str(data.get("corrective_note") or "").strip()
        if corrective_note:
            from app.llamacpp_client import _tr

            with force_locale(lang):
                corrective_label = _tr("Fix the stated problem and redo this step.", lang)
            generation_query = f"{generation_query}\n\n{corrective_note}. {corrective_label}"
        task_context = str(data.get("task_context") or "").strip()
        if task_context:
            generation_query = f"{generation_query}\n\nContext so far:\n{task_context}"
        # Continuity sheet injection (Task 5) — rendered by the executor and
        # carried in the queued request's ``data``; already includes its header.
        continuity_sheet = str(data.get("visual_bible") or "").strip()
        if continuity_sheet:
            generation_query = f"{continuity_sheet}\n\n{generation_query}"
        # Prompt hygiene (spec §9a): source-reference markers (document line
        # ranges, localized "(source: …)" citation stubs) left by the extractor
        # reach the SD prompt as garbage text/CJK/digits. The sanitizer strips
        # the markers from the ASSEMBLED query — scene numbering and quoted
        # inscriptions (legitimate text content) survive.
        from app.tasks.continuity import sanitize_reference_markers, strip_speech_for_image, wants_text_in_image

        generation_query = sanitize_reference_markers(generation_query)
        explicit_text = wants_text_in_image(generation_query)
        if not explicit_text:
            generation_query = strip_speech_for_image(generation_query)
        prompt_data, error = self.app.modules["multimodal"].generate_image_params(
            generation_query, lang=lang, response_style=response_style
        )
        mm_time = round(time.time() - mm_start, 1)
        if error:
            return self._build_error_response(session_id, error, mm_time, lang, diagnostic_topic="images", task=task, user_id=user_id)
        prompt_data = self._ensure_prompt_entities(task, prompt_data)
        if isinstance(prompt_data, dict) and not explicit_text:
            prompt_data = self._append_no_text_clause(prompt_data, "prompt")

        if task and self._is_task_cancelled(task["id"]):
            self._publish_stream_event(task, "stream_cancelled")
            return self._build_error_response(
                session_id, self.app.modules["base"]._("Task cancelled", lang=lang), mm_time, lang,
                diagnostic_topic="images",
                task=task,
                user_id=user_id,
            )

        gen_start = time.time()
        if task:
            self._publish_stream_event(task, "task_progress", {"stage": "generating_image"})

        # Unload multimodal model before SD — frees ~7.5GB VRAM for diffusion
        self._unload_llamacpp_models()
        self._unload_video_pipeline()

        image_result = self.app.modules["image"]._call_wrapper(
            prompt_data,
            lang=lang,
            task_id=task.get("id") if task else None,
            user_id=user_id,
            session_id=session_id,
        )
        gen_time = round(time.time() - gen_start, 1)

        if not image_result["success"]:
            # Reload multimodal for next request even on failure
            self._preload_multimodal_sync()
            return self._build_error_response(session_id, image_result["error"], mm_time + gen_time, lang, diagnostic_topic="images", task=task, user_id=user_id)

        # CPU mode halves the generation size: surface the reduced resolution.
        # Only for chat — a task step keeps the notice out of the chat tables.
        cpu_notice_id = None
        cpu_notice = None
        cpu_dg = image_result.get("cpu_degrade") or {}
        if cpu_dg.get("degraded"):
            orig_w, orig_h = cpu_dg["original_size"]
            new_w, new_h = cpu_dg["new_size"]
            with force_locale(lang):
                cpu_notice = (
                    self.app.modules["base"]
                    ._(
                        "CPU mode: reduced resolution {new_w}×{new_h} (requested {orig_w}×{orig_h}).",
                        lang=lang,
                    )
                    .format(new_w=new_w, new_h=new_h, orig_w=orig_w, orig_h=orig_h)
                )
            if not self._is_task_subtask(task):
                cpu_notice_id = save_message(
                    session_id, "assistant", cpu_notice, model_name="system", response_time="0"
                )

        # Unload video pipeline after SD generation — frees VRAM for subsequent LLM
        self._unload_video_pipeline()

        # Reload multimodal model for next interaction
        self._preload_multimodal_sync()

        sd_model = self.app.config.get("SD_MODEL_TYPE", "z_image_turbo")
        template = self.app.modules["base"]._("Image generated from request: {query}", lang=lang)
        prefix = "🎨 " + template.replace("{query}", "")
        message_text = json.dumps({"prefix": prefix, "text": query}, ensure_ascii=False)
        file_path = None
        if image_result.get("image_data"):
            file_path = save_uploaded_file(
                file_data=image_result["image_data"],
                filename=image_result["file_name"],
                session_id=session_id,
                upload_folder=self.app.config["UPLOAD_FOLDER"],
                user_id=user_id,
            )

        mm_model = self._get_model_name("multimodal") or "unknown"
        extra = {
            "task_id": task.get("id") if task else None,
            "file_path": file_path,
            "file_name": image_result["file_name"],
            "file_size": image_result["file_size"],
            "file_type": image_result["file_type"],
            "mm_time": mm_time,
            "gen_time": gen_time,
            "mm_model": mm_model,
            "gen_model": sd_model,
            "response_time": {"mm_time": mm_time, "gen_time": gen_time, "mm_model": mm_model, "gen_model": sd_model},
            "resize_notice": cpu_notice,
            "resize_notice_id": cpu_notice_id,
        }
        subtask_result = self._subtask_envelope(
            task,
            session_id,
            query,
            file_path,
            image_result,
            meta=self._subtask_model_meta(sd_model, "image_gen", with_usage=True),
            backend={
                "prompt": str(prompt_data.get("prompt") or ""),
                "params": {k: v for k, v in prompt_data.items() if k != "prompt"},
            },
        )
        if subtask_result is not None:
            return subtask_result
        return self._save_and_respond(
            session_id,
            message_text,
            sd_model,
            {"mm_time": mm_time, "gen_time": gen_time},
            file_data=None,
            file_type=image_result["file_type"],
            file_name=image_result["file_name"],
            file_path=file_path,
            extra={**extra, "model_type": "image_gen"},
            response_style=response_style,
        )

    def _requeue_video_task(
        self,
        query: str,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
        file_data: str | None = None,
        file_type: str | None = None,
        file_name: str | None = None,
        user_class: int = 2,
        soundtrack_path: str | None = None,
    ) -> dict[str, Any]:
        """Re-queue a video generation task to the slow queue.
        Called when router detects [-VIDEO-] marker in text/image+text response.
        """
        request_data = {
            "type": "video",
            "text": query,
            "preview": (query[:50] + "...") if query else self.app.modules["base"]._("Video request", lang=lang),
            "response_style": response_style,
        }
        if file_data:
            request_data["file_data"] = file_data
            request_data["file_type"] = file_type
            request_data["file_name"] = file_name
        if soundtrack_path:
            # A video request that carried an audio file keeps it as its score.
            request_data["soundtrack_path"] = soundtrack_path

        # Carry the router/multimodal-phase usage into the re-queued task so
        # tokens spent before the video generation merge into the same bill.
        account_id = current_usage_account_id()
        usage = finish_usage_account()
        if account_id:
            request_data["request_id"] = account_id
            request_data["submitted_at"] = (usage or {}).get("submitted_at") or time.time()
            request_data["usage_accum"] = {
                "prompt_tokens": (usage or {}).get("prompt_tokens", 0),
                "completion_tokens": (usage or {}).get("completion_tokens", 0),
            }

        new_request_id, position_info = self.add_request(user_id, session_id, request_data, user_class, lang=lang)
        self.app.logger.info(
            f"Re-queued video task {new_request_id} for session {session_id} (position {position_info['position']})"
        )

        return {
            "status": "queued",
            "request_id": new_request_id,
            "position": position_info["position"],
            "estimated_wait": position_info["estimated_seconds"],
        }

    def _requeue_media_mux_task(
        self,
        visual_path: str,
        soundtrack_path: str,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
        user_class: int = 2,
    ) -> dict[str, Any]:
        """Combine an attached clip with an attached audio file — no generation.

        The router named video for a request that already carries its picture, so
        rendering a new clip would throw both attachments away. ffmpeg only: the
        task takes no GPU lock and touches no model.
        """
        request_data: dict[str, Any] = {
            "type": "media_mux",
            "kind": "video",
            "visual_path": visual_path,
            "soundtrack_path": soundtrack_path,
            "text": "",
            "preview": self.app.modules["base"]._("Video with the attached audio", lang=lang),
            "response_style": response_style,
            "stream": True,
        }
        account_id = current_usage_account_id()
        usage = finish_usage_account()
        if account_id:
            request_data["request_id"] = account_id
            request_data["submitted_at"] = (usage or {}).get("submitted_at") or time.time()
            request_data["usage_accum"] = {
                "prompt_tokens": (usage or {}).get("prompt_tokens", 0),
                "completion_tokens": (usage or {}).get("completion_tokens", 0),
            }
        new_request_id, position_info = self.add_request(user_id, session_id, request_data, user_class, lang=lang)
        self.app.logger.info(
            f"Re-queued media mux task {new_request_id} for session {session_id} "
            f"(position {position_info['position']})"
        )
        return {
            "status": "queued",
            "request_id": new_request_id,
            "position": position_info["position"],
            "estimated_wait": position_info["estimated_seconds"],
        }

    def _requeue_image_task(
        self,
        query: str,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
        user_class: int = 2,
        images: list[str] | None = None,
    ) -> dict[str, Any]:
        """Re-queue an image generation task to the slow queue.
        Prevents concurrent sd-wrapper requests which cause timeouts.
        ``images`` carries attached example images ('draw something similar'):
        the generation task describes them first and feeds the descriptions
        into the SD prompt as reference examples."""
        request_data = {
            "type": "image_gen",
            "text": query,
            "preview": (query[:50] + "...") if query else self.app.modules["base"]._("Image request", lang=lang),
            "response_style": response_style,
        }
        if images:
            request_data["images"] = images
        # Carry the router-phase usage into the re-queued task so the fast
        # worker's router tokens merge into the same bill (see _process_request).
        account_id = current_usage_account_id()
        usage = finish_usage_account()
        if account_id:
            request_data["request_id"] = account_id
            request_data["submitted_at"] = (usage or {}).get("submitted_at") or time.time()
            request_data["usage_accum"] = {
                "prompt_tokens": (usage or {}).get("prompt_tokens", 0),
                "completion_tokens": (usage or {}).get("completion_tokens", 0),
            }
        new_request_id, position_info = self.add_request(user_id, session_id, request_data, user_class, lang=lang)
        self.app.logger.info(
            f"Re-queued image task {new_request_id} for session {session_id} (position {position_info['position']})"
        )
        return {
            "status": "queued",
            "request_id": new_request_id,
            "position": position_info["position"],
            "estimated_wait": position_info["estimated_seconds"],
        }

    def _requeue_reasoning_task(
        self,
        query: str,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
        user_class: int = 2,
        rag_context: str = "",
        rag_source: str = "",
        skip_rag: bool = False,
        graph_section: str = "",
    ) -> dict[str, Any]:
        """Re-queue a reasoning task to the slow queue.
        Prevents GPU contention with SD/Video (all GPU ops are serialised
        through the slow worker).
        When skip_rag=True, the slow worker will NOT retry RAG search
        (used when RAG was already tried on the fast worker and found nothing).
        """
        request_data = {
            "type": "reasoning_task",
            "text": query,
            "preview": (query[:50] + "...") if query else self.app.modules["base"]._("Reasoning request", lang=lang),
            "response_style": response_style,
            "graph_section": graph_section,
        }
        # Carry the original request identity + usage into the re-queued task so
        # the slow worker can account router + generation tokens together and
        # report the full request duration (submission → answer).
        account_id = current_usage_account_id()
        usage = finish_usage_account()
        if account_id:
            request_data["request_id"] = account_id
            request_data["submitted_at"] = (usage or {}).get("submitted_at") or time.time()
            request_data["usage_accum"] = {
                "prompt_tokens": (usage or {}).get("prompt_tokens", 0),
                "completion_tokens": (usage or {}).get("completion_tokens", 0),
            }
        if rag_context:
            request_data["rag_context"] = rag_context
            request_data["rag_source"] = rag_source
        if skip_rag:
            request_data["skip_rag"] = True
        new_request_id, position_info = self.add_request(user_id, session_id, request_data, user_class, lang=lang)
        self.app.logger.info(
            f"Re-queued reasoning task {new_request_id} for session {session_id} (position {position_info['position']})"
        )
        return {
            "status": "queued",
            "request_id": new_request_id,
            "position": position_info["position"],
            "estimated_wait": position_info["estimated_seconds"],
        }

    def _requeue_crawl_task(
        self,
        query: str,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
        user_class: int = 2,
        url: str = "",
    ) -> dict[str, Any]:
        """Re-queue a deep site study task on the dedicated crawl queue.

        A crawl is multi-minute CPU-only HTTP work, so it must never run on
        the fast worker (which would block all text chat) and never holds the
        GPU lock while crawling — the task takes it only for the indexing phase.
        The router's half-account is carried across the queue hop so
        the reasoning continuation re-opened by _process_crawl_task bills the
        router and the answer together.
        """
        request_data: dict[str, Any] = {
            "type": "crawl_task",
            "query": query,
            "preview": (query[:50] + "...") if query else self.app.modules["base"]._("Studying the site…", lang=lang),
            "response_style": response_style,
        }
        if url:
            request_data["url"] = url
        account_id = current_usage_account_id()
        usage = finish_usage_account()
        if account_id:
            request_data["request_id"] = account_id
            request_data["submitted_at"] = (usage or {}).get("submitted_at") or time.time()
            request_data["usage_accum"] = {
                "prompt_tokens": (usage or {}).get("prompt_tokens", 0),
                "completion_tokens": (usage or {}).get("completion_tokens", 0),
            }
        new_request_id, position_info = self.add_request(
            user_id, session_id, request_data, user_class, lang=lang, task_type="crawl_task"
        )
        self.app.logger.info(
            f"Re-queued crawl task {new_request_id} for session {session_id} (position {position_info['position']})"
        )
        return {
            "status": "queued",
            "request_id": new_request_id,
            "position": position_info["position"],
            "estimated_wait": position_info["estimated_seconds"],
        }

    def add_rlm_task(
        self,
        user_id: str,
        session_id: str,
        doc_ids: list[str],
        question: str,
        user_class: int = 2,
        lang: str = "ru",
        image_data: str | None = None,
        image_type: str | None = None,
        image_name: str | None = None,
        images: list[dict[str, Any]] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Enqueue an RLM deep-analysis task on the slow queue.

        Attached images are passed as base64 in the task payload (one entry per
        image, ``images=[{data,type,name}, …]``; the legacy single-image
        arguments are still accepted and prepended); the slow worker describes
        each with the multimodal model and adds the descriptions to the
        analysis corpus as documents named "Image (name)".
        """
        request_data: dict[str, Any] = {
            "type": "rlm_analysis",
            "text": question,
            "doc_ids": doc_ids,
            "preview": (question[:50] + "...") if question else self.app.modules["base"]._("Deep analysis", lang=lang),
        }
        parts: list[dict[str, Any]] = []
        if image_data:
            parts.append({"data": image_data, "type": image_type or "image/jpeg", "name": image_name})
        for extra in images or []:
            if extra.get("data"):
                parts.append(extra)
        if len(parts) == 1:
            request_data["file_data"] = parts[0]["data"]
            request_data["file_type"] = parts[0].get("type") or "image/jpeg"
            request_data["file_name"] = parts[0].get("name")
        elif parts:
            request_data["images"] = parts
            request_data["file_data"] = parts[0]["data"]
            request_data["file_type"] = parts[0].get("type") or "image/jpeg"
            request_data["file_name"] = parts[0].get("name")
        return self.add_request(user_id, session_id, request_data, user_class, lang=lang)

    def _process_rlm_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Run an explicit deep-analysis (RLM) task on the slow worker."""
        from app.db import get_readable_document
        from app.resource_manager import get_resource_manager
        from app.utils import extract_text_from_file
        from modules.rlm import RlmModule

        request_data = task.get("data", {})
        session_id = task["session_id"]
        user_id = task["user_id"]
        lang = task.get("lang", "ru")
        question = request_data.get("text", "")
        doc_ids = request_data.get("doc_ids", [])

        # The usage account is opened in _process_request (single entry point);
        # image description, RLM sub-calls and the final answer all accumulate
        # into it.

        if not doc_ids and not request_data.get("file_data"):
            return self._build_error_response(
                session_id, self.app.modules["base"]._("No documents selected for analysis", lang), 0, lang
            )

        if not self._reasoning_model_is_resident():
            self._publish_stream_event(task, "task_progress", {"stage": self._model_load_stage()})
        # Publish task_stage events for the task view when RLM runs as a subtask.
        from app.tasks.events import publish_task_stage

        subtask_step_id = (request_data or {}).get("task_step_subtask")
        subtask_task_val = None
        if subtask_step_id:
            try:
                from app.tasks.store import get_task as _gt

                subtask_task_val = _gt(task["session_id"])
            except Exception:
                pass

        def _publish_rlm_stage(stage: str, count: int | None = None) -> None:
            if subtask_task_val is not None:
                publish_task_stage(self.app, subtask_task_val, stage, count=count)

        def on_stage(stage: str, extra: dict | None = None) -> None:
            payload = {"stage": stage}
            if extra:
                payload.update(extra)
            self._publish_stream_event(task, "task_progress", payload)
            _publish_rlm_stage(stage, (extra or {}).get("step"))

        on_stage("rlm_reading", None)

        corpus: dict[str, str] = {}
        documents_folder = self.app.config["DOCUMENTS_FOLDER"]
        for doc_id in doc_ids:
            # A document shared with this user is read from the owner's copy:
            # sharing is an access right, not a duplicate of the file.
            doc = get_readable_document(doc_id, user_id)
            if not doc or not doc.get("file_path"):
                continue
            full_path = os.path.join(documents_folder, doc["file_path"])
            text = extract_text_from_file(full_path)
            if not text:
                recognized_path = os.path.splitext(full_path)[0] + ".recognized_text"
                if os.path.exists(recognized_path):
                    try:
                        with open(recognized_path, encoding="utf-8") as f:
                            text = f.read()
                        self.app.logger.info(f"_process_rlm_task: used recognized text for document {doc_id}")
                    except OSError:
                        self.app.logger.warning(
                            f"_process_rlm_task: could not read recognized_text for image doc {doc_id}"
                        )
            if text:
                corpus[doc.get("filename", doc_id)] = text
            else:
                # no text and no sidecar -> repair once
                import contextlib as _ctx

                with _ctx.suppress(Exception):
                    subtask_task_val = subtask_task_val
                try:
                    from app.tasks.store import get_task as _gt

                    if subtask_task_val is None and subtask_step_id:
                        subtask_task_val = _gt(task["session_id"])
                except Exception:
                    pass
                if subtask_task_val is not None:
                    try:
                        from app.tasks.events import publish_task_stage

                        publish_task_stage(self.app, subtask_task_val, "indexing_document")
                    except Exception:
                        pass
                # enqueue repair
                try:
                    q = RedisRequestQueue(self.app, start_workers=False)
                    docs_folder = self.app.config["DOCUMENTS_FOLDER"]
                    full_path = os.path.join(docs_folder, doc.get("file_path"))
                    ext = os.path.splitext(full_path)[1].lower()
                    if ext in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tiff", ".tif", ".pdf"):
                        rq = {
                            "id": str(__import__("uuid").uuid4()),
                            "session_id": str(__import__("uuid").uuid4()),
                            "user_id": user_id,
                            "lang": lang,
                            "data": {
                                "type": "describe_document_image",
                                "doc_id": doc_id,
                                "file_path": doc.get("file_path"),
                            },
                            "user_class": 5,
                        }
                    else:
                        rq = {
                            "id": str(__import__("uuid").uuid4()),
                            "session_id": str(__import__("uuid").uuid4()),
                            "user_id": user_id,
                            "lang": lang,
                            "data": {"type": "index_document", "doc_id": doc_id, "file_path": doc.get("file_path")},
                            "user_class": 5,
                        }
                    q.add_request(
                        user_id=user_id, session_id=rq["session_id"], request_data=rq["data"], user_class=5, lang=lang
                    )
                except Exception as e:
                    self.app.logger.warning(f"rlm corpus repair enqueue failed: {e}")
                # wait a bit
                try:
                    import time as _time

                    _time.sleep(3)
                except Exception:
                    pass
                # re-read
                text = extract_text_from_file(full_path)
                if not text:
                    recognized_path = os.path.splitext(full_path)[0] + ".recognized_text"
                    if os.path.exists(recognized_path):
                        try:
                            with open(recognized_path, encoding="utf-8") as f:
                                text = f.read()
                        except Exception:
                            pass
                if text:
                    corpus[doc.get("filename", doc_id)] = text

        rm = get_resource_manager()
        if not rm:
            return self._build_error_response(
                session_id,
                self.app.modules["base"]._("Reasoning model unavailable: GPU memory check failed. Try again.", lang),
                0,
                lang,
                diagnostic_topic="deep_analysis",
                task=task,
                user_id=user_id,
            )

        # Attached image: describe it with the multimodal model and treat the
        # description as a corpus document named "Image (file)".
        rlm_images: list[dict[str, Any]] = []
        if request_data.get("images"):
            rlm_images = [p for p in request_data["images"] if p.get("data")]
        elif request_data.get("file_data"):
            rlm_images = [
                {
                    "data": request_data["file_data"],
                    "type": request_data.get("file_type") or "image/jpeg",
                    "name": request_data.get("file_name"),
                }
            ]
        if rlm_images:
            if not rm.ensure_vram_for("multimodal"):
                return self._build_error_response(
                    session_id,
                    self._gpu_refusal_message(
                        lang, "Reasoning model unavailable: GPU memory check failed. Try again."
                    ),
                    0,
                    lang,
                    diagnostic_topic="deep_analysis",
                    task=task,
                    user_id=user_id,
                )
            multimodal = self.app.modules.get("multimodal")
            if not multimodal:
                return self._build_error_response(
                    session_id,
                    self.app.modules["base"]._("Unable to recognize the image for deep analysis", lang),
                    0,
                    lang,
                    diagnostic_topic="deep_analysis",
                    task=task,
                    user_id=user_id,
                )
            # Describe each image one by one (one GPU session, sequential calls).
            for img_part in rlm_images:
                description, describe_error = multimodal.describe_image_for_rlm(img_part["data"], lang)
                if describe_error or not description:
                    message = describe_error or self.app.modules["base"]._(
                        "Unable to recognize the image for deep analysis", lang
                    )
                    return self._build_error_response(session_id, message, 0, lang, diagnostic_topic="deep_analysis", task=task, user_id=user_id)
                image_name = img_part.get("name") or self.app.modules["base"]._("Image", lang=lang)
                corpus[f"Изображение ({image_name})"] = description

        if not corpus:
            return self._build_error_response(
                session_id, self.app.modules["base"]._("Selected documents contain no extractable text", lang), 0, lang
            )

        limit_chars = self.app.config.get("RLM_MAX_CORPUS_CHARS", 50_000_000)
        if sum(len(text) for text in corpus.values()) > limit_chars:
            return self._build_error_response(
                session_id,
                self.app.modules["base"]
                ._(
                    "The selected documents are too large for deep analysis "
                    "(limit: {limit} characters). Select fewer or smaller documents.",
                    lang,
                )
                .format(limit=limit_chars),
                0,
                lang,
            )

        if not rm.ensure_vram_for_reasoning():
            return self._build_error_response(
                session_id,
                self._gpu_refusal_message(
                    lang, "Reasoning model unavailable: GPU memory check failed. Try again."
                ),
                0,
                lang,
                diagnostic_topic="deep_analysis",
                task=task,
                user_id=user_id,
            )

        rm.mark_rlm_busy()
        request_start = task.get("timestamp", time.time())
        try:
            module = self.app.modules.get("rlm") or RlmModule(self.app)

            result = module.run(
                task=task,
                question=question,
                corpus=corpus,
                user_id=user_id,
                session_id=session_id,
                lang=lang,
                on_stage=on_stage,
                is_cancelled=lambda: self._is_task_cancelled(task["id"]),
            )
        finally:
            rm.mark_rlm_idle()
            _publish_rlm_stage("")

        # Total time from request submission (queue wait + document reading +
        # image description + model load + analysis), not just the actor loop.
        elapsed = round(time.time() - request_start, 1)
        on_stage("rlm_finalizing", None)

        trace_payload = [
            {"step": t.step, "tool": t.tool, "args": t.args, "observation": t.observation} for t in result.trace
        ]
        if result.trace:
            self.redis.setex(f"rlm_trace:{task['id']}", 3600, json.dumps(trace_payload))

        if result.error == "cancelled":
            self._publish_stream_event(task, "stream_cancelled")
            return {"status": "cancelled", "session_id": session_id}
        if result.error and not result.answer:
            local_errors = {
                "step limit reached": self.app.modules["base"]._(
                    "Deep analysis: the model did not reach a final answer within the step limit.", lang
                ),
                "empty final answer": self.app.modules["base"]._(
                    "Deep analysis: the model produced an empty answer.", lang
                ),
                "task timeout": self.app.modules["base"]._(
                    "Deep analysis: the task exceeded the time limit. A partial trace has been saved.", lang
                ),
            }
            error_msg = local_errors.get(result.error, result.error)
            return self._build_error_response(session_id, error_msg, elapsed, lang, diagnostic_topic="deep_analysis", task=task, user_id=user_id)
        if not result.answer.strip():
            # Empty answer without an error flag (e.g. the model burned every
            # step on failed tool calls) — surface a real error instead of
            # saving a blank assistant message.
            return self._build_error_response(
                session_id,
                self.app.modules["base"]._("No response from reasoning model", lang),
                elapsed,
                lang,
                diagnostic_topic="deep_analysis",
                task=task,
                user_id=user_id,
            )

        subtask_result = self._subtask_envelope(
            task,
            session_id,
            result.answer,
            None,
            {},
            meta=self._subtask_model_meta(self._get_model_name("reasoning") or "reasoning", "rlm", with_usage=True),
        )
        if subtask_result is not None:
            return {**subtask_result, "rlm_steps": result.steps}
        return self._save_and_respond(
            session_id,
            result.answer,
            self._get_model_name("reasoning") or "reasoning",
            elapsed,
            extra={"model_type": "rlm", "rlm_trace_task_id": task["id"], "rlm_steps": result.steps},
            user_id=user_id,
        )

    def _process_image_gen_request(self, task: dict[str, Any]) -> dict[str, Any]:
        """Handle an image generation task from the slow queue."""
        request_data = task.get("data", {})
        query = request_data.get("text", "")
        session_id = task["session_id"]
        user_id = task["user_id"]
        lang = task.get("lang", "ru")
        response_style = request_data.get("response_style", "neutral")
        return self._process_image_gen_task(
            query, session_id, user_id, lang, response_style, task=task, images=request_data.get("images")
        )

    def _collect_reference_examples(self, images: list[str] | None, lang: str) -> list[str]:
        """Describe each attached reference image («draw something similar») and
        append its real aspect ratio so the SD prompt can match the example format."""
        sections: list[str] = []
        if not images:
            return sections
        multimodal = self.app.modules.get("multimodal")
        if not multimodal or not multimodal.available:
            return sections
        results = multimodal.describe_images_for_context(images, lang)
        for idx, (data, description, error) in enumerate(results, 1):
            if not description or error:
                continue
            section = f"{idx}. {description}"
            aspect = self._image_aspect_line(data, lang)
            if aspect:
                section += f"\n{aspect}"
            sections.append(section)
        return sections

    def _image_aspect_line(self, image_data: str, lang: str) -> str:
        """Localized real-size line for a reference image, e.g.
        The size hint (e.g. "Format: 768x1024 (portrait)"). Empty string when the size is unknown."""
        dimensions = get_image_dimensions(image_data)
        if not dimensions:
            return ""
        width, height = dimensions
        try:
            with force_locale(lang):
                from flask_babel import gettext as _

                if width > height:
                    orientation = _("horizontal")
                elif width < height:
                    orientation = _("vertical")
                else:
                    orientation = _("square")
                pattern: str = _("Aspect ratio: {width}×{height} ({orientation})")
            return pattern.format(width=width, height=height, orientation=orientation)
        except RuntimeError:
            return f"{width}×{height}"

    @staticmethod
    def _user_name_for_task(task: dict[str, Any] | None) -> str:
        """The account's own name for a web chat turn; empty for API callers.

        A service account (a voice column, an integration) speaks for itself, so
        an API request never introduces it by the account's name.
        """
        from app.userdb import get_display_name

        task = task or {}
        data = task.get("data") or {}
        if data.get("api_request"):
            return ""
        login = task.get("user_id") or ""
        return get_display_name(login) if login else ""

    def _process_reasoning_request(self, task: dict[str, Any]) -> dict[str, Any]:
        """Handle a reasoning task from the slow queue.

        Ensures VRAM is sufficient before loading the reasoning model
        (~10 GiB for gpt-oss-20b). Unloads chat and waits for SD/Video
        to free VRAM if needed. Passes RAG context to the reasoning model.
        """
        request_data = task.get("data", {})
        query = request_data.get("text", "")
        session_id = task["session_id"]
        user_id = task["user_id"]
        lang = task.get("lang", "ru")
        response_style = request_data.get("response_style", "neutral")

        # The usage account (with the router-accumulated bias carried in
        # request_data) is opened in _process_request; generation below
        # accumulates into the same bill and reports the full duration.

        # Pre-operation monitoring
        self._log_gpu_state_before_op("reasoning", 12000)

        if not self._reasoning_model_is_resident():
            self._publish_stream_event(task, "task_progress", {"stage": self._model_load_stage()})

        # Use pre-computed RAG context from fast worker, or search fresh
        rag_context = request_data.get("rag_context", "")
        # A pre-computed context carries its section in the task data; a context
        # built here reads it from the search that just ran.
        graph_section = request_data.get("graph_section", "")
        rag_source = request_data.get("rag_source", "")
        skip_rag = request_data.get("skip_rag", False)
        if rag_context:
            self.app.logger.info(f"Using pre-computed RAG context: {len(rag_context)} chars from fast worker")
        elif skip_rag:
            self.app.logger.info("RAG already attempted on fast worker (no relevant docs) — skipping retry")
        else:
            # No pre-computed context — try RAG answer directly (covers non-requeue paths)
            rag_start = time.time()
            self._publish_stream_event(task, "task_progress", {"stage": "searching_documents"})
            rag_answer, rag_model = self._try_rag_answer(
                query, session_id, user_id, lang, strict=True, response_style=response_style
            )
            rag_time = round(time.time() - rag_start, 1)
            if rag_answer is not None:
                if self._is_llm_error_string(rag_answer):
                    return self._build_error_response(session_id, rag_answer, rag_time, lang, diagnostic_topic="document_search", task=task, user_id=user_id)
                model_name = rag_model.replace(".gguf", "") if rag_model else ""
                model_used = model_name + " (RAG)" if model_name else "unknown (RAG)"
                self.app.logger.info(f"RAG answered in reasoning request: {query[:50]}...")
                return self._save_and_respond(
                    session_id,
                    rag_answer,
                    model_used,
                    rag_time,
                    extra={"model_type": "reasoning"},
                    response_style=response_style,
                    user_id=user_id,
                )

            # No RAG answer — search raw chunks for reasoning model context
            rag = self.app.modules.get("rag")
            if rag and rag.available:
                try:
                    self._publish_stream_event(task, "task_progress", {"stage": "searching_documents"})
                    chunks, scores = rag.search(
                        user_id,
                        query,
                        file_coverage=True,
                        doc_ids=self._rag_scope(request_data),
                        lang=lang,
                    )
                    graph_section = getattr(rag, "last_graph_section", "") or ""
                    if task and chunks:
                        self._publish_stream_event(
                            task, "task_progress", {"stage": "searching_documents", "chunks": len(chunks)}
                        )
                    if chunks:
                        from flask_babel import gettext as _

                        with force_locale(lang):
                            source_label = _("Source")
                        rag_context = format_rag_context(chunks, source_label)
                        rag_source = "rag"
                        self.app.logger.info(
                            f"RAG raw context: {len(chunks)} chunks, {len(rag_context)} chars passed to reasoning model"
                        )
                except Exception as e:
                    self.app.logger.debug(f"RAG raw context collection failed: {e}")

        # Ensure VRAM before loading reasoning model (with improved checks)
        vram_ok = False
        try:
            from app.resource_manager import get_resource_manager

            rm = get_resource_manager()
            if rm:
                vram_ok = rm.ensure_vram_for_reasoning()
        except Exception as e:
            self.logger.error(f"VRAM check for reasoning failed: {e}")

        if not vram_ok:
            error_msg = self._gpu_refusal_message(
                lang, "Reasoning model unavailable: GPU memory check failed. Try again."
            )
            return self._build_error_response(session_id, error_msg, 0, lang, diagnostic_topic="models", task=task, user_id=user_id)

        current_time_str = get_current_time_in_timezone(self.app)
        stream_start = time.time()
        full_response = ""

        def _on_generation_started(phase: str) -> None:
            # Fired by the LLM backend once the model is loaded and SSE headers
            # are back: the reasoning model now spends a long silent stretch on
            # reasoning_content (no content tokens), so switch the status label
            # from "Loading reasoning model..." to "Thinking...".
            if phase == "generating" and task:
                self._publish_stream_event(task, "task_progress", {"stage": "reasoning_thinking"})

        for attempt in range(2):
            full_response = ""
            error_detected = False
            for token in self.app.modules["base"].generate_reasoning_response_stream(
                query,
                current_time_str,
                lang=lang,
                session_id=session_id,
                response_style=response_style,
                user_id=user_id,
                rag_context=rag_context,
                rag_source=rag_source,
                graph_section=graph_section,
                # Attempt 0 already loaded the model (and VRAM is confirmed);
                # skip the unload/reload on the retry to avoid ~20s dead time.
                ensure_vram=(attempt == 0),
                status_callback=_on_generation_started,
                user_name=self._user_name_for_task(task),
                on_prompt_ready=lambda tokens: self._publish_stream_event(
                    task, "context_usage", {"tokens": tokens}
                ),
            ):
                full_response += token
                if not error_detected:
                    if self._is_llm_error_string(full_response):
                        error_detected = True
                    else:
                        self._publish_stream_token(task, token)
                if self._is_task_cancelled(task["id"]):
                    break
            reasoning_time = round(time.time() - stream_start, 1)
            full_response = self._strip_thinking_tags(full_response)
            full_response = self._strip_generic_reasoning(full_response)
            # Safety net: cut any textual repetition loop the streaming detector
            # might have missed (e.g. non-streaming path or edge cases).
            if len(full_response) > 100:
                stripped = strip_repetition_loop(full_response)
                if stripped != full_response:
                    self.app.logger.warning(
                        f"Reasoning response loop detected post-stream: "
                        f"{len(full_response)} chars truncated to {len(stripped)}"
                    )
                    full_response = stripped
            if (
                attempt == 0
                and not self._is_task_cancelled(task["id"])
                and self._is_llm_error_string(full_response)
                and (
                    "502" in full_response
                    or "HTTP error" in full_response
                    or "Ошибка HTTP" in full_response
                    or "model unloaded" in full_response
                    or "была выгружен" in full_response
                    or "shutting down" in full_response
                    or "перезагружает" in full_response
                )
            ):
                self.app.logger.warning(
                    f"Reasoning backend HTTP failure on attempt {attempt + 1}, retrying once: {full_response[:200]}"
                )
                continue
            if full_response.strip():
                break
            if attempt == 0 and not self._is_task_cancelled(task["id"]):
                self.app.logger.warning(f"Reasoning model returned empty output (attempt {attempt + 1}), retrying once")
            else:
                return self._build_error_response(
                    session_id,
                    self.app.modules["base"]._("No response from reasoning model", lang),
                    reasoning_time,
                    lang,
                    diagnostic_topic="models",
                    task=task,
                    user_id=user_id,
                )
        if self._is_llm_error_string(full_response):
            return self._build_error_response(session_id, full_response, reasoning_time, lang, diagnostic_topic="models", task=task, user_id=user_id)

        result = self._save_and_respond(
            session_id,
            full_response,
            self._get_model_name("reasoning") or "reasoning",
            reasoning_time,
            extra={"model_type": "reasoning"},
            response_style=response_style,
            user_id=user_id,
        )

        # Memory extraction runs on the background queue, idle only: the resident
        # model does the reasoning, so the old regex thread is retired.
        if full_response.strip() and len(full_response) > 20 and not (task.get("data") or {}).get("skip_memory_extract"):
            self.add_memory_extract_task(user_id, session_id, query, full_response[:3000], lang)

        # The multimodal model is restored by _cleanup_vram_after_task() once the
        # task leaves the worker. Doing it here held the slow-worker slot for the
        # whole reload (5-10 s) after the answer had already been delivered.
        return result

    def _process_video_request(self, task: dict[str, Any]) -> dict[str, Any]:
        """Handle a video task from the slow queue.
        Dispatches to text-to-video or image+text-to-video based on task data.
        """
        request_data = task.get("data", {})
        query = request_data.get("text", "")
        session_id = task["session_id"]
        user_id = task["user_id"]
        lang = task.get("lang", "ru")
        response_style = request_data.get("response_style", "neutral")

        self._publish_stream_event(task, "task_progress", {"stage": "preparing_gpu"})

        file_data = request_data.get("file_data")
        if file_data:
            return self._process_video_gen_task_from_image(
                query, file_data, session_id, user_id, lang, response_style, task=task
            )
        return self._process_video_gen_task(
            query,
            session_id,
            user_id,
            lang,
            response_style,
            task=task,
            generation_options=request_data,
        )

    def _process_media_mux_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Combine an attached clip or still image with an attached audio file.

        Pure ffmpeg: no GPU lock, no model, so the task is answered in seconds and
        never waits behind a render.
        """
        from pathlib import Path

        from app.config import setting
        from app.media_mux import MediaMuxError, mux_still, mux_video_audio

        data = task.get("data") or {}
        session_id = task["session_id"]
        lang = task.get("lang", "ru")
        base = self.app.modules["base"]
        upload_root = Path(self.app.config["UPLOAD_FOLDER"])
        visual = Path(str(data.get("visual_path") or ""))
        audio = Path(str(data.get("soundtrack_path") or ""))
        visual = visual if visual.is_absolute() else upload_root / visual
        audio = audio if audio.is_absolute() else upload_root / audio
        kind = str(data.get("kind") or "still")

        if not visual or not audio:
            return self._build_error_response(
                session_id, base._("The attached files could not be read", lang=lang), 0, lang,
                task=task,
                user_id=task.get("user_id"),
            )

        out_dir = Path(self.app.config["UPLOAD_FOLDER"]) / session_id
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"mux_{uuid.uuid4().hex}.mp4"
        self._publish_stream_event(task, "task_progress", {"stage": "generating_video"})

        timeout_s = int(setting("MEDIA_MUX_TIMEOUT_S", 300))
        try:
            if kind == "still":
                result = mux_still(
                    str(visual),
                    str(audio),
                    out_path,
                    max_seconds=int(setting("MEDIA_STILL_MAX_SECONDS", 300)),
                    timeout_s=timeout_s,
                )
            else:
                result = mux_video_audio(str(visual), str(audio), out_path, timeout_s=timeout_s)
        except MediaMuxError as exc:
            self.logger.warning(f"Media mux failed ({exc.code}): {exc.detail}")
            return self._build_error_response(
                session_id, base._("Could not combine the video and the audio", lang=lang), 0, lang,
                diagnostic_topic="video",
                task=task,
                user_id=task.get("user_id"),
            )

        prefix = "🎬 " + base._("Video with the attached audio", lang=lang)
        if result.get("truncated"):
            prefix += " " + base._(
                "The audio is longer than {seconds} seconds; the video is cut to that length.",
                lang=lang,
            ).format(seconds=int(setting("MEDIA_STILL_MAX_SECONDS", 300)))
        message_text = json.dumps({"prefix": prefix + " ", "text": ""}, ensure_ascii=False)
        file_path = os.path.relpath(str(out_path), self.app.config["UPLOAD_FOLDER"])
        # The display name is what the person sees and downloads; the stored file
        # keeps its UUID so two messages cannot collide.
        from datetime import datetime

        display_name = f"clip-audio-{datetime.now():%Y-%m-%d_%H-%M-%S}.mp4"
        return self._save_and_respond(
            session_id,
            message_text,
            "ffmpeg",
            {"mm_time": 0, "gen_time": result.get("seconds", 0)},
            file_data=None,
            file_type="video/mp4",
            file_name=display_name,
            file_path=file_path,
            extra={
                "model_type": "video",
                "file_path": file_path,
                "file_name": display_name,
                "file_size": os.path.getsize(out_path),
                "file_type": "video/mp4",
                "metadata": {"kind": kind, "seconds": result.get("seconds"), "reencoded": result.get("reencoded")},
            },
        )

    def _process_music_request(self, task: dict[str, Any]) -> dict[str, Any]:
        """Handle a music task from the slow queue."""
        data = task.get("data", {})
        return self._process_music_gen_task(
            data.get("text", ""),
            data.get("lyrics", ""),
            int(data.get("duration") or 0),
            task["session_id"],
            task["user_id"],
            task.get("lang", "ru"),
            data.get("response_style", "neutral"),
            task=task,
            style=data.get("prompt") or "",
        )

    def _music_take_coverage(
        self, take: dict[str, Any], lyrics: str, lang: str
    ) -> tuple[float, list[tuple[str, float]]]:
        """Word recall and per-section recall of one rendered take.

        The absolute number is low even for a good take — transcription of singing
        is weak — but the same measure is applied to every take, so comparison and
        the warning threshold hold. Any failure scores zero instead of dropping the
        take.
        """
        import base64
        import mimetypes
        from pathlib import Path

        from app.music_takes import lyric_recall, section_recall

        audio = self.app.modules.get("audio")
        if audio is None:
            return 0.0, []
        path = str(take.get("path") or "")
        try:
            raw = Path(path).read_bytes()
        except OSError:
            return 0.0, []
        mime = mimetypes.guess_type(path)[0] or "audio/wav"
        try:
            text = audio.transcribe(base64.b64encode(raw).decode("ascii"), mime, Path(path).name, lang=lang)
        except Exception as exc:  # noqa: BLE001 - a scoring failure must not lose the song
            self.app.logger.warning(f"music: cannot score a take: {exc}")
            return 0.0, []
        transcript = str(text or "")
        return lyric_recall(lyrics, transcript), section_recall(lyrics, transcript)

    def _music_take_recall(self, take: dict[str, Any], lyrics: str, lang: str) -> float:
        return self._music_take_coverage(take, lyrics, lang)[0]

    def _process_music_gen_task(
        self,
        query: str,
        lyrics: str,
        duration: int,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
        task: dict[str, Any] | None = None,
        style: str = "",
    ) -> dict[str, Any]:
        """Render one song with the ACE-Step sidecar and answer with the file."""
        from pathlib import Path

        from modules.music import MusicError

        base = self.app.modules["base"]
        module = self.app.modules.get("music")
        if module is None:
            return self._build_error_response(
                session_id, base._("Music generation module unavailable", lang=lang), 0, lang,
                diagnostic_topic="music",
                task=task,
                user_id=user_id,
            )

        self._publish_stream_event(task, "task_progress", {"stage": "preparing_gpu"})
        from app.vram_estimate import music_vram_mb

        needed = music_vram_mb(duration or module.default_duration_s)
        # Not `ensure_vram_for`: it returns as soon as the free-VRAM number looks
        # big enough, and a background chat preload can take the card in that
        # window. `_wait_for_vram` also waits for llama-swap `/running` to be
        # empty, so /v1/init cannot race a returning 13 GB chat model.
        # Measured 2026-12-02: init OOMed with 34 MiB free and the answer was
        # "Music generation failed".
        if not self._wait_for_vram(needed, timeout=180):
            return self._build_error_response(
                session_id, base._("GPU memory unavailable. Try again in a moment.", lang=lang), 0, lang,
                diagnostic_topic="music",
                task=task,
                user_id=user_id,
            )

        seed: int | None = None
        raw_seed = (task.get("data") or {}).get("seed") if task else None
        if raw_seed is not None and str(raw_seed).strip() != "":
            try:
                seed = int(str(raw_seed))
            except ValueError:
                seed = None

        from app.config import setting
        from app.music_takes import pick_better

        started = time.time()

        def _render(take_seed: int | None) -> dict[str, Any]:
            # Attachments live in <upload>/<session>/<file>: the /api/files
            # route resolves ownership from exactly two path parts. A
            # music/<user>/<file> path made the player and the download fail.
            rendered: dict[str, Any] = module.generate(
                style or query,
                lyrics,
                seed=take_seed,
                duration_s=duration or None,
                language="en" if lang == "en" else "ru",
                out_dir=Path(self.app.config["UPLOAD_FOLDER"]) / session_id,
            )
            return rendered

        take_extra: dict[str, Any] = {}
        # Two takes and a choice need something to choose by: lyrics to score and
        # a CPU Whisper to score them with. Without either, one take is rendered.
        takes = int(setting("MUSIC_TAKES", 1) or 1)
        choose = takes >= 2 and bool(lyrics.strip()) and not self.app.config.get("WHISPER_GPU")
        try:
            self._publish_stream_event(task, "task_progress", {"stage": "generating_music"})
            result = _render(seed)
            if choose:
                second = None
                try:
                    second_seed = seed if seed is not None else result.get("seed")
                    second_seed = int(second_seed) + 1 if second_seed is not None else None
                    second = _render(second_seed)
                except (MusicError, TypeError, ValueError):
                    second = None
                if second is not None:
                    self._publish_stream_event(task, "task_progress", {"stage": "checking_takes"})
                    first_recall, first_sections = self._music_take_coverage(result, lyrics, lang)
                    second_recall, second_sections = self._music_take_coverage(second, lyrics, lang)
                    keep_second = pick_better(first_recall, second_recall) == 1
                    if keep_second:
                        result = second
                    with contextlib.suppress(OSError):
                        os.remove((result if keep_second else second)["path"])
                    take_extra = {
                        "takes": 2,
                        "recall": max(first_recall, second_recall),
                        "sections": second_sections if keep_second else first_sections,
                    }
                    self.app.logger.info(
                        f"music: two takes scored {first_recall} and {second_recall}, kept "
                        f"{'second' if keep_second else 'first'}"
                    )
        except MusicError:
            return self._build_error_response(
                session_id, base._("Music generation failed", lang=lang), time.time() - started, lang,
                diagnostic_topic="music",
                task=task,
                user_id=user_id,
            )
        # The sidecar keeps ~5.5 GB and has no unload endpoint, so the card is
        # reclaimed by restarting it. That used to happen here, in a finally,
        # and made the answer wait 9.2 s (measured 2026-12-01: 3.2 s command +
        # 6.0 s process). `_cleanup_vram_after_task()` runs right after this
        # task — `_get_model_for_task("music_gen")` is "multimodal" — and its
        # background preload calls `ensure_vram_for()`, which restarts the
        # sidecar in its full-unload branch (resource_manager.py). The song
        # therefore returns immediately and the card is reclaimed behind it.

        file_path = os.path.relpath(result["path"], self.app.config["UPLOAD_FOLDER"])
        # The row file keeps its UUID; the name in the chat and the download link
        # must not show it (measured 2026-12-02: the player offered <uuid>.mp3).
        from datetime import datetime as _datetime

        extension = os.path.splitext(result["path"])[1].lstrip(".") or module.audio_format
        file_name = f"music-{_datetime.now():%Y-%m-%d_%H-%M-%S}.{extension}"
        import mimetypes as _mimetypes

        music_type = _mimetypes.guess_type(file_name)[0] or "audio/wav"
        elapsed = round(time.time() - started, 1)
        template = base._("Music generated from request: {query}", lang=lang)
        prefix = "🎵 " + template.replace("{query}", "")
        # The chosen take is scored even when only one was rendered: measured
        # 2026-12-04, the same configuration produced 0.04 and 0.50 recall, and a
        # song the model did not really sing must say so instead of arriving as a
        # complete result. Scoring needs the CPU Whisper, as take selection does.
        from app.music_takes import MUSIC_RECALL_WARN
        from modules.music import plain_lyrics

        recall = take_extra.get("recall")
        if recall is None and lyrics.strip() and not self.app.config.get("WHISPER_GPU"):
            recall, sections = self._music_take_coverage(result, lyrics, lang)
            take_extra.update({"recall": recall, "sections": sections})
        notice = ""
        if recall is not None and recall < MUSIC_RECALL_WARN:
            notice = base._(
                "Recognized only {percent} of the lyrics — possibly not every line was sung.",
                lang=lang,
            ).replace("{percent}", f"{round(float(recall) * 100)} %")
            sections = take_extra.get("sections") or []
            if sections:
                label, share = min(sections, key=lambda row: row[1])
                self.app.logger.info(f"music: weakest section {label!r} at {share:.2f}")

        message: dict[str, Any] = {"prefix": prefix, "text": query, "lyrics": plain_lyrics(lyrics)}
        if notice:
            message["notice"] = notice
        # Karaoke companion: the lyric lines timed proportionally across the song.
        # It is a document, so the person can download it, read it and edit it.
        if lyrics.strip():
            from app import documents_write
            from app.music_takes import build_lrc

            lrc_text = build_lrc(lyrics, duration or module.default_duration_s)
            if lrc_text:
                try:
                    lrc_doc = documents_write.write_document_file(
                        user_id, f"{os.path.splitext(file_name)[0]}.lrc", content=lrc_text, fmt="lrc"
                    )
                    message["lrc"] = {"name": lrc_doc.filename, "id": lrc_doc.id}
                except Exception as exc:  # noqa: BLE001 - a missing companion must not lose the song
                    self.app.logger.warning(f"music: timed lyrics not saved: {exc}")
        message_text = json.dumps(message, ensure_ascii=False)
        return self._save_and_respond(
            session_id,
            message_text,
            result.get("model") or "music",
            {"gen_time": elapsed},
            file_data=None,
            file_type=music_type,
            file_name=file_name,
            file_path=file_path,
            extra={
                "task_id": task.get("id") if task else None,
                "file_path": file_path,
                "file_name": file_name,
                "file_size": result.get("bytes"),
                "file_type": music_type,
                "gen_model": result.get("model"),
                "seed": result.get("seed"),
                "requested_seed": seed,
                "model_type": "music",
                **take_extra,
            },
            response_style=response_style,
        )

    def _process_voice_isolate_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Clean the audio attached to a message and answer with the file.

        The sidecar is CPU-only, so this task never takes ``_gpu_lock``; it runs on
        the crawler's lane, which exists for work that must not wait for a model.
        """
        import base64
        from pathlib import Path

        from app.config import setting
        from modules import voice_isolation

        data = task.get("data", {})
        session_id = task["session_id"]
        lang = task.get("lang", "ru")
        base = self.app.modules["base"]
        started = time.time()

        # The stage is what puts the stop button on screen: onTaskProgress shows
        # it for every task_progress event, and the button cancels this task id.
        self._publish_stream_event(task, "task_progress", {"stage": "voice_isolating"})

        if self._is_task_cancelled(str(task.get("id"))):
            return self._build_error_response(session_id, base._("Task cancelled", lang=lang), 0, lang, diagnostic_topic="voice", task=task, user_id=task.get("user_id"))

        raw: bytes | None = None
        relative = str(data.get("file_path") or "")
        if relative:
            try:
                raw = (Path(self.app.config["UPLOAD_FOLDER"]) / relative).read_bytes()
            except OSError as exc:
                self.logger.warning(f"voice_isolate: cannot read the attachment: {exc}")
        if not raw and data.get("file_data"):
            try:
                raw = base64.b64decode(data["file_data"])
            except (TypeError, ValueError):
                raw = None
        if not raw:
            return self._build_error_response(
                session_id,
                base._("There is no audio attached to this message. Attach the recording and ask again.", lang=lang),
                0,
                lang,
                task=task,
                user_id=task.get("user_id"),
            )

        # The sidecar counts minutes; the panel counts seconds.
        cap_seconds = int(setting("VOICE_ISOLATION_ACTION_MAX_SECONDS", 300) or 300)
        max_minutes = max(1, cap_seconds // 60)

        output_format = str(setting("VOICE_ISOLATION_FORMAT", "mp3") or "mp3").strip().lower()
        if output_format not in ("mp3", "wav"):
            output_format = "mp3"
        extension = ".mp3" if output_format == "mp3" else ".wav"
        mime_out = "audio/mpeg" if output_format == "mp3" else "audio/wav"

        # The render chunk decides both the peak and the quality. 0 keeps the
        # checkpoint's own 8 s; a smaller chunk trades quality we have not
        # listened to for card space, so it is an explicit setting.
        chunk_seconds = float(setting("VOICE_ISOLATION_CHUNK_SECONDS", 0) or 0)
        overlap_seconds = float(setting("VOICE_ISOLATION_OVERLAP_SECONDS", 0) or 0)

        def _isolate() -> bytes:
            return voice_isolation.isolate(
                raw,
                str(data.get("file_type") or "application/octet-stream"),
                str(data.get("file_name") or "audio"),
                max_minutes=max_minutes,
                output_format=output_format,
                chunk_seconds=chunk_seconds,
                overlap_seconds=overlap_seconds,
            )

        def _isolate_cancellable() -> bytes | None:
            """Run the sidecar call while polling the cancel flag; None = cancelled.

            The call itself is one blocking HTTP request, so it runs in a helper
            thread and the flag is checked every second. On cancel the sidecar is
            told to kill its child, which ends the request and the thread.
            """
            outcome: dict[str, Any] = {}

            def _work() -> None:
                try:
                    outcome["data"] = _isolate()
                except BaseException as exc:  # noqa: BLE001 - re-raised below
                    outcome["error"] = exc

            worker = threading.Thread(target=_work, daemon=True)
            worker.start()
            while worker.is_alive():
                if self._is_task_cancelled(str(task.get("id"))):
                    voice_isolation.cancel()
                    worker.join(timeout=30)
                    return None
                worker.join(timeout=1.0)
            error = outcome.get("error")
            if error is not None:
                raise error
            return outcome.get("data")

        try:
            if voice_isolation.device() == "cuda":
                # The card usually holds the chat model: evict it under the
                # global lock so the sidecar cannot collide with a model load,
                # and let the post-task warm-up bring the model back.
                with self._gpu_lock:
                    from app.resource_manager import get_resource_manager
                    from app.vram_estimate import voice_isolation_vram_mb

                    configured = int(setting("VOICE_ISOLATION_VRAM_MB", 0) or 0)
                    # The measured table follows the chunk; an explicit panel value
                    # still wins, for a card whose peak differs from the reference.
                    needed = configured or voice_isolation_vram_mb(chunk_seconds)
                    # A previous isolation may still hold the card; ask the
                    # sidecar and end its child before the gate decides anything
                    # (measured 2026-12-04: the child was invisible to the gate).
                    get_resource_manager().release_voice_isolation_vram(needed)
                    if not get_resource_manager().ensure_vram_for(
                        "voice_isolation", needed_mb=needed, timeout=180
                    ):
                        return self._build_error_response(
                            session_id,
                            base._("GPU memory unavailable. Try again in a moment.", lang=lang),
                            time.time() - started,
                            lang,
                            diagnostic_topic="voice",
                            task=task,
                            user_id=task.get("user_id"),
                        )
                    cleaned = _isolate_cancellable()
            else:
                cleaned = _isolate_cancellable()
            if cleaned is None:
                return self._build_error_response(
                    session_id, base._("Task cancelled", lang=lang), time.time() - started, lang,
                    diagnostic_topic="voice",
                    task=task,
                    user_id=task.get("user_id"),
                )
        except voice_isolation.IsolationTooLongError:
            return self._build_error_response(
                session_id,
                base._(
                    "The recording is longer than {minutes} minutes; attach a shorter one.", lang=lang
                ).format(minutes=max_minutes),
                time.time() - started,
                lang,
                task=task,
                user_id=task.get("user_id"),
            )
        except voice_isolation.IsolationError as exc:
            self.logger.warning(f"voice_isolate: {exc}")
            return self._build_error_response(
                session_id,
                base._("The voice could not be isolated from this recording.", lang=lang),
                time.time() - started,
                lang,
                diagnostic_topic="voice",
                task=task,
                user_id=task.get("user_id"),
            )

        finally:
            # The isolated child can leave its CUDA context behind; on a 16 GB
            # card the 14.5 GB default model cannot load until it is gone.
            try:
                get_resource_manager().release_voice_isolation_vram()
            except Exception as exc:  # noqa: BLE001 - cleanup must not fail the task
                self.logger.debug(f"voice_isolate: VRAM release failed: {exc}")

        elapsed = round(time.time() - started, 1)
        file_name = f"{uuid.uuid4().hex}{extension}"
        directory = Path(self.app.config["UPLOAD_FOLDER"]) / session_id
        try:
            directory.mkdir(parents=True, exist_ok=True)
            (directory / file_name).write_bytes(cleaned)
        except OSError as exc:
            self.logger.error(f"voice_isolate: cannot write the cleaned file: {exc}")
            return self._build_error_response(
                session_id,
                base._("The voice could not be isolated from this recording.", lang=lang),
                elapsed,
                lang,
                diagnostic_topic="voice",
                task=task,
                user_id=task.get("user_id"),
            )

        relative_out = os.path.join(session_id, file_name)
        message_text = json.dumps(
            {
                "prefix": "🎧 " + base._("Voice isolated from the recording on request", lang=lang) + ": ",
                "text": str(data.get("display_text") or data.get("text") or ""),
            },
            ensure_ascii=False,
        )
        return self._save_and_respond(
            session_id,
            message_text,
            "voice-isolation",
            {"gen_time": elapsed},
            file_type=mime_out,
            file_name=file_name,
            file_path=relative_out,
            # The sentence is fixed, so a style emoji would claim a style the
            # text does not follow.
            response_style="",
            extra={
                "task_id": task.get("id"),
                "file_path": relative_out,
                "file_name": file_name,
                "file_size": len(cleaned),
                "file_type": mime_out,
                "model_type": "whisper",
            },
        )

    def _process_video_understand_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Answer a question about an attached clip with the WeMM-Video sidecar.

        On a CUDA host the worker already holds ``_gpu_lock`` (the task's model is
        ``wemm_video``), so this method only asks the gate for the measured budget
        and never re-acquires the lock.
        """
        from pathlib import Path

        from app import media_probe
        from app.config import setting
        from modules import wemm

        data = task.get("data", {})
        session_id = task["session_id"]
        lang = task.get("lang", "ru")
        base = self.app.modules["base"]
        started = time.time()

        self._publish_stream_event(task, "task_progress", {"stage": "watching_video"})
        if self._is_task_cancelled(str(task.get("id"))):
            return self._build_error_response(session_id, base._("Task cancelled", lang=lang), 0, lang, diagnostic_topic="video_understanding", task=task, user_id=task.get("user_id"))

        relative = str(data.get("video_path") or "")
        path = Path(self.app.config["UPLOAD_FOLDER"]) / relative if relative else None
        if not path or not path.is_file():
            return self._build_error_response(
                session_id, base._("The attached video could not be read.", lang=lang), 0, lang,
                task=task,
                user_id=task.get("user_id"),
            )

        cap = int(setting("WEMM_VIDEO_MAX_SECONDS", 120) or 120)
        duration = media_probe.video_duration_seconds(str(path))
        if duration is not None and duration > cap:
            return self._build_error_response(
                session_id,
                base._(
                    "The video is longer than {seconds} seconds; attach a shorter clip.", lang=lang
                ).format(seconds=cap),
                0,
                lang,
                task=task,
                user_id=task.get("user_id"),
            )

        needed = int(setting("WEMM_VIDEO_VRAM_MB", 7200) or 0)
        if needed and self._wemm_needs_gpu():
            try:
                from app.resource_manager import get_resource_manager

                if not get_resource_manager().ensure_vram_for("wemm_video", needed_mb=needed, timeout=180):
                    return self._build_error_response(
                        session_id,
                        base._("GPU memory unavailable. Try again in a moment.", lang=lang),
                        time.time() - started,
                        lang,
                        diagnostic_topic="video_understanding",
                        task=task,
                        user_id=task.get("user_id"),
                    )
            except Exception as exc:  # noqa: BLE001 - the sidecar's own failure is clearer
                self.logger.debug(f"video_understand: VRAM gate: {exc}")

        question = str(data.get("text") or "").strip()
        if not question:
            question = base._(
                "Describe what happens in the video and summarize the speech.", lang=lang
            )
        language_name = {"ru": "Russian", "en": "English"}.get(lang, "the user's language")
        prompt = f"{question}\n\nAnswer in {language_name}."
        plan = wemm.remember_plan(
            duration,
            fps=setting("WEMM_VIDEO_FPS", 1) or 1,
            max_frames=setting("WEMM_VIDEO_MAX_FRAMES", 32) or 32,
        )

        outcome: dict[str, Any] = {}

        def _work() -> None:
            try:
                outcome["result"] = wemm.understand(
                    str(path),
                    prompt,
                    fps=plan["fps"],
                    max_frames=plan["max_frames"],
                )
            except BaseException as exc:  # noqa: BLE001 - re-raised as a localized answer
                outcome["error"] = exc

        worker = threading.Thread(target=_work, daemon=True)
        worker.start()
        while worker.is_alive():
            if self._is_task_cancelled(str(task.get("id"))):
                wemm.cancel()
                worker.join(timeout=30)
                return self._build_error_response(
                    session_id, base._("Task cancelled", lang=lang), time.time() - started, lang,
                    diagnostic_topic="video_understanding",
                    task=task,
                    user_id=task.get("user_id"),
                )
            worker.join(timeout=1.0)

        error = outcome.get("error")
        if isinstance(error, wemm.WemmError):
            sentences = {
                "too_large": "The video is too large to analyse.",
                "busy": "Video analysis is busy; try again in a moment.",
                "empty": "The video analysis returned nothing.",
                "cancelled": "Task cancelled.",
                "failed": "The video could not be analysed.",
            }
            sentence = sentences.get(error.code, "Video analysis is not available right now.")
            return self._build_error_response(
                session_id, base._(sentence, lang=lang), time.time() - started, lang,
                diagnostic_topic="video_understanding",
                task=task,
                user_id=task.get("user_id"),
            )
        if error is not None:
            self.logger.warning(f"video_understand: {error}")
            return self._build_error_response(
                session_id,
                base._("The video could not be analysed.", lang=lang),
                time.time() - started,
                lang,
                diagnostic_topic="video_understanding",
                task=task,
                user_id=task.get("user_id"),
            )

        result = outcome.get("result") or {}
        raw_text = str(result.get("text") or "").strip()

        # Second pass: WeMM's own text is an observation in the model's
        # language; the chat model answers the user's question in the user's
        # language from it. Keep the raw observation as the fallback when the
        # chat model is unavailable.
        answer_text = raw_text
        second_messages = [
            {
                "role": "system",
                "content": (
                    "You answer questions about a video from its analysis. Use only the "
                    "provided analysis; do not invent details and do not mention internal models."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Video analysis:\n{raw_text}\n\n"
                    f"Question: {question}\n\n"
                    f"Answer in {language_name}."
                ),
            },
        ]
        try:
            reply = base.llamacpp.chat(second_messages, model_type="multimodal", lang=lang, temperature=0.2)
            if isinstance(reply, str) and reply.strip() and not self._is_llm_error_string(reply):
                answer_text = reply.strip()
        except Exception as exc:  # noqa: BLE001 - the observation is still a useful answer
            self.logger.warning(f"video_understand: second pass failed: {exc}")

        coverage = plan.get("covered_seconds")
        if duration is not None and coverage is not None and duration > 0:
            covered_s = max(0, min(int(round(duration)), int(round(float(coverage)))))
            total_s = max(1, int(round(float(duration))))
            notice = base._("Covered 0–{covered} s of {total} s.", lang=lang).format(
                covered=covered_s, total=total_s
            )
            answer_text = f"{answer_text}\n\n{notice}" if answer_text else str(notice)

        elapsed = round(time.time() - started, 1)
        return self._save_and_respond(
            session_id,
            answer_text,
            self._get_model_name("multimodal") or "WeMM-Video",
            {"gen_time": elapsed},
            response_style=data.get("response_style") or "neutral",
            extra={
                "task_id": task.get("id"),
                "model_type": "video",
                "video_seconds": result.get("seconds"),
                "video_fps": plan["fps"],
                "video_max_frames": plan["max_frames"],
                "video_covered_seconds": plan["covered_seconds"],
            },
        )

    def _process_video_frames_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Answer a clip from stills and a Whisper transcript, on the resident model.

        The path a host takes when WeMM is absent or does not fit beside the chat
        model. Measured 2026-12-10 on the reference host: 5.4 s against 24.9 s for
        WeMM on the CPU, with equal or better answers on the same seven questions.
        """
        import base64
        import subprocess
        import tempfile
        from pathlib import Path

        from app.config import setting

        data = task.get("data", {})
        session_id = task["session_id"]
        lang = task.get("lang", "ru")
        base = self.app.modules["base"]
        started = time.time()

        self._publish_stream_event(task, "task_progress", {"stage": "watching_video"})
        if self._is_task_cancelled(str(task.get("id"))):
            return self._build_error_response(session_id, base._("Task cancelled", lang=lang), 0, lang, diagnostic_topic="video_understanding", task=task, user_id=task.get("user_id"))

        relative = str(data.get("video_path") or "")
        path = Path(self.app.config["UPLOAD_FOLDER"]) / relative if relative else None
        if not path or not path.is_file():
            return self._build_error_response(
                session_id, base._("The attached video could not be read.", lang=lang), 0, lang,
                task=task,
                user_id=task.get("user_id"),
            )

        # No 120 s ceiling here: that is the WeMM sidecar's limit. The hybrid
        # path takes four stills from anywhere in the clip and gives the audio
        # transcript a 600 s budget, so a ten-minute cartoon is a normal request
        # (measured 2026-12-14: the WeMM cap refused it as a video turn).
        count = max(1, min(8, int(setting("VIDEO_FRAMES_COUNT", 8) or 8)))
        question = str(data.get("text") or "").strip() or base._(
            "Describe what happens in the video and summarize the speech.", lang=lang
        )
        transcript = ""
        frames_b64: list[str] = []
        # Whisper's budget is a timeout, not a length: on a CPU host an hour of
        # audio outlives it and comes back empty. A long clip is transcribed up
        # to VIDEO_TRANSCRIPT_MAX_SECONDS and the prompt says how far it reached.
        transcript_window = max(0, int(setting("VIDEO_TRANSCRIPT_MAX_SECONDS", 900) or 0))
        clip_seconds = 0.0
        try:
            with tempfile.TemporaryDirectory(prefix="video-frames-") as tmp:
                work = Path(tmp)
                frames = _extract_clip_frames(str(path), count, work)
                frames_b64 = [base64.b64encode(frame.read_bytes()).decode() for frame in frames]
                if self._is_task_cancelled(str(task.get("id"))):
                    return self._build_error_response(
                        session_id, base._("Task cancelled", lang=lang), time.time() - started, lang,
                        diagnostic_topic="video_understanding",
                        task=task,
                        user_id=task.get("user_id"),
                    )
                if frames and _clip_has_audio(str(path)):
                    audio = work / "soundtrack.mp3"
                    cut = ["-t", str(transcript_window)] if transcript_window else []
                    made = subprocess.run(
                        ["ffmpeg", "-y", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "64k", *cut,
                         str(audio)],
                        capture_output=True,
                        timeout=180,
                    )
                    module = self.app.modules.get("audio")
                    if made.returncode == 0 and audio.is_file() and module is not None:
                        try:
                            transcript = str(
                                module.transcribe(
                                    base64.b64encode(audio.read_bytes()).decode(),
                                    "audio/mp3",
                                    "soundtrack.mp3",
                                    lang,
                                    # A cartoon can be ten minutes; the 120 s
                                    # default covers a voice note, not a film.
                                    timeout_s=600,
                                )
                                or ""
                            )
                        except Exception as exc:  # noqa: BLE001 - stills alone are a valid answer
                            self.logger.warning(f"video_frames: transcript failed: {exc}")
        except Exception as exc:  # noqa: BLE001 - a broken clip is a localized answer
            self.logger.warning(f"video_frames: {exc}")

        if not frames_b64:
            return self._build_error_response(
                session_id, base._("The video could not be analysed.", lang=lang), time.time() - started, lang,
                diagnostic_topic="video_understanding",
                task=task,
                user_id=task.get("user_id"),
            )

        language_name = {"ru": "Russian", "en": "English"}.get(lang, "the user's language")
        if transcript:
            from app import media_probe

            clip_seconds = media_probe.video_duration_seconds(str(path)) or 0.0
        if transcript and transcript_window and clip_seconds > transcript_window + 5:
            heard = (
                f"Transcript of the clip's first {transcript_window} seconds (the clip is "
                f"{int(clip_seconds)} seconds long): {transcript}"
            )
        elif transcript:
            heard = f"Transcript of the clip's audio (Whisper): {transcript}"
        else:
            heard = "The clip carries no speech to transcribe."
        prompt = (
            f"{question}\n\n{heard}\n\n"
            f"{len(frames_b64)} still frames of the clip follow in chronological order. "
            f"Answer in {language_name}."
        )
        try:
            answer = base.llamacpp.chat_with_images(prompt, frames_b64, model_type="multimodal", lang=lang)
        except Exception as exc:  # noqa: BLE001 - reported as the localized failure below
            self.logger.warning(f"video_frames: model call failed: {exc}")
            answer = ""

        text = str(answer or "").strip()
        if not text or self._is_llm_error_string(text):
            return self._build_error_response(
                session_id,
                text or base._("The video could not be analysed.", lang=lang),
                time.time() - started,
                lang,
                diagnostic_topic="video_understanding",
                task=task,
                user_id=task.get("user_id"),
            )

        elapsed = round(time.time() - started, 1)
        return self._save_and_respond(
            session_id,
            text,
            self._get_model_name("multimodal") or "multimodal",
            {"gen_time": elapsed},
            response_style=data.get("response_style") or "neutral",
            extra={
                "task_id": task.get("id"),
                "model_type": "video",
                "video_frames": len(frames_b64),
            },
        )

    def _process_stem_separate_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Split an attached recording into vocals and accompaniment with Demucs.

        The sidecar runs on the crawler's lane: CPU separation takes about 1.5x the
        recording, and a GPU build is a property of the sidecar rather than of this
        queue, so no GPU lock is taken here.
        """
        import base64
        from pathlib import Path

        from app.config import setting
        from modules import stems

        data = task.get("data", {})
        session_id = task["session_id"]
        lang = task.get("lang", "ru")
        base = self.app.modules["base"]
        started = time.time()

        self._publish_stream_event(task, "task_progress", {"stage": "separating_stems"})
        if self._is_task_cancelled(str(task.get("id"))):
            return self._build_error_response(session_id, base._("Task cancelled", lang=lang), 0, lang, diagnostic_topic="voice", task=task, user_id=task.get("user_id"))

        raw: bytes | None = None
        relative = str(data.get("file_path") or "")
        if relative:
            try:
                raw = (Path(self.app.config["UPLOAD_FOLDER"]) / relative).read_bytes()
            except OSError as exc:
                self.logger.warning(f"stem_separate: cannot read the attachment: {exc}")
        if not raw and data.get("file_data"):
            try:
                raw = base64.b64decode(data["file_data"])
            except (TypeError, ValueError):
                raw = None
        if not raw:
            return self._build_error_response(
                session_id, base._("The attached recording could not be read.", lang=lang), 0, lang,
                task=task,
                user_id=task.get("user_id"),
            )

        try:
            bundle = stems.separate(
                raw,
                str(data.get("file_type") or "application/octet-stream"),
                str(data.get("file_name") or "audio"),
                max_minutes=int(setting("STEM_MAX_MINUTES", 15) or 15),
            )
        except stems.StemError as exc:
            self.logger.warning(f"stem_separate: {exc}")
            return self._build_error_response(
                session_id, base._("Stem separation failed", lang=lang), time.time() - started, lang,
                diagnostic_topic="voice",
                task=task,
                user_id=task.get("user_id"),
            )

        from datetime import datetime as _datetime

        file_name = f"stems-{_datetime.now():%Y-%m-%d_%H-%M-%S}.zip"
        relative_out = os.path.join(session_id, file_name)
        try:
            (Path(self.app.config["UPLOAD_FOLDER"]) / relative_out).write_bytes(bundle)
        except OSError as exc:
            self.logger.error(f"stem_separate: cannot write the archive: {exc}")
            return self._build_error_response(
                session_id, base._("Stem separation failed", lang=lang), time.time() - started, lang,
                diagnostic_topic="voice",
                task=task,
                user_id=task.get("user_id"),
            )

        message_text = json.dumps(
            {
                "prefix": "🎚️ " + base._("Stems separated on request (vocals and accompaniment)", lang=lang) + ": ",
                "text": str(data.get("display_text") or data.get("text") or ""),
            },
            ensure_ascii=False,
        )
        return self._save_and_respond(
            session_id,
            message_text,
            "stem-separator",
            {"gen_time": round(time.time() - started, 1)},
            file_type="application/zip",
            file_name=file_name,
            file_path=relative_out,
            response_style="",
            extra={
                "task_id": task.get("id"),
                "file_path": relative_out,
                "file_name": file_name,
                "file_size": len(bundle),
                "file_type": "application/zip",
                "model_type": "stem-separator",
            },
        )

    def _process_video_gen_task(
        self,
        query: str,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
        task: dict[str, Any] | None = None,
        generation_options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Handle video generation from text (router action_type='video')."""
        if "video" not in self.app.modules:
            return self._build_error_response(
                session_id, self.app.modules["base"]._("Video generation module unavailable", lang=lang), 0, lang,
                diagnostic_topic="video",
                task=task,
                user_id=user_id,
            )

        # Pre-operation monitoring and cleanup
        self._log_gpu_state_before_op("video-gen", 10000)

        # Unload ALL GPU resources before loading multimodal
        self._unload_llamacpp_models()
        self._unload_video_pipeline()

        try:
            # Wait for guaranteed free VRAM with no LLM processes (multimodal model)
            if not self._wait_for_vram(self._get_vram_needed("multimodal")):
                error_msg = self.app.modules["base"]._("GPU memory unavailable. Try again in a moment.", lang=lang)
                return self._build_error_response(session_id, error_msg, 0, lang, diagnostic_topic="video", task=task, user_id=user_id)

            # Final verification that VRAM is usable
            if not self._check_vram_ready(self._get_vram_needed("multimodal")):
                error_msg = self.app.modules["base"]._("GPU memory check failed. Please try again.", lang=lang)
                return self._build_error_response(session_id, error_msg, 0, lang, diagnostic_topic="video", task=task, user_id=user_id)

            mm_start = time.time()
            if task:
                self._publish_stream_event(task, "task_progress", {"stage": "analyzing"})
            # Corrective retry: append the verifier's reason to the video prompt
            # only, never to `query` (the media envelope below echoes it).
            video_prompt = query
            if task is None:
                raise AttributeError(f"{type(task).__name__!r} object has no attribute 'get'")
            data = task.get("data") or {}
            corrective_note = str(data.get("corrective_note") or "").strip()
            if corrective_note:
                from app.llamacpp_client import _tr

                with force_locale(lang):
                    corrective_label = _tr("Fix the stated problem and redo this step.", lang)
                video_prompt = f"{query}\n\n{corrective_note}. {corrective_label}"
            task_context = str(data.get("task_context") or "").strip()
            if task_context:
                video_prompt = f"{video_prompt}\n\nContext so far:\n{task_context}"
            prompt_data, error = self.app.modules["multimodal"].generate_video_params(
                video_prompt, lang=lang, response_style=response_style
            )
            mm_time = round(time.time() - mm_start, 1)
            if error:
                return self._build_error_response(session_id, error, mm_time, lang, diagnostic_topic="video", task=task, user_id=user_id)
            # A second, independent call on the same loaded model: it sees only the
            # user's request, never the visual prompt, and its answer never reaches
            # the video model. Measured: one JSON carrying both halves bled, the
            # visual prompt gained "music playing" and the music prompt described
            # the scene, which makes ACE-Step narrate the clip.
            music_request: dict[str, Any] = {"music": False, "music_prompt": ""}
            if self.app.modules.get("music") is not None:
                music_request = self.app.modules["multimodal"].generate_video_music(video_prompt, lang=lang)
            for option in ("width", "height", "num_frames", "frame_rate", "seed"):
                if generation_options and option in generation_options:
                    prompt_data[option] = generation_options[option]

            if task and self._is_task_cancelled(task["id"]):
                self._publish_stream_event(task, "stream_cancelled")
                return self._build_error_response(
                    session_id, self.app.modules["base"]._("Task cancelled", lang=lang), mm_time, lang,
                    diagnostic_topic="video",
                    task=task,
                    user_id=user_id,
                )

            # CRITICAL: Unload multimodal model AFTER params generated but BEFORE video.
            # generate_video_params() loaded Qwen3VL-8B (~5GB) — must free VRAM
            # before LTX-Video pipeline (~8GB) loads, or total > GPU capacity → OOM.
            self._unload_llamacpp_models()

            # Verify VRAM is truly free for video pipeline — must check BOTH:
            # (a) no LLM models loaded via llama-swap /running
            # (b) sufficient raw VRAM (estimated peak from files/measurements)
            if not self._wait_for_vram_full(video_params=prompt_data):
                error_msg = self.app.modules["base"]._(
                    "GPU memory unavailable after unloading LLM. Try again.", lang=lang
                )
                return self._build_error_response(session_id, error_msg, mm_time, lang, diagnostic_topic="video", task=task, user_id=user_id)

            prompt_data, cpu_error = self._apply_video_limits(task, prompt_data, lang, session_id)
            if cpu_error:
                return self._build_error_response(session_id, cpu_error, 0, lang, diagnostic_topic="video", task=task, user_id=user_id)
            prompt_data = prompt_data or {}

            gen_start = time.time()
            if task:
                self._publish_stream_event(task, "task_progress", {"stage": "generating_video"})
            cancel_stop = self._start_cancel_checker(task["id"]) if task else None
            try:
                video_result = self.app.modules["video"].generate_video(
                    prompt_data,
                    lang=lang,
                    user_id=user_id,
                    session_id=session_id,
                    task_id=task.get("id") if task else None,
                )
            finally:
                if cancel_stop:
                    cancel_stop.set()
            gen_time = round(time.time() - gen_start, 1)

            if task and self._is_task_cancelled(task["id"]):
                self._publish_stream_event(task, "stream_cancelled")
                return self._build_error_response(
                    session_id, self.app.modules["base"]._("Task cancelled", lang=lang), mm_time + gen_time, lang,
                    diagnostic_topic="video",
                    task=task,
                    user_id=user_id,
                )

            if not video_result["success"]:
                err_msg = video_result.get("error", "")
                if "CUDA out of memory" in str(err_msg):
                    err_msg = self.app.modules["base"]._(
                        "Video generation failed: GPU memory exhausted. Please simplify your request.", lang=lang
                    )
                    try:
                        from app.tasks.health_monitor import record_ltx_video_oom

                        record_ltx_video_oom()
                    except Exception:
                        pass
                return self._build_error_response(session_id, err_msg, mm_time + gen_time, lang, diagnostic_topic="video", task=task, user_id=user_id)

            # Record peak VRAM for future estimates
            try:
                from app.resource_manager import get_resource_manager

                rm = get_resource_manager()
                video_module = self.app.modules["video"]
                # Wan runs as a one-shot sd-cli process: by the time the clip is
                # back the VRAM is already released, so a post-hoc reading would
                # store ~0 and poison the LTX measurement.
                if video_module.backend == "ltx":
                    rm.measure_video_vram_peak(video_module.model_type)
            except Exception as e:
                self.logger.debug(f"Video VRAM measurement failed: {e}")

            video_model = self.app.modules["video"].model_type
            template = self.app.modules["base"]._("Video generated from request: {query}", lang=lang)
            prefix = "🎬 " + template.replace("{query}", "")
            message_text = json.dumps({"prefix": prefix, "text": query}, ensure_ascii=False)
            file_path = None
            if video_result.get("video_data"):
                file_path = save_uploaded_file(
                    file_data=video_result["video_data"],
                    filename=video_result["file_name"],
                    session_id=session_id,
                    upload_folder=self.app.config["UPLOAD_FOLDER"],
                    user_id=user_id,
                )

            # A soundtrack is added only when the request named one: the video
            # template sets `music` for "with music" / "with a soundtrack" and
            # leaves it false otherwise.
            file_name = video_result["file_name"]
            file_size = video_result["file_size"]
            attached_soundtrack = str(data.get("soundtrack_path") or "") or None
            soundtrack_meta: dict[str, Any] = {}
            if (music_request.get("music") or attached_soundtrack) and file_path:
                music_start = time.time()
                video_seed = prompt_data.get("seed")
                requested_seed = int(video_seed) if isinstance(video_seed, int) and video_seed >= 0 else None
                mixed_path, music_error = self._add_music_to_clip(
                    file_path,
                    session_id,
                    music_request,
                    lang,
                    task,
                    audio_path=attached_soundtrack,
                    seed=requested_seed,
                    seed_out=soundtrack_meta,
                )
                if mixed_path:
                    # `_add_music_to_clip` answers an absolute path; the row keeps
                    # the relative one and a readable name (measured 2026-12-02:
                    # a relative path reached os.path.getsize and the answer was a
                    # raw FileNotFoundError).
                    from datetime import datetime as _datetime

                    file_path = os.path.relpath(mixed_path, self.app.config["UPLOAD_FOLDER"])
                    file_name = f"clip-audio-{_datetime.now():%Y-%m-%d_%H-%M-%S}.mp4"
                    file_size = os.path.getsize(mixed_path)
                    gen_time = round(gen_time + (time.time() - music_start), 1)
                elif music_error == "cancelled":
                    self._publish_stream_event(task, "stream_cancelled")
                    return self._build_error_response(
                        session_id, self.app.modules["base"]._("Task cancelled", lang=lang), mm_time + gen_time, lang,
                        diagnostic_topic="video",
                        task=task,
                        user_id=user_id,
                    )
                else:
                    self.logger.warning(f"Clip answered without music ({music_error})")
                    note = self.app.modules["base"]._(
                        "The music could not be generated; the clip has no sound.", lang=lang
                    )
                    payload = json.loads(message_text)
                    payload["prefix"] = payload["prefix"] + note + " "
                    message_text = json.dumps(payload, ensure_ascii=False)

            mm_model = self._get_model_name("multimodal") or "unknown"
            extra = {
                "task_id": task.get("id") if task else None,
                "file_path": file_path,
                "file_name": file_name,
                "file_size": file_size,
                "file_type": video_result["file_type"],
                "mm_time": mm_time,
                "gen_time": gen_time,
                "mm_model": mm_model,
                "gen_model": video_model,
                "response_time": {
                    "mm_time": mm_time,
                    "gen_time": gen_time,
                    "mm_model": mm_model,
                    "gen_model": video_model,
                },
                "metadata": video_result.get("metadata", {}),
                "seed": video_result.get("seed"),
                "requested_seed": prompt_data.get("seed"),
                "soundtrack_seed": soundtrack_meta.get("seed"),
            }
            subtask_result = self._subtask_envelope(
                task,
                session_id,
                query,
                file_path,
                video_result,
                meta=self._subtask_model_meta(video_model, "video", with_usage=True),
            )
            if subtask_result is not None:
                return subtask_result
            return self._save_and_respond(
                session_id,
                message_text,
                video_model,
                {"mm_time": mm_time, "gen_time": gen_time},
                file_data=None,
                file_type=video_result["file_type"],
                file_name=file_name,
                file_path=file_path,
                extra={**extra, "model_type": "video"},
                response_style=response_style,
            )
        finally:
            # CRITICAL: Always unload video pipeline and LLM models, even on error.
            # Prevents VRAM leak when generation fails or returns early.
            #
            # The release must happen BEFORE the synchronous preload: the wrapper
            # drops its pipeline after every generation but keeps the worker's
            # torch CUDA context (~3.5-4 GB), and only its worker recycle frees
            # it. Measured 2026-11-29: the preload waited the full 120 s gate
            # timeout against memory only this release could create, and the next
            # chat request sat in the queue behind it. The container restart
            # stays as the fallback for a wrapper that did not release it.
            released = self._unload_video_pipeline()
            self._unload_llamacpp_models()
            if not released:
                from app.resource_manager import get_resource_manager

                get_resource_manager()._force_restart_ltx_video()
            # Reload multimodal model for next interaction
            self._preload_multimodal_sync()

    def _add_music_to_clip(
        self,
        clip_path: str,
        session_id: str,
        music_request: dict[str, Any],
        lang: str,
        task: dict[str, Any] | None = None,
        audio_path: str | None = None,
        seed: int | None = None,
        seed_out: dict[str, Any] | None = None,
    ) -> tuple[str | None, str | None]:
        """Mux a soundtrack under a generated clip.

        Two sources: an audio file attached to the message (`audio_path`) is used
        as is, and no music model or music VRAM is touched; otherwise ACE-Step
        composes a track from `music_request`. The clip keeps its length and the
        soundtrack is looped or cut to it. On any failure the clip is left
        untouched and the answer is the silent clip, never a lost video.
        """
        from pathlib import Path

        from modules.music import MusicError

        upload_root = Path(str(self.app.config["UPLOAD_FOLDER"]))
        clip = Path(clip_path)
        if not clip.is_absolute():
            clip = upload_root / clip
        if not clip.exists():
            return None, "missing"

        clip_seconds = 0.0
        try:
            probe = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1", str(clip),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            clip_seconds = float((probe.stdout or "").strip() or 0)
        except Exception as exc:  # noqa: BLE001 - a missing duration only sizes the mux
            self.logger.debug(f"Clip duration probe failed: {exc}")

        if clip_seconds <= 0:
            # A zero-length clip would make `-t 0` produce an empty file and the
            # original would be deleted; answer the clip as it is.
            self.logger.warning("Clip duration is unknown — skipping the soundtrack")
            return None, "duration"

        if task and self._is_task_cancelled(task["id"]):
            return None, "cancelled"

        song_path: str | None = None
        if audio_path:
            attached = Path(audio_path)
            if not attached.is_absolute():
                attached = upload_root / attached
            song_path = str(attached)
        else:
            module = self.app.modules.get("music")
            if module is None:
                return None, "unavailable"
            # The sidecar refuses anything shorter than 10 s; the mux loops or
            # cuts the result to the clip.
            seconds = max(10, int(clip_seconds) + 1)
            from app.resource_manager import get_resource_manager
            from app.vram_estimate import music_vram_mb

            rm = get_resource_manager()
            self._unload_video_pipeline()
            if not rm.ensure_vram_for("music", needed_mb=music_vram_mb(seconds), timeout=180):
                return None, "vram"
            if task:
                self._publish_stream_event(task, "task_progress", {"stage": "generating_music"})
            try:
                song = module.generate(
                    str(music_request.get("music_prompt") or "cinematic ambient instrumental"),
                    "",
                    seed=seed,
                    duration_s=seconds,
                    language="en",
                    out_dir=clip.parent,
                )
                if seed_out is not None:
                    # The pair is only reproducible when both halves are known:
                    # the clip keeps its seed in the result, the generated
                    # soundtrack keeps its own here.
                    seed_out["seed"] = song.get("seed")
            except MusicError as exc:
                self.logger.warning(f"Clip music failed: {exc}")
                return None, "music"
            song_path = song["path"]

        from app.media_mux import build_clip_music_command

        mixed = clip.with_name(f"{clip.stem}_music.mp4")
        command = build_clip_music_command(clip, song_path, mixed, seconds=clip_seconds)
        try:
            mux = subprocess.run(command, capture_output=True, text=True, timeout=300)
        except Exception as exc:  # noqa: BLE001
            self.logger.warning(f"Clip mux failed: {exc}")
            mux = None
        finally:
            # The attached file belongs to the message; only a generated track is
            # ours to delete.
            if not audio_path:
                with contextlib.suppress(Exception):
                    Path(str(song_path)).unlink(missing_ok=True)

        if mux is None or mux.returncode != 0 or not mixed.exists():
            detail = (mux.stderr or "").strip()[:300] if mux is not None else ""
            self.logger.warning(f"Clip mux failed (rc={getattr(mux, 'returncode', None)}): {detail}")
            mixed.unlink(missing_ok=True)
            return None, "mux"

        with contextlib.suppress(Exception):
            clip.unlink(missing_ok=True)
        # The card goes back now, not on the next chat request. An attached file
        # used no music VRAM in the first place.
        if not audio_path:
            try:
                get_resource_manager().release_music_vram()
            except Exception as exc:  # noqa: BLE001 - never fail an answered clip
                self.logger.debug(f"Music release after mux failed: {exc}")
        # Absolute: the caller opens the file to size it and stores the relative
        # path itself. A relative return tripped os.path.getsize on 2026-12-02.
        return str(mixed), None

    def _process_video_gen_task_from_image(
        self,
        query: str,
        image_data: str,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
        task: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Handle video generation from image + text ([-VIDEO-] marker route)."""
        if "video" not in self.app.modules:
            return self._build_error_response(
                session_id, self.app.modules["base"]._("Video generation module unavailable", lang=lang), 0, lang,
                diagnostic_topic="video",
                task=task,
                user_id=user_id,
            )

        # Pre-operation monitoring and VRAM cleanup
        self._log_gpu_state_before_op("video-gen-from-img", 10000)

        # Unload ALL GPU resources before loading multimodal
        self._unload_llamacpp_models()
        self._unload_video_pipeline()

        try:
            # Wait for guaranteed free VRAM (multimodal model needs ~8GB with KV cache)
            if not self._wait_for_vram(self._get_vram_needed("multimodal")):
                error_msg = self.app.modules["base"]._("GPU memory unavailable. Try again in a moment.", lang=lang)
                return self._build_error_response(session_id, error_msg, 0, lang, diagnostic_topic="video", task=task, user_id=user_id)

            if not self._check_vram_ready(self._get_vram_needed("multimodal")):
                error_msg = self.app.modules["base"]._("GPU memory check failed. Please try again.", lang=lang)
                return self._build_error_response(session_id, error_msg, 0, lang, diagnostic_topic="video", task=task, user_id=user_id)

            mm_start = time.time()
            if task:
                self._publish_stream_event(task, "task_progress", {"stage": "analyzing_image"})
            mm_model = self.app.modules.get("multimodal")
            # Corrective retry: append the verifier's reason to the video prompt
            # only, never to `query` (the media envelope below echoes it).
            video_prompt = query
            if task is None:
                raise AttributeError(f"{type(task).__name__!r} object has no attribute 'get'")
            data = task.get("data") or {}
            corrective_note = str(data.get("corrective_note") or "").strip()
            if corrective_note:
                from app.llamacpp_client import _tr

                with force_locale(lang):
                    corrective_label = _tr("Fix the stated problem and redo this step.", lang)
                video_prompt = f"{query}\n\n{corrective_note}. {corrective_label}"
            task_context = str(data.get("task_context") or "").strip()
            if task_context:
                video_prompt = f"{video_prompt}\n\nContext so far:\n{task_context}"
            prompt_data, error = (
                mm_model.generate_video_params_from_image(
                    video_prompt, image_data, lang=lang, response_style=response_style
                )
                if mm_model
                else (None, self.app.modules["base"]._("Multimodal model unavailable", lang=lang))
            )
            mm_time = round(time.time() - mm_start, 1)
            if error:
                return self._build_error_response(session_id, error, mm_time, lang, diagnostic_topic="video", task=task, user_id=user_id)

            if task and self._is_task_cancelled(task["id"]):
                self._publish_stream_event(task, "stream_cancelled")
                return self._build_error_response(
                    session_id, self.app.modules["base"]._("Task cancelled", lang=lang), mm_time, lang,
                    diagnostic_topic="video",
                    task=task,
                    user_id=user_id,
                )

            # CRITICAL: Unload multimodal model AFTER params generated but BEFORE video.
            # generate_video_params_from_image() loaded Qwen3VL-8B (~5GB) — must free VRAM
            # before LTX-Video pipeline (~8GB) loads, or total > GPU capacity → OOM.
            self._unload_llamacpp_models()

            if not self._wait_for_vram_full(video_params=prompt_data):
                error_msg = self.app.modules["base"]._(
                    "GPU memory unavailable after unloading LLM. Try again.", lang=lang
                )
                return self._build_error_response(session_id, error_msg, mm_time, lang, diagnostic_topic="video", task=task, user_id=user_id)

            # Resize the source image up-front so the resize notice reaches the
            # user BEFORE the memory-degradation decision below.
            if image_data:
                from modules.video import (
                    MAX_VIDEO_SOURCE_SIZE,
                    WAN_MAX_VIDEO_SOURCE_SIZE,
                    resize_video_source_image,
                )

                video_module = self.app.modules.get("video")
                source_limit = (
                    WAN_MAX_VIDEO_SOURCE_SIZE
                    if video_module is not None and video_module.backend == "wan"
                    else MAX_VIDEO_SOURCE_SIZE
                )
                resized_image, resized_meta = resize_video_source_image(image_data, source_limit)
                if resized_image is not None:
                    image_data = resized_image
                if resized_meta.get("resized"):
                    orig_w, orig_h = resized_meta["original_size"]
                    new_w, new_h = resized_meta["new_size"]
                    with force_locale(lang):
                        resize_text = (
                            self.app.modules["base"]
                            ._(
                                "Maximum resolution for video is {max_w}×{max_h}. "
                                "The image has been resized from {orig_w}×{orig_h} to {new_w}×{new_h}.",
                                lang=lang,
                            )
                            .format(
                                max_w=source_limit,
                                max_h=source_limit,
                                orig_w=orig_w,
                                orig_h=orig_h,
                                new_w=new_w,
                                new_h=new_h,
                            )
                        )
                    save_message(session_id, "assistant", resize_text, model_name="system", response_time="0")

            prompt_data, cpu_error = self._apply_video_limits(task, prompt_data, lang, session_id)
            if cpu_error:
                return self._build_error_response(session_id, cpu_error, 0, lang, diagnostic_topic="video", task=task, user_id=user_id)
            prompt_data = prompt_data or {}

            gen_start = time.time()
            if task:
                self._publish_stream_event(task, "task_progress", {"stage": "generating_video"})
            cancel_stop = self._start_cancel_checker(task["id"]) if task else None
            try:
                video_result = self.app.modules["video"].generate_video(
                    prompt_data,
                    image_data=image_data,
                    lang=lang,
                    user_id=user_id,
                    session_id=session_id,
                    task_id=task.get("id") if task else None,
                )
            finally:
                if cancel_stop:
                    cancel_stop.set()
            gen_time = round(time.time() - gen_start, 1)

            if task and self._is_task_cancelled(task["id"]):
                self._publish_stream_event(task, "stream_cancelled")
                return self._build_error_response(
                    session_id, self.app.modules["base"]._("Task cancelled", lang=lang), mm_time + gen_time, lang,
                    diagnostic_topic="video",
                    task=task,
                    user_id=user_id,
                )

            if not video_result["success"]:
                err_msg = video_result.get("error", "")
                if "CUDA out of memory" in str(err_msg):
                    err_msg = self.app.modules["base"]._(
                        "Video generation failed: GPU memory exhausted. Please simplify your request.", lang=lang
                    )
                    try:
                        from app.tasks.health_monitor import record_ltx_video_oom

                        record_ltx_video_oom()
                    except Exception:
                        pass
                return self._build_error_response(session_id, err_msg, mm_time + gen_time, lang, diagnostic_topic="video", task=task, user_id=user_id)

            # Record peak VRAM for future estimates
            try:
                from app.resource_manager import get_resource_manager

                rm = get_resource_manager()
                video_module = self.app.modules["video"]
                # Wan runs as a one-shot sd-cli process: by the time the clip is
                # back the VRAM is already released, so a post-hoc reading would
                # store ~0 and poison the LTX measurement.
                if video_module.backend == "ltx":
                    rm.measure_video_vram_peak(video_module.model_type)
            except Exception as e:
                self.logger.debug(f"Video VRAM measurement failed: {e}")

            # Show resize notice if source image was downscaled for video
            resize_notice = None
            resize_notice_id = None
            if video_result.get("resized") and video_result.get("original_size") and video_result.get("new_size"):
                orig_w, orig_h = video_result["original_size"]
                new_w, new_h = video_result["new_size"]
                lang_for_msg = lang
                with force_locale(lang_for_msg):
                    resize_text = (
                        self.app.modules["base"]
                        ._(
                            "Maximum resolution for video is {max_w}×{max_h}. "
                            "The image has been resized from {orig_w}×{orig_h} to {new_w}×{new_h}.",
                            lang=lang_for_msg,
                        )
                        .format(max_w=768, max_h=768, orig_w=orig_w, orig_h=orig_h, new_w=new_w, new_h=new_h)
                    )
                if not self._is_task_subtask(task):
                    resize_notice_id = save_message(
                        session_id, "assistant", resize_text, model_name="system", response_time="0"
                    )
                resize_notice = resize_text

            video_model = self.app.modules["video"].model_type
            template = self.app.modules["base"]._("Video generated from request: {query}", lang=lang)
            prefix = "🎬 " + template.replace("{query}", "")
            message_text = json.dumps({"prefix": prefix, "text": query}, ensure_ascii=False)
            file_path = None
            if video_result.get("video_data"):
                file_path = save_uploaded_file(
                    file_data=video_result["video_data"],
                    filename=video_result["file_name"],
                    session_id=session_id,
                    upload_folder=self.app.config["UPLOAD_FOLDER"],
                    user_id=user_id,
                )

            mm_model_name = self._get_model_name("multimodal") or "unknown"
            extra = {
                "file_path": file_path,
                "file_name": video_result["file_name"],
                "file_size": video_result["file_size"],
                "file_type": video_result["file_type"],
                "mm_time": mm_time,
                "gen_time": gen_time,
                "mm_model": mm_model_name,
                "gen_model": video_model,
                "response_time": {
                    "mm_time": mm_time,
                    "gen_time": gen_time,
                    "mm_model": mm_model_name,
                    "gen_model": video_model,
                },
                "metadata": video_result.get("metadata", {}),
                "seed": video_result.get("seed"),
                "requested_seed": prompt_data.get("seed"),
                "resize_notice": resize_notice,
                "resize_notice_id": resize_notice_id,
            }
            subtask_result = self._subtask_envelope(
                task,
                session_id,
                query,
                file_path,
                video_result,
                meta=self._subtask_model_meta(video_model, "video", with_usage=True),
            )
            if subtask_result is not None:
                return subtask_result
            return self._save_and_respond(
                session_id,
                message_text,
                video_model,
                {"mm_time": mm_time, "gen_time": gen_time},
                file_data=None,
                file_type=video_result["file_type"],
                file_name=video_result["file_name"],
                file_path=file_path,
                extra={**extra, "model_type": "video"},
                response_style=response_style,
            )
        finally:
            # CRITICAL: Always unload video pipeline and LLM models, even on error.
            # Prevents VRAM leak when generation fails or returns early.
            #
            # The release must happen BEFORE the synchronous preload: the wrapper
            # drops its pipeline after every generation but keeps the worker's
            # torch CUDA context (~3.5-4 GB), and only its worker recycle frees
            # it. Measured 2026-11-29: the preload waited the full 120 s gate
            # timeout against memory only this release could create, and the next
            # chat request sat in the queue behind it. The container restart
            # stays as the fallback for a wrapper that did not release it.
            released = self._unload_video_pipeline()
            self._unload_llamacpp_models()
            if not released:
                from app.resource_manager import get_resource_manager

                get_resource_manager()._force_restart_ltx_video()
            # Reload multimodal model for next interaction
            self._preload_multimodal_sync()

    def _save_camera_answer_as_document(
        self, message_text: str, answer: str, user_id: str, lang: str
    ) -> None:
        """Write the camera answer to the file the request named, if it named one."""
        requested = _requested_file_name(message_text)
        if not answer.strip() or not requested:
            return
        try:
            from app.tools import execute_tool

            written = execute_tool(
                "write_document",
                {"name": requested, "content": answer},
                {"app": self.app, "user_id": user_id, "lang": lang},
            )
            self.logger.info(f"camera answer saved as {requested!r}: {written[:120]}")
        except Exception as exc:  # noqa: BLE001 - a failed save must not lose the answer
            self.logger.warning(f"camera answer was not saved as a document: {exc}")

    def _process_camera_task(
        self,
        query: str,
        session_id: str,
        user_id: str,
        message_text: str,
        current_time_str: str,
        lang: str,
        response_style: str = "neutral",
        task: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Handle camera snapshot request (router action_type='camera')."""
        if "cam" not in self.app.modules or not self.app.modules["cam"].available:
            return self._build_error_response(
                session_id, self.app.modules["base"]._("Camera module unavailable", lang=lang), 0, lang,
                diagnostic_topic="camera",
                task=task,
                user_id=user_id,
            )

        if query.strip() == "*":
            return self._process_camera_all_rooms(
                session_id, user_id, message_text, current_time_str, lang, response_style, task=task
            )

        camera_start = time.time()
        camera_result = self.app.modules["cam"].get_snapshot(
            user_id, query, lang=lang, width=self._camera_analysis_width()
        )
        camera_time = round(time.time() - camera_start, 1)

        if not camera_result["success"]:
            return self._build_error_response(
                session_id,
                camera_result["error"],
                camera_time,
                lang,
                http_status=camera_result.get("status_code"),
                diagnostic_topic="camera",
                task=task,
                user_id=user_id,
            )

        first_message = self._save_camera_message(session_id, user_id, lang, camera_result, camera_time, response_style)

        messages = [first_message]
        answer = ""
        if message_text and "multimodal" in self.app.modules and self.app.modules["multimodal"].available:
            # Multimodal model is always resident (router + chat + vision) — no
            # VRAM unload/wait needed; it directly answers on the camera snapshot.
            # The camera asks a question, it never edits: mode="camera" keeps the
            # image-chat classifier (which answers with [-IMAGE-EDIT-] and
            # friends) out of this path.
            mm_start = time.time()
            bot_reply, error = self.app.modules["multimodal"].process_image_with_text(
                camera_result["image_data"],
                message_text,
                current_time_str,
                lang=lang,
                session_id=None,
                response_style=response_style,
                mode="camera",
            )
            # Safety net: a marker here would be saved as the answer, which is
            # exactly what shipped to a user once. Ask again for a plain
            # description; if that also comes back as a marker, report an error.
            if bot_reply and str(bot_reply).strip().startswith(("[-IMAGE-EDIT-]", "[-IMAGE-]", "[-VIDEO-]")):
                base = self.app.modules.get("base")
                describe = (
                    str(base._("Describe what the camera snapshot of {room_name} shows.", lang)).format(
                        room_name=query or message_text
                    )
                    if base
                    else f"Describe what the camera snapshot of {query} shows."
                )
                bot_reply, retry_error = self.app.modules["multimodal"].process_image_with_text(
                    camera_result["image_data"],
                    describe,
                    current_time_str,
                    lang=lang,
                    session_id=None,
                    response_style=response_style,
                    mode="camera",
                )
                error = retry_error or error
                if bot_reply and str(bot_reply).strip().startswith(("[-IMAGE-EDIT-]", "[-IMAGE-]", "[-VIDEO-]")):
                    bot_reply = None
            mm_time = round(time.time() - mm_start, 1)
            if error:
                bot_reply = f"⚠️ {error}"
            if not bot_reply or not str(bot_reply).strip():
                # The guard above refused a marker and the retry produced
                # nothing: say so instead of saving an empty answer.
                base = self.app.modules.get("base")
                bot_reply = "⚠️ " + (
                    str(base._("Failed to process image request. Please try again.", lang))
                    if base
                    else "Failed to process image request. Please try again."
                )
                error = error or "camera answer failed"
            mm_model = self._get_model_name("multimodal") or "unknown"
            second = self._save_and_respond(
                session_id,
                bot_reply,
                mm_model,
                mm_time,
                is_error=bool(error),
                extra={"model_type": "multimodal"},
                response_style=response_style,
            )
            second["response_time"] = mm_time
            messages.append(second)
            answer = bot_reply

            # The camera path never enters the tool loop, so "describe the room
            # and save it to X.md" ended with the description in the chat and no
            # file (measured 2026-11-27). The answer IS what the person asked to
            # keep; write it once, here.
            self._save_camera_answer_as_document(message_text, str(answer or ""), user_id, lang)

        return {"messages": messages, "session_id": session_id, "response": answer}

    def _camera_analysis_width(self) -> int:
        """Snapshot width the vision model reads: 384 px previews miss small animals."""
        return max(384, int(self.app.config.get("CAMERA_ANALYSIS_WIDTH", 1024)))

    def _camera_room_question(self, message_text: str, lang: str) -> str:
        """Turn the user's request into a question about ONE room.

        The aggregate wording ("check every room") answers badly against a single
        image — measured, it made the model answer "no cats here" for a kitchen it
        otherwise describes as having one. The rewrite is done by the model, not by
        a template: the subject of the question is whatever the user asked about.
        """
        base = self.app.modules["base"]
        prompt = str(
            base._(
                "Rewrite the user's request as ONE short question about a single room, answerable by looking "
                "at one camera snapshot. Keep the subject of the question. Do NOT assume the answer: a request "
                "for a location becomes a yes/no question (\"is there X in this room?\"), never \"where is X?\". "
                "Return only the question, in the user's language. Request: {request}",
                lang=lang,
            )
        ).replace("{request}", message_text)
        multimodal = self.app.modules.get("multimodal")
        if multimodal is not None and getattr(multimodal, "available", False):
            try:
                reply = multimodal.llamacpp.chat(
                    [{"role": "user", "content": prompt}], model_type="multimodal", lang=lang
                )
                text = str(reply or "").strip().split("\n")[0].strip().strip('"«»')
                if text and not self._is_llm_error_string(text):
                    return text
            except Exception as exc:  # noqa: BLE001 — a failed rewrite falls back to the request
                self.logger.warning(f"camera: per-room question rewrite failed: {exc}")
        return message_text

    def _camera_summary(self, message_text: str, observations: list[str], lang: str) -> str:
        """Answer the user's request from the per-room observations, or '' on failure."""
        base = self.app.modules["base"]
        multimodal = self.app.modules.get("multimodal")
        if multimodal is None or not getattr(multimodal, "available", False) or not observations:
            return ""
        prompt = str(
            base._(
                "A snapshot was taken of every room. Here is what each room shows: {rooms}. "
                "Answer the user's request using ONLY these observations. Name the rooms explicitly and do "
                "not invent what is not listed; if the request asks for a total or a comparison, compute it from "
                "these numbers. Request: {request}",
                lang=lang,
            )
        ).replace("{rooms}", "\n".join(observations)).replace("{request}", message_text)
        try:
            reply = multimodal.llamacpp.chat(
                [{"role": "user", "content": prompt}], model_type="multimodal", lang=lang
            )
            text = str(reply or "").strip()
        except Exception as exc:  # noqa: BLE001 — the observation list is still a valid answer
            self.logger.warning(f"camera: summary failed: {exc}")
            return ""
        if not text or self._is_llm_error_string(text):
            return ""
        return text

    def _capture_all_rooms(self, user_id: str, lang: str, task: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Snapshot every room the user may see, bounded by CAMERA_ALL_ROOMS_MAX.

        The chat camera action used to answer "check every room" with ONE snapshot:
        the router contract had a single room code and the pipeline captured
        exactly that code, so a question about all rooms was answered from the
        kitchen and the model itself said "check the other cameras". A camera
        request may now carry ``*``; this is what the asterisk means.
        """
        cam = self.app.modules.get("cam")
        if cam is None or not getattr(cam, "available", False):
            return []
        rooms = cam.get_available_rooms(user_id) or {}
        limit = max(1, int(self.app.config.get("CAMERA_ALL_ROOMS_MAX", 12)))
        planned = min(len(rooms), limit)
        captured: list[dict[str, Any]] = []
        for code in sorted(rooms):
            if len(captured) >= limit:
                break
            if task is not None:
                self._publish_stream_event(
                    task,
                    "task_progress",
                    {"stage": "capturing_snapshot", "count": len(captured) + 1, "total": planned},
                )
            result = cam.get_snapshot(user_id, code, lang=lang, width=self._camera_analysis_width())
            if result.get("success"):
                captured.append(result)
            else:
                self.logger.info(f"camera all-rooms: room {code} skipped: {str(result.get('error'))[:120]}")
        return captured

    def _save_camera_message(
        self,
        session_id: str,
        user_id: str,
        lang: str,
        camera_result: dict[str, Any],
        elapsed: float,
        response_style: str,
    ) -> dict[str, Any]:
        """The camera message shape for one snapshot (shared by both camera paths)."""
        template = self.app.modules["base"]._("Camera snapshot: {room_name}", lang=lang)
        prefix = template.replace("{room_name}", "")
        translated_text = json.dumps({"prefix": prefix, "text": camera_result["room_name"]}, ensure_ascii=False)
        file_path = None
        if camera_result.get("image_data"):
            file_path = save_uploaded_file(
                file_data=camera_result["image_data"],
                filename=camera_result["file_name"],
                session_id=session_id,
                upload_folder=self.app.config["UPLOAD_FOLDER"],
                user_id=user_id,
            )
        return self._save_and_respond(
            session_id,
            translated_text,
            "camera",
            elapsed,
            file_data=None,
            file_type=camera_result["image_type"],
            file_name=camera_result["file_name"],
            file_path=file_path,
            extra={
                "file_path": file_path,
                "file_name": camera_result["file_name"],
                "file_size": camera_result["file_size"],
                "file_type": camera_result["image_type"],
                "response_time": elapsed,
                "model_type": "camera",
            },
            response_style=response_style,
            # The description message consumes the shared usage account.
            consume_usage=False,
        )

    def _process_camera_all_rooms(
        self,
        session_id: str,
        user_id: str,
        message_text: str,
        current_time_str: str,
        lang: str,
        response_style: str = "neutral",
        task: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """One request, every room: N snapshot messages, then one answer over all of them."""
        camera_start = time.time()
        captures = self._capture_all_rooms(user_id, lang, task=task)
        camera_time = round(time.time() - camera_start, 1)

        if not captures:
            return self._build_error_response(
                session_id,
                self.app.modules["base"]._("No cameras are available", lang=lang),
                camera_time,
                lang,
                # A user with no permitted room asked for a camera: that is a
                # refusal, not a server failure (measured 2026-12-03: the English
                # request answered 500 task_failed while the Russian one named
                # the unknown room and answered 404).
                http_status=403,
                diagnostic_topic="camera",
                task=task,
                user_id=user_id,
            )

        messages = [
            self._save_camera_message(session_id, user_id, lang, capture, camera_time, response_style)
            for capture in captures
        ]

        answer = ""
        multimodal = self.app.modules.get("multimodal")
        if message_text and multimodal is not None and multimodal.available:
            # ONE call per room, deliberately. Measured on the shipped
            # Qwen3VL-8B: a single image is answered correctly, while the same
            # images in one batch pick up a subject from each other (a cat in the
            # kitchen put a cat in the living room). It is also the shape the
            # Tasks planner uses — one camera step per room.
            #
            # Nothing here is specific to what the user asked: the per-room
            # question is DERIVED from their request by the model, and the answer
            # is composed from the per-room answers. Hardcoding "is there a cat"
            # would answer every request with a cat question.
            base = self.app.modules["base"]
            room_question = self._camera_room_question(message_text, lang)
            mm_start = time.time()
            observations: list[str] = []
            for capture in captures:
                room_answer, room_error = multimodal.process_image_with_text(
                    capture.get("image_data", ""),
                    room_question,
                    current_time_str,
                    lang=lang,
                    session_id=None,
                    response_style=response_style,
                    mode="camera",
                )
                text = str(room_answer or "").strip()
                if room_error or not text:
                    text = str(base._("No description received", lang=lang))
                observations.append(f"- {capture['room_name']}: {text}")
            mm_time = round(time.time() - mm_start, 1)
            bot_reply = self._camera_summary(message_text, observations, lang) or "\n".join(observations)
            answer = bot_reply
            second = self._save_and_respond(
                session_id,
                bot_reply,
                self._get_model_name("multimodal") or "unknown",
                mm_time,
                is_error=False,
                extra={"model_type": "multimodal"},
                response_style=response_style,
            )
            second["response_time"] = mm_time
            messages.append(second)
        # ``response`` is the field the API serializes into
        # choices[0].message.content. Without it the fan-out answered 200 with an
        # empty completion — the summary was in the session and in ``messages``,
        # but an API caller only reads this key.
        return {"messages": messages, "session_id": session_id, "response": answer}

    def _process_camera_subtask(self, task: dict[str, Any]) -> dict[str, Any]:
        """Camera step of a Tasks-subsystem plan: one room's snapshot + analysis.

        Mirrors the chat camera path without chat plumbing (no message pair, no
        reasoning requeue): the snapshot is described by the resident multimodal
        model and the description IS the step result, which the executor's
        checkpoint then verifies. The planner emits ONE such step per room for
        "which room…" questions; the goal names the room (``get_room_code``
        resolves declensions). Errors return the localized text as an error
        envelope so the step fails and the task continues.
        """
        data = task.get("data", {})
        session_id = task.get("session_id", "")
        user_id = task.get("user_id", "")
        lang = task.get("lang", "ru")
        base = self.app.modules.get("base")

        def _err(msgid: str, **kwargs: Any) -> dict[str, Any]:
            text = str(base._(msgid, lang, **kwargs)) if base else msgid.format(**kwargs)
            envelope: dict[str, Any] = {"status": "completed", "session_id": session_id, "error": text}
            # The multimodal model is the analyzer for camera steps even when
            # it only reports the failure: the step header keeps the model
            # name (and real tokens when the model actually ran) so a failed
            # snapshot is shown like every other message, not as a bare text.
            envelope.update(
                self._subtask_model_meta(self._get_model_name("multimodal") or "", "multimodal", with_usage=True)
            )
            return envelope

        cam = self.app.modules.get("cam")
        if cam is None or not getattr(cam, "available", False):
            return _err("Camera module unavailable")

        room_name = str(data.get("room") or data.get("prompt") or "").strip()
        if not room_name:
            return _err("Unknown room: {room}", room="")
        camera_result = cam.get_snapshot(user_id, room_name, lang=lang)
        if not camera_result.get("success"):
            envelope: dict[str, Any] = {
                "status": "completed",
                "session_id": session_id,
                "error": str(camera_result.get("error") or "Camera error"),
            }
            # The camera call is not an LLM call (no tokens yet), but the step
            # header must still show the model that would analyze the snapshot.
            envelope.update(
                self._subtask_model_meta(self._get_model_name("multimodal") or "", "multimodal", with_usage=True)
            )
            return envelope

        mm = self.app.modules.get("multimodal")
        if mm is None or not getattr(mm, "available", False):
            return _err("Multimodal model unavailable")

        question = str(data.get("task_question") or "").strip()
        current_time_str = get_current_time_in_timezone(self.app) or ""
        room_display = str(camera_result.get("room_name") or room_name)

        def _ask_mm(q: str) -> tuple[str | None, str | None]:
            result: tuple[str | None, str | None] = mm.process_image_with_text(
                camera_result["image_data"],
                q,
                current_time_str,
                lang=lang,
                session_id=None,
                response_style=str(data.get("response_style") or "neutral"),
                mode="camera",
            )
            return result

        # Analysis framing, never the raw planner goal ("Take a snapshot…"
        # reads as an image-generation request and the multimodal classifier
        # answers with a router marker like [-IMAGE-EDIT-]).
        if question:
            question = (
                str(base._("Camera snapshot analysis: {question}", lang)).format(question=question)
                if base
                else question
            )
        bot_reply, mm_error = _ask_mm(question or room_display)
        if not bot_reply or self._is_llm_error_string(bot_reply) or not str(bot_reply).strip():
            # One retry: the model is already loaded and the known
            # empty-output flake (thinking-only answer) usually clears.
            retry_question = (
                str(
                    base._("Describe what the camera snapshot of {room_name} shows and answer: {question}", lang)
                ).format(room_name=room_display, question=question or "")
                if base
                else f"Describe the camera snapshot of {room_display}. {question}"
            )
            bot_reply, mm_error = _ask_mm(retry_question)
        # Router-marker guard (chat parity): the classifier may misroute the
        # analysis question as an image/video request and echo the marker.
        if bot_reply and str(bot_reply).strip().startswith((("[-IMAGE-EDIT-]"), "[-IMAGE-]", "[-VIDEO-]")):
            bot_reply, mm_error = _ask_mm(
                str(base._("Describe what the camera snapshot of {room_name} shows.", lang)).format(
                    room_name=room_display
                )
                if base
                else f"Describe what the camera snapshot of {room_display} shows."
            )
            # Still a marker after the retry → the analysis never happened;
            # surface the error instead of leaking the echo.
            if bot_reply and str(bot_reply).strip().startswith((("[-IMAGE-EDIT-]"), "[-IMAGE-]", "[-VIDEO-]")):
                bot_reply = None
        if mm_error:
            bot_reply = f"⚠️ {mm_error}"
        if not bot_reply or not str(bot_reply).strip():
            bot_reply = "⚠️ " + (
                str(base._("Failed to process image request. Please try again.", lang))
                if base
                else "Failed to process image request. Please try again."
            )
        snapshot_label = str(base._("Camera snapshot: {room_name}", lang)) if base else "Camera snapshot: {room_name}"
        text = snapshot_label.replace("{room_name}", room_display) + "\n" + bot_reply
        result_envelope: dict[str, Any] = {"status": "completed", "session_id": session_id, "response": text}
        # Chat-style header: the snapshot analysis runs on the multimodal model
        # — the step header shows its name and the real token totals.
        result_envelope.update(
            self._subtask_model_meta(self._get_model_name("multimodal") or "", "multimodal", with_usage=True)
        )
        # The snapshot itself rides the envelope as media refs so the executor
        # stores it in the step's extra and the task view renders it (chat
        # parity: the chat camera path shows the image too).
        if camera_result.get("image_data"):
            file_path = save_uploaded_file(
                file_data=camera_result["image_data"],
                filename=camera_result["file_name"],
                # The task's own id: the folder /api/files resolves through the
                # tasks table. The queue request id used before was no owner of
                # any session or task, so the task view's <img> got a 403.
                session_id=session_id,
                upload_folder=self.app.config["UPLOAD_FOLDER"],
                user_id=user_id,
            )
            if file_path:
                result_envelope["file_path"] = file_path
                result_envelope["file_name"] = camera_result["file_name"]
                result_envelope["file_type"] = camera_result.get("image_type")
                result_envelope["file_size"] = camera_result.get("file_size")
        return result_envelope

    def _process_vision_subtask(self, task: dict[str, Any]) -> dict[str, Any]:
        """Vision step of a Tasks-subsystem plan: extract data from the images.

        The images arrive as ``{data, name}`` parts (data: URLs built from the
        stored files at enqueue time). The step is a pure READER: it returns
        the two-section extraction the multimodal model produces with the
        extraction prompt (``image.template``) — a detailed description plus
        all text — and never answers the planner goal (the plan's following
        ``llm`` step composes the answer from this material). Every image is
        read by its OWN call, because that prompt mandates exactly one
        description block: a joint call over several images describes only the
        first of them (the verifier rejects such a step and the planner asks
        the user for images it already has). Each extraction is preceded by the
        image's file name, written by the caller and never by the model, so the
        material stays attributable. Errors return the localized error envelope
        so the step fails and the task continues.

        Only the images the step goal names by file name are read (see
        ``images_named_in_goal``); a goal that names none reads them all.
        """
        data = task.get("data", {})
        session_id = task.get("session_id", "")
        lang = task.get("lang", "ru")
        base = self.app.modules.get("base")

        def _err(text: str) -> dict[str, Any]:
            envelope: dict[str, Any] = {"status": "completed", "session_id": session_id, "error": text}
            # The multimodal model analyzes the attached images (or reports why
            # it cannot): the failure header keeps its name and real tokens.
            envelope.update(
                self._subtask_model_meta(self._get_model_name("multimodal") or "", "multimodal", with_usage=True)
            )
            return envelope

        images = [p for p in (data.get("images") or []) if isinstance(p, dict) and p.get("data")]
        if not images:
            return _err(str(base._("No image in your message", lang)) if base else "No image in your message")
        # One step per image: the goal names the file (the executor puts the step
        # goal into ``text``, the camera handler's ``room`` equivalent), so the
        # step reads only that image. A goal naming no attached file covers the
        # whole set — one step for every image.
        from app.tasks.executor import images_named_in_goal

        named_images = images_named_in_goal(images, str(data.get("text") or data.get("prompt") or ""))
        if named_images:
            images = named_images

        mm = self.app.modules.get("multimodal")
        if mm is None or not getattr(mm, "available", False):
            return _err(str(base._("Multimodal model unavailable", lang)) if base else "Multimodal model unavailable")

        current_time_str = get_current_time_in_timezone(self.app) or ""
        # The file name of every image precedes its extraction: the caller writes
        # it, never the model — a guessed or absent name leaves the descriptions
        # unattributable.
        name_marker = str(base._("IMAGE FILE NAME", lang)) if base else "IMAGE FILE NAME"
        bot_reply = ""
        mm_error = None
        sections: list[str] = []
        # Empty user text selects the extraction prompt (description + text)
        # instead of the image-request classifier — the step only reads. One call
        # PER image: that prompt mandates exactly one description block, so a
        # single joint call over several images describes only the first of them.
        for part in images:
            reply, err = mm.process_image_with_text(
                str(part.get("data")),
                "",
                current_time_str,
                lang=lang,
                session_id=None,
                response_style="neutral",
            )
            if err or not reply or not str(reply).strip():
                mm_error = err
                break
            name = str(part.get("name") or "") or (str(base._("Image", lang)) if base else "Image")
            sections.append(f"=== {name_marker} ===\n{name}\n\n{str(reply).strip()}")
        else:
            bot_reply = "\n\n".join(sections)
        if mm_error:
            bot_reply = f"⚠️ {mm_error}"
        if not bot_reply or not str(bot_reply).strip():
            return _err(
                str(base._("Failed to process image request. Please try again.", lang))
                if base
                else "Failed to process image request. Please try again."
            )
        if self._is_llm_error_string(str(bot_reply)):
            return _err(str(bot_reply))
        # Router-marker guard (chat parity): the classifier may misroute the
        # analysis question as an image/video request; the echo is never a
        # valid step answer, so it is stripped from the result text.
        stripped = re.sub(r"\[-(IMAGE(?:-EDIT)?|VIDEO)-\]\s*", "", str(bot_reply)).strip()
        envelope = {
            "status": "completed",
            "session_id": session_id,
            "response": stripped or str(bot_reply).strip(),
        }
        # Chat-style header: the image analysis runs on the multimodal model —
        # the step header shows its name and the real token totals.
        envelope.update(
            self._subtask_model_meta(self._get_model_name("multimodal") or "", "multimodal", with_usage=True)
        )
        return envelope

    def _process_camera_task_stream(
        self,
        task: dict[str, Any],
        query: str,
        session_id: str,
        user_id: str,
        message_text: str,
        current_time_str: str,
        lang: str,
        response_style: str = "neutral",
    ) -> dict[str, Any]:
        """Handle camera: show image immediately, then stream description."""
        if "cam" not in self.app.modules or not self.app.modules["cam"].available:
            return self._build_error_response(
                session_id, self.app.modules["base"]._("Camera module unavailable", lang=lang), 0, lang,
                diagnostic_topic="camera",
                task=task,
                user_id=user_id,
            )

        self._publish_stream_event(task, "task_progress", {"stage": "capturing_snapshot"})

        if query.strip() == "*":
            # Every room: the snapshots arrive as their own messages and the
            # answer is composed over all of them in one call, so it cannot ride
            # the single-image stream below. The client still gets the same
            # camera messages and one answer.
            return self._process_camera_all_rooms(
                session_id, user_id, message_text, current_time_str, lang, response_style, task=task
            )

        camera_start = time.time()
        camera_result = self.app.modules["cam"].get_snapshot(
            user_id, query, lang=lang, width=self._camera_analysis_width()
        )
        camera_time = round(time.time() - camera_start, 1)

        if not camera_result["success"]:
            return self._build_error_response(
                session_id,
                camera_result["error"],
                camera_time,
                lang,
                http_status=camera_result.get("status_code"),
                diagnostic_topic="camera",
                task=task,
                user_id=user_id,
            )

        template = self.app.modules["base"]._("Camera snapshot: {room_name}", lang=lang)
        prefix = template.replace("{room_name}", "")
        translated_text = json.dumps({"prefix": prefix, "text": camera_result["room_name"]}, ensure_ascii=False)
        file_path = None
        if camera_result.get("image_data"):
            file_path = save_uploaded_file(
                file_data=camera_result["image_data"],
                filename=camera_result["file_name"],
                session_id=session_id,
                upload_folder=self.app.config["UPLOAD_FOLDER"],
                user_id=user_id,
            )

        image_result = self._save_and_respond(
            session_id,
            translated_text,
            "camera",
            camera_time,
            file_data=None,
            file_type=camera_result["image_type"],
            file_name=camera_result["file_name"],
            file_path=file_path,
            extra={
                "file_path": file_path,
                "file_name": camera_result["file_name"],
                "file_size": camera_result["file_size"],
                "file_type": camera_result["image_type"],
                "response_time": camera_time,
                "model_type": "camera",
            },
            response_style=response_style,
            # The streamed description below consumes the shared usage account.
            consume_usage=False,
        )

        # No text or no multimodal → return both together (original behavior)
        if not message_text or "multimodal" not in self.app.modules or not self.app.modules["multimodal"].available:
            return {"messages": [image_result], "session_id": session_id}

        # Publish image immediately via custom SSE event
        self._publish_stream_event(
            task,
            "camera_image",
            {
                "response": translated_text,
                "session_id": session_id,
                "model_used": "camera",
                "model_type": "camera",
                "response_time": camera_time,
                "message_id": image_result.get("message_id"),
                "assistant_timestamp": image_result.get("assistant_timestamp"),
                "file_path": file_path,
                "file_name": camera_result["file_name"],
                "file_type": camera_result["image_type"],
                "response_style": response_style,
            },
        )

        # Stream description from multimodal model (always resident — no VRAM wait)
        stream_start = time.time()
        full_response = ""
        error_detected = False
        cancelled = False
        for token in self.app.modules["multimodal"].process_image_with_text_stream(
            camera_result["image_data"],
            message_text,
            current_time_str,
            lang=lang,
            session_id=None,
            response_style=response_style,
            mode="camera",
        ):
            full_response += token
            if not error_detected:
                if self._is_llm_error_string(full_response):
                    error_detected = True
                else:
                    self._publish_stream_token(task, token)
            if self._is_task_cancelled(task["id"]):
                cancelled = True
                break
        mm_time = round(time.time() - stream_start, 1)
        model_used = self._get_model_name("multimodal") or "unknown"
        if cancelled:
            self.app.logger.info(f"Task {task['id']} cancelled during camera stream")
            self._publish_stream_event(task, "stream_cancelled")
        if self._is_llm_error_string(full_response):
            return self._build_error_response(session_id, full_response, mm_time, lang, diagnostic_topic="camera", task=task, user_id=user_id)
        if str(full_response).strip().startswith(("[-IMAGE-EDIT-]", "[-IMAGE-]", "[-VIDEO-]")):
            # The stream already showed it, but the stored answer and the API
            # response must not carry the image-chat classifier's marker.
            base = self.app.modules.get("base")
            self.app.logger.warning(f"camera stream returned an image marker: {full_response[:80]}")
            full_response = "⚠️ " + (
                str(base._("Failed to process image request. Please try again.", lang))
                if base
                else "Failed to process image request. Please try again."
            )
        self._save_camera_answer_as_document(message_text, str(full_response or ""), user_id, lang)
        return self._save_and_respond(
            session_id,
            full_response,
            model_used,
            mm_time,
            extra={"model_type": "camera"},
            response_style=response_style,
        )

    def _process_rag_task(
        self,
        query: str,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
        task: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Handle explicit RAG request (router action_type='rag').

        Performs RAG search (embedding + Qdrant) on the fast worker,
        then re-queues to the slow worker for reasoning model generation.
        This avoids GPU contention: the reasoning model (~13 GiB) is loaded
        only in the slow worker where VRAM is properly managed.
        When no relevant documents found (below threshold), falls back to reasoning model.
        """
        rag = self.app.modules.get("rag")
        if not rag or not rag.available:
            self.app.logger.warning("RAG not available — falling back to reasoning")
            return self._requeue_reasoning_task(
                query,
                session_id,
                user_id,
                lang,
                response_style,
                skip_rag=True,
            )

        # Step 1: RAG search only (embedding ~500MB — safe on fast worker)
        rag_context = ""
        rag_threshold = self.app.config.get("RAG_RELEVANCE_THRESHOLD_DEFAULT", 0.3)
        if task:
            self._publish_stream_event(task, "task_progress", {"stage": "searching_documents"})
        try:
            chunks, scores = rag.search(
                user_id,
                query,
                file_coverage=True,
                doc_ids=self._rag_scope((task or {}).get("data") or {}),
                lang=lang,
            )
            graph_section = getattr(rag, "last_graph_section", "") or ""
            if task and chunks:
                self._publish_stream_event(
                    task, "task_progress", {"stage": "searching_documents", "chunks": len(chunks)}
                )
            filtered = [(c, s) for c, s in zip(chunks, scores, strict=False) if s >= rag_threshold or c.get("coverage")]
            if filtered:
                from flask_babel import gettext as _

                with force_locale(lang):
                    source_label = _("Source")
                rag_context = format_rag_context([chunk for chunk, _score in filtered], source_label)
                self.app.logger.info(
                    f"RAG _process_rag_task: {len(chunks)} raw, {len(filtered)} filtered (>={rag_threshold}), "
                    f"{len(rag_context)} chars — requeueing to slow worker"
                )
            else:
                self.app.logger.warning(
                    f"RAG _process_rag_task: {len(chunks)} chunks but none above threshold {rag_threshold} "
                    f"for query: {query[:100]}... — falling back to reasoning"
                )
                return self._requeue_reasoning_task(
                    query,
                    session_id,
                    user_id,
                    lang,
                    response_style,
                    skip_rag=True,
                )
        except Exception as e:
            self.logger.error(f"RAG search failed: {e}")
            self.app.logger.warning(f"RAG search failed, falling back to reasoning: {e}")
            return self._requeue_reasoning_task(
                query,
                session_id,
                user_id,
                lang,
                response_style,
                skip_rag=True,
            )

        # Step 2: Re-queue to slow worker for reasoning model generation
        return self._requeue_reasoning_task(
            query,
            session_id,
            user_id,
            lang,
            response_style,
            rag_context=rag_context,
            rag_source="rag",
            graph_section=graph_section,
        )

    def _process_search_task(
        self,
        query: str,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
        task: dict[str, Any] | None = None,
        graceful: bool = False,
        reasoning_query: str | None = None,
    ) -> dict[str, Any]:
        """Handle web search request (router action_type='search').

        Searches SearXNG on the fast worker (CPU-only HTTP call),
        then re-queues to the slow worker for reasoning model synthesis.

        ``graceful=True`` returns ``{"status": "no_search"}`` instead of a
        persisted error response when the search is unavailable or empty —
        used by reasoning_web, which falls back to plain reasoning.

        ``query`` is the engine-facing search string (the router may strip a
        fractional amount from it, since engines answer those with a converter
        widget and no links). ``reasoning_query`` is the question handed to the
        reasoning model — the user's original wording, so the amount survives.
        """

        def _no_search(error: str, elapsed: float, http_status: int = 503) -> dict[str, Any]:
            if graceful:
                return {"status": "no_search"}
            # The search provider is the failing component, not the request:
            # 503 (with the localized "try again" text) is the honest status, and
            # a retry of the same query usually succeeds (measured 2026-12-03:
            # three searches answered 500 while the SearXNG engines timed out).
            return self._build_error_response(
                session_id,
                error,
                elapsed,
                lang,
                http_status=http_status,
                diagnostic_topic="web_search",
                task=task,
                user_id=user_id,
            )

        self.app.logger.info(
            f"Process web search task: query='{query[:120]}' lang={lang} user={user_id} session={session_id}"
        )
        from app.tavily_keys import get_tavily_key

        search = self.app.modules.get("search")
        if not search:
            return _no_search(self.app.modules["base"]._("Web search is not available", lang), 0)
        api_key = get_tavily_key(user_id) if user_id else None

        search_start = time.time()
        try:
            base = self.app.modules.get("base")
            search_max_chars = (
                base.get_search_context_limit() if base and hasattr(base, "get_search_context_limit") else 10000
            )
            if task:
                self._publish_stream_event(task, "task_progress", {"stage": "searching_web"})
            results, provider = search.search_with_fallback(
                query, lang=lang, api_key=api_key, user_id=user_id
            )
            search_context = search.format_results_context(results, lang=lang, max_chars=search_max_chars)
            if task and results:
                self._publish_stream_event(task, "task_progress", {"stage": "searching_web", "results": len(results)})
            # A thin Tavily answer leaves too little context for the reasoning
            # model. SearXNG is free, so top it up from there instead of spending
            # a second Tavily credit. The `provider` guard keeps the pre-v12.4
            # path byte-for-byte identical: when SearXNG already answered, the
            # simplified-query retry below is the only extra attempt.
            thin = (
                not results
                or len(search_context) < 2000
                or not any(len((r.get("content") or "").strip()) > 500 for r in results)
            )
            if thin and provider != "searxng" and search.available:
                supplemented = search.search(query, lang=lang, user_id=user_id)
                if supplemented:
                    supplemented_ctx = search.format_results_context(
                        supplemented, lang=lang, max_chars=search_max_chars
                    )
                    if len(supplemented_ctx) > len(search_context):
                        results, search_context, provider = supplemented, supplemented_ctx, "searxng"
            if (
                not results
                or len(search_context) < 2000
                or not any(len((r.get("content") or "").strip()) > 500 for r in results)
            ):
                from modules.search import simplify_search_query

                retry_query = simplify_search_query(query)
                self.app.logger.warning(
                    f"Web search returned poor results for: {query[:100]}... — retrying once with '{retry_query[:100]}'"
                )
                retried = search.search(retry_query, lang=lang, user_id=user_id)
                if retried:
                    retried_ctx = search.format_results_context(retried, lang=lang, max_chars=search_max_chars)
                    # Keep whichever attempt produced a richer context.
                    if len(retried_ctx) > len(search_context):
                        results, search_context, provider = retried, retried_ctx, "searxng"
            search_time = round(time.time() - search_start, 1)
            if not results:
                self.app.logger.warning(f"SearXNG returned 0 results after retry for: {query[:100]}...")
                return _no_search(
                    self.app.modules["base"]._(
                        "Search services are temporarily unavailable. Please try again in a few minutes.", lang
                    ),
                    search_time,
                )
            self.app.logger.info(
                f"Web search via {provider}: '{query[:60]}...' -> {len(results)} results, "
                f"{len(search_context)} chars (limit {search_max_chars}) — requeueing to slow worker ({search_time}s)"
            )
        except Exception as e:
            search_time = round(time.time() - search_start, 1)
            self.logger.error(f"Web search failed: {e}")
            return _no_search(self.app.modules["base"]._("Web search failed", lang), search_time)

        return self._requeue_reasoning_task(
            reasoning_query or query,
            session_id,
            user_id,
            lang,
            response_style,
            rag_context=search_context,
            rag_source="web_search",
        )

    # ------------------------------------------------------------------
    # Deep site study ([-CRAWL-]) — crawl → document → RAG → answer
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_first_url(text: str) -> str:
        """Return the first http(s) URL found in free text, or an empty string."""
        if not text:
            return ""
        match = re.search(r"https?://\S+", text)
        return match.group(0).rstrip(".,;:!?»)]}") if match else ""

    @staticmethod
    def _crawl_domain(url: str) -> str:
        """Document filename of a crawl URL: the hostname, lowercased, without www."""
        return (urlsplit(url).hostname or "site").lower().removeprefix("www.")

    def _crawl_msg(self, msgid: str, lang: str, **kwargs: Any) -> str:
        """Localize a crawl-task message (the base module is the normal source)."""
        base = self.app.modules.get("base")
        if base:
            return str(base._(msgid, lang, **kwargs))
        from app.llamacpp_client import _tr

        return str(_tr(msgid, lang=lang, **kwargs))

    def _crawl_error(
        self,
        session_id: str,
        msgid: str,
        lang: str,
        elapsed: float = 0,
        *,
        task: dict[str, Any] | None = None,
        user_id: str | None = None,
        diagnostic_topic: str | None = "page_reading",
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Build a persisted error response for a crawl-task failure."""
        return self._build_error_response(
            session_id,
            self._crawl_msg(msgid, lang, **kwargs),
            elapsed,
            lang,
            diagnostic_topic=diagnostic_topic,
            task=task,
            user_id=user_id,
        )

    def _domain_document_id(self, user_id: str, url: str) -> str | None:
        """Return the id of the user's existing per-domain document, if any.

        The crawl REPLACES that document instead of adding a new one, so its id is
        excluded from the quota check that guards the crawl.
        """
        domain = self._crawl_domain(url)
        try:
            for doc in db.get_user_documents(user_id):
                if doc.get("filename") == domain:
                    return str(doc.get("id") or "") or None
        except Exception as e:
            self.logger.warning(f"Crawl: per-domain document lookup failed: {e}")
        return None

    def _crawl_with_progress(self, crawler, url: str, task: dict[str, Any]) -> list[dict]:
        """Crawl a site, emitting crawl_start / crawl_page progress events.

        Raises BlockedUrlError through to the caller (converted to a
        localized error there); any other failure returns no pages.
        Honours the task cancel flag between page progress updates.
        """
        self._publish_stream_event(task, "task_progress", {"stage": "crawl_start"})
        pages: list[dict] = crawler.crawl_site(url, user_id=str(task.get("user_id") or "") or None)
        total = len(pages)
        for count in range(1, total + 1):
            if count < total and task.get("id") and self._is_task_cancelled(task["id"]):
                self._publish_stream_event(task, "stream_cancelled")
                self.logger.info(f"Crawl task {task['id']} cancelled after {count} pages")
                return []
            self._publish_stream_event(task, "task_progress", {"stage": "crawl_page", "pages": count})
        return pages

    def _store_crawl_document(self, user_id: str, url: str, pages: list[dict], task: dict[str, Any]) -> str | None:
        """Save crawled pages as the user's per-domain document and index it.

        A same-named document (filename == registrable domain, leading "www."
        stripped) is replaced: its indexed vectors, file and DB row are removed
        before the new one is saved. Returns the new doc_id, or None when the file
        could not be stored inside the user folder.
        """
        domain = self._crawl_domain(url)
        documents_folder = self.app.config["DOCUMENTS_FOLDER"]

        # Replace the previous document for this domain (same user only).
        try:
            for doc in db.get_user_documents(user_id):
                if doc.get("filename") != domain:
                    continue
                old_doc_id = doc.get("id")
                rag = self.app.modules.get("rag")
                if rag and rag.available and old_doc_id:
                    try:
                        rag.delete_document(old_doc_id, user_id)
                    except Exception as e:
                        self.logger.warning(f"Crawl replacement: failed to unindex old document: {e}")
                old_path = os.path.join(documents_folder, doc.get("file_path", ""))
                real_old_path = os.path.realpath(old_path)
                real_documents_folder = os.path.realpath(documents_folder)
                if (
                    old_doc_id
                    and (
                        real_old_path.startswith(real_documents_folder + os.sep)
                        or real_old_path == real_documents_folder
                    )
                    and os.path.exists(old_path)
                ):
                    try:
                        os.remove(old_path)
                    except Exception as e:
                        self.logger.warning(f"Crawl replacement: failed to remove old file: {e}")
                if old_doc_id:
                    db.delete_document(old_doc_id, user_id)
                break
        except Exception as e:
            self.logger.warning(f"Crawl replacement lookup failed: {e}")

        user_folder = os.path.join(documents_folder, user_id)
        os.makedirs(user_folder, exist_ok=True)
        doc_id = str(uuid.uuid4())
        file_path = os.path.join(user_folder, f"{doc_id}.txt")

        # Double-check path does not escape the user folder
        real_file_path = os.path.realpath(file_path)
        real_user_folder = os.path.realpath(user_folder)
        if not real_file_path.startswith(real_user_folder + os.sep):
            self.logger.error(f"Crawl document path escaped the user folder: {file_path}")
            return None

        content = "".join(f"\n\n## {page.get('url', url)}\n\n{page.get('markdown', '')}" for page in pages)
        file_size = len(content.encode("utf-8"))
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(content.lstrip("\n"))

        relative_path = os.path.join(user_id, f"{doc_id}.txt")
        db.save_document(user_id, doc_id, domain, file_size, file_ext=".txt", file_path=relative_path, source="crawl")
        update_document_index_status(doc_id, INDEX_STATUS_PENDING)

        indexing_started_at = get_current_time_for_db()
        update_document_index_status(doc_id, INDEX_STATUS_INDEXING, indexing_started_at=indexing_started_at)
        _publish_document_index_event(self.app, user_id, doc_id, INDEX_STATUS_INDEXING)
        self._publish_stream_event(task, "task_progress", {"stage": "crawl_indexing"})
        self.logger.info(f"Crawl indexing: STARTING for doc {doc_id}")
        # The crawl itself is CPU-only HTTP, but indexing embeds every chunk on
        # the GPU (rag -> llama-swap /v1/embeddings). Serialize only that phase
        # on the global GPU lock — exactly like index_document on the slow worker
        # — and free VRAM afterwards: _get_model_for_task("crawl_task") is "none",
        # so no other code path cleans up after this task type.
        with self._gpu_lock:
            success, message, _embedding_model, _raised = _run_document_indexing(
                self.app,
                doc_id,
                file_path,
                user_id,
                indexing_started_at,
                lambda status: _publish_document_index_event(self.app, user_id, doc_id, status),
                lang=str(task.get("lang") or "ru"),
            )
            self._cleanup_vram_after_task(task)
        if not success:
            self.logger.error(f"Crawl document {doc_id} indexing failed: {message}")
            update_document_index_status(doc_id, INDEX_STATUS_FAILED)
            _publish_document_index_event(self.app, user_id, doc_id, INDEX_STATUS_FAILED)
        return doc_id

    def _crawl_context(self, pages: list[dict]) -> str:
        """Join crawled pages into a reasoning context capped at the search limit.

        Overflow keeps the first pages (deterministic prefix, no shuffling).
        Every section is truncated to the remaining budget — a single oversized
        page (per-page cap 50k chars) must not blow the whole prompt (the
        first-page exception below existed for 2-8k pages and flooded the
        reasoning prompt when pages hit the 50k cap; seen as 50035-char
        contexts → "Prompt too large: 25802 tokens (max: 23347)").
        """
        base = self.app.modules.get("base")
        limit = 10000
        if base is not None and hasattr(base, "get_search_context_limit"):
            try:
                limit = int(base.get_search_context_limit())
            except (TypeError, ValueError):
                limit = 10000
        parts: list[str] = []
        total = 0
        for page in pages:
            header = f"## {page.get('url', '')}\n\n"
            remaining = limit - total - len(header)
            if remaining <= 0 and parts:
                break
            section = f"{header}{(page.get('markdown') or '')[: max(remaining, 0)]}"
            if not section.strip():
                break
            parts.append(section)
            total += len(section) + 2
        return "\n\n".join(parts)

    def _process_crawl_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Handle a deep site study ([-CRAWL-]) task on the crawl worker.

        Crawls the site (CPU-only, the GPU lock is taken only for the indexing
        phase), stores the pages as the user's per-domain document (replacing the
        previous one), indexes it for RAG, and re-queues the reasoning model over
        the collected context.
        """
        session_id = task.get("session_id", "")
        user_id = task.get("user_id", "")
        lang = task.get("lang", "ru")
        start_time = time.time()

        data = task.get("data", {})
        query = data.get("query", "")
        url = data.get("url") or self._extract_first_url(query)
        if not url:
            return self._crawl_error(
                session_id,
                N_("No link found in your message"),
                lang,
                task=task,
                user_id=user_id,
                diagnostic_topic=None,
            )
        crawler = self.app.modules.get("crawler")
        if not crawler or not crawler.available:
            return self._crawl_error(
                session_id,
                N_("Crawler service is unavailable"),
                lang,
                task=task,
                user_id=user_id,
            )

        # The previous crawl of this domain is replaced, not added, so it must
        # not count against the quota measured here.
        existing_doc_id = self._domain_document_id(user_id, url)
        quota_error = check_document_quota(user_id, excluded_doc_id=existing_doc_id, lang=lang)
        if quota_error:
            return self._build_error_response(session_id, quota_error, 0, lang)

        crawl_start = time.time()
        site_blocked = False
        try:
            pages = self._crawl_with_progress(crawler, url, task)
        except Exception as e:
            from app.crawler_guard import BlockedUrlError
            from modules.crawler import SiteBlockedError

            if isinstance(e, BlockedUrlError):
                self.logger.warning(f"Crawl blocked: {url} — {e}")
                return self._crawl_error(
                    session_id,
                    N_("This address is not available for reading"),
                    lang,
                    task=task,
                    user_id=user_id,
                )
            if isinstance(e, SiteBlockedError):
                self.logger.warning(f"Crawl blocked by the site itself: {url} — {e}")
                site_blocked = True
                pages = []
            else:
                self.logger.error(f"Crawl failed for {url}: {e}")
                pages = []
        crawl_time = round(time.time() - crawl_start, 1)

        if task.get("id") and self._is_task_cancelled(task["id"]):
            self._publish_stream_event(task, "stream_cancelled")
            return self._crawl_error(
                session_id,
                N_("Task cancelled"),
                lang,
                round(time.time() - start_time, 1),
                task=task,
                user_id=user_id,
            )

        if not pages:
            if site_blocked:
                # Second pass: the site itself refused automated access, so a
                # plain web search is the only way to still answer the user.
                # The reasoning model is told why the crawl failed, so the
                # answer opens with the anti-bot note instead of silently
                # pretending the search covers the site.
                self._publish_stream_event(task, "task_progress", {"stage": "searching_web"})
                base = self.app.modules.get("base")
                note = base._("The site blocked automated access (anti-bot protection)", lang) if base else ""
                fallback_query = f"{query}\n\n({note})" if note else query
                fallback = self._process_search_task(
                    query,
                    session_id,
                    user_id,
                    lang,
                    data.get("response_style", "neutral"),
                    task=task,
                    reasoning_query=fallback_query,
                )
                if fallback.get("status") == "queued":
                    self.logger.info(f"Crawl blocked by {url} — fell back to ordinary web search")
                    return fallback
                self.logger.warning(f"Crawl blocked by {url} and ordinary search failed too")
                return self._build_error_response(
                    session_id,
                    note or self.app.modules["base"]._("Web search failed", lang),
                    crawl_time,
                    lang,
                    diagnostic_topic="web_search",
                    task=task,
                    user_id=user_id,
                )
            return self._crawl_error(
                session_id,
                N_("Could not read any pages from {domain}"),
                lang,
                crawl_time,
                task=task,
                user_id=user_id,
                domain=urlsplit(url).hostname or url,
            )

        # Re-check the quota after the (possibly minutes long) crawl, before
        # anything is stored: the collected materials are discarded rather than
        # saved over the limit.
        quota_error_after = check_document_quota(user_id, excluded_doc_id=existing_doc_id, lang=lang)
        if quota_error_after:
            return self._crawl_error(
                session_id,
                N_("Document quota reached — the collected materials were not saved"),
                lang,
                crawl_time,
                task=task,
                user_id=user_id,
                diagnostic_topic=None,
            )

        self.app.logger.info(
            f"Crawl task: {len(pages)} pages, {sum(len(p.get('markdown', '')) for p in pages)} chars "
            f"from {url} in {crawl_time}s — storing document"
        )
        doc_id = self._store_crawl_document(user_id, url, pages, task)
        if not doc_id:
            return self._crawl_error(
                session_id,
                N_("Failed to save the collected materials"),
                lang,
                round(time.time() - start_time, 1),
                task=task,
                user_id=user_id,
                diagnostic_topic="documents_upload",
            )

        process_time = round(time.time() - start_time, 1)
        self.app.logger.info(f"Crawl task done in {process_time}s — requeueing reasoning over the corpus")
        if data.get("task_step_subtask"):
            # A Tasks-subsystem crawl step: the site material is indexed as the
            # user's document and the collected context IS the step result — no
            # reasoning continuation is re-queued (the plan's following llm
            # step composes the answer over this context). Success-path only:
            # the doc_id was stored above.
            self.app.logger.info(
                f"Crawl subtask {data.get('task_step_subtask')} stored document {doc_id} "
                f"({len(pages)} pages, {sum(len(p.get('markdown', '')) for p in pages)} chars)"
            )
            return {"status": "completed", "session_id": session_id, "response": self._crawl_context(pages)}
        return self._requeue_reasoning_task(
            query,
            session_id,
            user_id,
            lang,
            data.get("response_style", "neutral"),
            user_class=task.get("user_class", 2),
            rag_context=self._crawl_context(pages),
            rag_source="crawler",
        )

    def _process_history_task(
        self,
        query: str,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
        task: dict[str, Any] | None = None,
        current_message_id: int | None = None,
        current_session_id: str | None = None,
        history_message_chars: int = 20000,
        reasoning_query: str | None = None,
    ) -> dict[str, Any]:
        """Handle history-search request (router action_type='history').

        Searches the user's past conversations on the fast worker (CPU-only
        SQL ILIKE, no GPU/no embedding), then re-queues to the slow worker for
        reasoning model synthesis with the found fragments in the context.

        A wildcard query or a query with no direct matches gets a compact
        overview drawn from representative user messages across all sessions.
        """
        self.app.logger.info(
            f"Process history search task: query='{query[:120]}' lang={lang} user={user_id} session={session_id}"
        )

        from modules.history import format_history_context, get_history_overview, search_history

        history_start = time.time()
        try:
            if task:
                self._publish_stream_event(task, "task_progress", {"stage": "searching_history"})
            max_chars = self.app.config.get("HISTORY_MAX_RESULTS_CHARS", 5000)
            if query.strip() == "*":
                fragments = []
                history_context = ""
            else:
                fragments = search_history(
                    user_id,
                    query,
                    limit=self.app.config.get("HISTORY_SEARCH_LIMIT", 5),
                    exclude_message_id=current_message_id,
                    exclude_session_id=current_session_id,
                    max_message_chars=history_message_chars,
                )
                history_context = format_history_context(fragments, max_chars=max_chars)

            if not history_context:
                history_context = get_history_overview(
                    user_id,
                    exclude_message_id=current_message_id,
                    max_chars=max_chars,
                    exclude_session_id=current_session_id,
                )
                fragments = [{"session_title": "Conversation overview", "role": "user", "text": history_context}]
            if query.strip() == "*":
                reasoning_query = reasoning_query or "Summarize the user's previous conversations and main topics."
            if task and fragments:
                self._publish_stream_event(
                    task, "task_progress", {"stage": "searching_history", "results": len(fragments)}
                )
            history_time = round(time.time() - history_start, 1)
            if not history_context:
                self.app.logger.warning(
                    f"History search: no usable messages for '{query[:80]}' — falling back to plain reasoning"
                )
                return self._requeue_reasoning_task(
                    reasoning_query or query, session_id, user_id, lang, response_style, skip_rag=True
                )
            self.app.logger.info(
                f"History search: '{query[:60]}...' → {len(fragments)} matches, "
                f"{len(history_context)} chars — requeueing to slow worker ({history_time}s)"
            )
        except Exception as e:
            history_time = round(time.time() - history_start, 1)
            self.logger.error(f"History search failed: {e}")
            return self._requeue_reasoning_task(
                reasoning_query or query, session_id, user_id, lang, response_style, skip_rag=True
            )

        return self._requeue_reasoning_task(
            reasoning_query or query,
            session_id,
            user_id,
            lang,
            response_style,
            rag_context=history_context,
            rag_source="history",
        )

    def _process_rag_task_stream(
        self,
        task: dict[str, Any],
        query: str,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
    ) -> dict[str, Any]:
        """Handle explicit RAG request — search on fast worker, generation on slow worker.

        Performs RAG search (embedding + Qdrant) on the fast worker,
        then re-queues to the slow worker for reasoning model generation.
        When no relevant documents found (below threshold), falls back to reasoning model.
        """
        rag = self.app.modules.get("rag")
        if not rag or not rag.available:
            self.app.logger.warning("RAG not available — falling back to reasoning")
            return self._requeue_reasoning_task(
                query,
                session_id,
                user_id,
                lang,
                response_style,
                skip_rag=True,
            )

        # Step 1: RAG search only (embedding ~500MB — safe on fast worker)
        rag_context = ""
        rag_threshold = self.app.config.get("RAG_RELEVANCE_THRESHOLD_DEFAULT", 0.3)
        if task:
            self._publish_stream_event(task, "task_progress", {"stage": "searching_documents"})
        try:
            chunks, scores = rag.search(
                user_id,
                query,
                file_coverage=True,
                doc_ids=self._rag_scope((task or {}).get("data") or {}),
                lang=lang,
            )
            graph_section = getattr(rag, "last_graph_section", "") or ""
            if task and chunks:
                self._publish_stream_event(
                    task, "task_progress", {"stage": "searching_documents", "chunks": len(chunks)}
                )
            filtered = [(c, s) for c, s in zip(chunks, scores, strict=False) if s >= rag_threshold or c.get("coverage")]
            if filtered:
                from flask_babel import gettext as _

                with force_locale(lang):
                    source_label = _("Source")
                rag_context = format_rag_context([chunk for chunk, _score in filtered], source_label)
                self.app.logger.info(
                    f"RAG _process_rag_task_stream: {len(chunks)} raw, {len(filtered)} filtered (>={rag_threshold}), "
                    f"{len(rag_context)} chars — requeueing to slow worker"
                )
            else:
                self.app.logger.warning(
                    f"RAG _process_rag_task_stream: {len(chunks)} chunks but none above threshold {rag_threshold} "
                    f"for query: {query[:100]}... — falling back to reasoning"
                )
                return self._requeue_reasoning_task(
                    query,
                    session_id,
                    user_id,
                    lang,
                    response_style,
                    skip_rag=True,
                )
        except Exception as e:
            self.logger.error(f"RAG search failed: {e}")
            self.app.logger.warning(f"RAG search failed, falling back to reasoning: {e}")
            return self._requeue_reasoning_task(
                query,
                session_id,
                user_id,
                lang,
                response_style,
                skip_rag=True,
            )

        # Step 2: Re-queue to slow worker for reasoning model generation
        return self._requeue_reasoning_task(
            query,
            session_id,
            user_id,
            lang,
            response_style,
            rag_context=rag_context,
            rag_source="rag",
            graph_section=graph_section,
        )

    def _process_text_task(
        self,
        message_text: str,
        session_id: str,
        user_id: str,
        current_time_str: str,
        lang: str,
        response_style: str = "neutral",
        user_class: int = 2,
    ) -> dict[str, Any]:
        """Handle text request (non-streaming) — routes through base module router."""
        return self._route_text_action(
            message_text,
            session_id,
            user_id,
            current_time_str,
            lang,
            response_style,
            user_class=user_class,
            task=None,
            stream=False,
        )

    def _process_voice_dialog_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Route one voice-dialog turn through the three-layer voice triage.

        Layer 1 (dialog): the combined triage call already produced the short
        spoken reply, so no second LLM call is made. Layer 2 (time, reminder,
        FLAI help) executes a local action. Layer 3 (search, RAG, reasoning,
        media, camera, long jobs) publishes a prepared prelude phrase and hands
        the original text to the existing chat pipeline through the same queue.
        """
        from app.voice_dialog import normalize_voice_history, voice_gender_instruction
        from app.voice_triage import (
            build_triage_messages,
            is_long_handoff,
            parse_triage_json,
            pick_prelude,
            prelude_category,
            render_triage_system_prompt,
        )
        from modules.base import get_style_instruction

        session_id = task["session_id"]
        user_id = task["user_id"]
        lang = task.get("lang", "ru")
        request_data = task.get("data") or {}
        transcript = str(request_data.get("text") or "").strip()
        response_style = str(request_data.get("response_style") or "neutral")
        started = time.time()

        if not transcript:
            return self._build_error_response(
                session_id,
                self.app.modules["base"]._("No text to answer", lang=lang),
                0,
                lang,
                task=task,
                user_id=user_id,
            )

        config = getattr(self.app, "config", {})
        history_limit = int(config.get("VOICE_DIALOG_HISTORY_MESSAGES", 6) or 0)
        history_chars = int(config.get("VOICE_DIALOG_HISTORY_MSG_CHARS", 400) or 400)

        history: list[dict[str, str]] = []
        if history_limit > 0:
            try:
                raw_history = db.get_session_text_history(
                    session_id,
                    max_messages=max(history_limit * 2, history_limit + 1),
                    model_type="multimodal",
                    lang=lang,
                )
                history = normalize_voice_history(
                    raw_history,
                    limit=history_limit,
                    max_chars=history_chars,
                    exclude_id=request_data.get("current_message_id"),
                )
            except Exception as exc:  # noqa: BLE001 - history is optional, not the turn
                self.app.logger.warning(f"voice dialog: history read failed: {exc}")

        now_for_prompt = get_current_time_in_timezone_for_db(self.app) or get_current_time_in_timezone(self.app) or ""
        system_prompt = render_triage_system_prompt(
            lang,
            combined=True,
            current_time_str=now_for_prompt,
            style_instruction=get_style_instruction(lang, response_style),
            voice_gender_instruction=voice_gender_instruction(lang, request_data.get("voice_gender")),
        )
        messages = build_triage_messages(system_prompt, transcript, history)
        llamacpp = self.app.modules["base"].llamacpp

        try:
            raw_answer = llamacpp.chat(
                messages,
                model_type="multimodal",
                lang=lang,
                validate=False,
                temperature=0.1,
                response_format={"type": "json_object"},
            )
        except Exception as exc:  # noqa: BLE001 - return a localized error, don't leak str(e)
            self.app.logger.error(f"voice dialog triage failed: {exc}", exc_info=True)
            raw_answer = ""

        try:
            if not isinstance(raw_answer, str):
                raise ValueError("triage answer is not text")
            decision = parse_triage_json(raw_answer, combined=True)
        except Exception as exc:  # noqa: BLE001 - malformed model JSON falls back safely
            self.app.logger.warning(f"voice dialog triage parse failed: {exc}; raw={str(raw_answer)[:200]!r}")
            return self._build_error_response(
                session_id,
                self.app.modules["base"]._("Failed to get an answer from the model", lang=lang),
                round(time.time() - started, 1),
                lang,
                task=task,
                user_id=user_id,
            )

        model_name = self._get_model_name("multimodal") or "unknown"

        def finish(reply_text: str, *, is_error: bool = False) -> dict[str, Any]:
            text = str(reply_text or "").strip()
            if not text:
                return self._build_error_response(
                    session_id,
                    self.app.modules["base"]._("Model returned empty response", lang=lang),
                    round(time.time() - started, 1),
                    lang,
                    task=task,
                    user_id=user_id,
                )
            process_time = round(time.time() - started, 1)
            result = self._save_and_respond(
                session_id,
                text,
                model_name,
                process_time,
                is_error=is_error,
                extra={"model_type": "multimodal"},
                response_style=response_style,
                user_id=user_id,
            )
            if result.get("status") != "queued" and "session_id" not in result:
                result["session_id"] = session_id
            return result

        if decision.action == "dialog":
            return finish(decision.reply)

        if decision.action == "time":
            time_text = get_current_time_in_timezone(self.app, lang=lang)
            if not time_text:
                time_text = self.app.modules["base"]._("Current time unavailable", lang=lang)
            return finish(time_text)

        if decision.action == "reminder":
            from app.tools import _exec_schedule_reminder

            reminder_text = _exec_schedule_reminder(
                {"app": self.app, "lang": lang, "user_id": user_id},
                when=decision.when,
                text=decision.text,
            )
            reminder_text = str(reminder_text or "").strip()
            if not reminder_text.startswith("⚠️"):
                reminder_text = reminder_text.lstrip("🔔 ").strip()
            return finish(reminder_text, is_error=reminder_text.startswith("⚠️"))

        if decision.action == "flai_help":
            from app.voice_help import voice_help_answer

            return finish(
                voice_help_answer(
                    transcript,
                    decision.query,
                    lang=lang,
                    login=user_id,
                    app=self.app,
                )
            )

        # Layer 3: prelude phrase + hand the original request to the normal chat
        # pipeline. The queue worker is single-lane, so the new task starts after
        # this handler returns; the client receives the prelude and requeue id
        # before the new task's first token.
        category = prelude_category(decision.action)
        handoff = is_long_handoff(decision.action)
        recent: list[str] = []
        recent_key = f"voice_dialog:preludes:{user_id}"
        try:
            recent = [str(item) for item in (self.redis.lrange(recent_key, 0, 1) or [])]
        except Exception:  # noqa: BLE001 - Redis helper is best-effort
            recent = []
        prelude = pick_prelude(lang, response_style, category, recent=recent)
        if prelude:
            try:
                pipe = self.redis.pipeline()
                pipe.lpush(recent_key, prelude)
                pipe.ltrim(recent_key, 0, 1)
                pipe.expire(recent_key, 3600)
                pipe.execute()
            except Exception:  # noqa: BLE001 - repetition avoidance is cosmetic
                pass
            self._publish_stream_event(
                task,
                "voice_prelude",
                {"text": prelude, "category": category, "handoff": bool(handoff)},
            )

        user_message_id = request_data.get("current_message_id") or request_data.get("answer_parent_id")
        chat_data = {
            "type": "text",
            "text": transcript,
            "current_message_id": user_message_id,
            "answer_parent_id": user_message_id,
            "preview": transcript[:50],
            "response_style": response_style,
            "stream": True,
        }
        new_request_id, _position = self.add_request(
            user_id,
            session_id,
            chat_data,
            int(task.get("user_class", 2)),
            lang=lang,
        )
        return {
            "status": "queued",
            "request_id": new_request_id,
            "voice_prelude": prelude,
            "voice_handoff": bool(handoff),
            "session_id": session_id,
            "transcript": transcript,
        }

    def _process_text_task_stream(
        self,
        task: dict[str, Any],
        message_text: str,
        session_id: str,
        user_id: str,
        current_time_str: str,
        lang: str,
        response_style: str = "neutral",
    ) -> dict[str, Any]:
        """Handle text request with streaming for the final LLM response."""
        return self._route_text_action(
            message_text,
            session_id,
            user_id,
            current_time_str,
            lang,
            response_style,
            user_class=task.get("user_class", 2),
            task=task,
            stream=True,
        )

    def _route_text_action(
        self,
        message_text: str,
        session_id: str,
        user_id: str,
        current_time_str: str,
        lang: str,
        response_style: str,
        user_class: int,
        task: dict[str, Any] | None,
        stream: bool,
    ) -> dict[str, Any]:
        """Shared text-request dispatcher — single router call, then route.

        Streaming and non-streaming paths keep their historical differences:
        non-streaming handles simple/remember/unknown queries through a lean
        chat prompt; streaming has explicit remember handling and streams the
        final LLM answer.
        """
        # Synthetic task for legacy non-streaming paths that never receive one
        effective_task = task or {"id": uuid.uuid4().hex, "user_id": user_id, "session_id": session_id}

        # The per-request usage account was opened in _process_request (covers
        # every task type); the router call below and every LLM call in the
        # generation phase accumulate against it, and _save_and_respond consumes
        # the totals.

        router_start = time.time()
        if task:
            self._publish_stream_event(task, "task_progress", {"stage": "routing"})
        current_message_id = (task or {}).get("data", {}).get("current_message_id")
        # The classifier cannot see the panel selection, and the library digest
        # only names the newest files: a question about an older CV was routed to
        # a web search (and answered about a namesake) while the document the
        # user had ticked held the answer. Name the attached documents here.
        attached_names: list[str] = []
        for doc_id in ((task or {}).get("data") or {}).get("doc_ids") or []:
            doc = db.get_readable_document(str(doc_id), user_id)
            if doc and doc.get("filename"):
                attached_names.append(str(doc["filename"]))
        recent_context = self.app.modules["base"].build_router_context(
            session_id,
            user_id,
            message_text,
            lang,
            exclude_message_id=current_message_id,
            marker_hints=not self.app.modules["base"].KERNEL_ENABLED,
            attached_docs=attached_names,
        )
        router_result = self.app.modules["base"].process_message(
            message_text,
            current_time_str,
            lang=lang,
            session_id=session_id,
            response_style=response_style,
            user_id=user_id,
            recent_context=recent_context,
        )
        router_time = round(time.time() - router_start, 1)

        if "error" in router_result:
            router_status = self._request_error_status(str(router_result["error"]), lang)
            return self._build_error_response(
                session_id,
                router_result["error"],
                router_time,
                lang,
                http_status=router_status,
                diagnostic_topic="models" if router_status is None else None,
                task=task,
                user_id=user_id,
            )

        action_type = router_result["action"]
        query = router_result["query"]

        if action_type == "reasoning_web":
            # Complex follow-up that also needs fresh internet data: collect web
            # results on the fast worker, then reason over them with the session
            # history. A degraded search degrades to plain reasoning.
            search_result = self._process_search_task(
                query,
                session_id,
                user_id,
                lang,
                response_style,
                task=task,
                graceful=True,
                reasoning_query=message_text,
            )
            if search_result.get("status") == "queued":
                return search_result
            self.app.logger.warning(
                f"reasoning_web: web search unavailable for '{query[:80]}' — falling back to plain reasoning"
            )
            return self._requeue_reasoning_task(
                message_text, session_id, user_id, lang, response_style, user_class=user_class, skip_rag=True
            )
        if action_type == "history":
            # Question about what was discussed earlier: search the user's past
            # conversations on the fast worker, then reason over the fragments.
            # No matches degrade to plain reasoning.
            return self._process_history_task(
                query,
                session_id,
                user_id,
                lang,
                response_style,
                task=task,
                current_message_id=current_message_id,
                current_session_id=session_id,
                history_message_chars=self.app.config.get("HISTORY_MAX_MESSAGE_CHARS", 20000),
                reasoning_query=message_text,
            )
        if action_type == "reasoning":
            return self._requeue_reasoning_task(
                query, session_id, user_id, lang, response_style, user_class=user_class, skip_rag=True
            )
        if action_type == "image":
            task_images = (task or effective_task).get("data", {}).get("images")
            return self._requeue_image_task(
                query, session_id, user_id, lang, response_style, user_class=user_class, images=task_images
            )
        if action_type == "video":
            task_data = (task or effective_task).get("data", {})
            video_path = str(task_data.get("video_path") or "")
            soundtrack_path = str(task_data.get("soundtrack_path") or "")
            if video_path and soundtrack_path:
                # The message already carries the clip and its score: combine
                # them instead of rendering a different clip.
                return self._requeue_media_mux_task(
                    video_path,
                    soundtrack_path,
                    session_id,
                    user_id,
                    lang,
                    response_style=response_style,
                    user_class=user_class,
                )
            return self._requeue_video_task(
                query,
                session_id,
                user_id,
                lang,
                response_style,
                user_class=user_class,
                soundtrack_path=soundtrack_path or None,
            )
        if action_type == "camera":
            if stream:
                return self._process_camera_task_stream(
                    task or effective_task,
                    query,
                    session_id,
                    user_id,
                    message_text,
                    current_time_str,
                    lang,
                    response_style,
                )
            return self._process_camera_task(
                query, session_id, user_id, message_text, current_time_str, lang, response_style, task=task
            )
        if action_type == "rag":
            if stream:
                return self._process_rag_task_stream(
                    task or effective_task, query, session_id, user_id, lang, response_style
                )
            return self._process_rag_task(query, session_id, user_id, lang, response_style, task=task)
        if action_type == "search":
            return self._process_search_task(
                query, session_id, user_id, lang, response_style, task=task, reasoning_query=message_text
            )
        if action_type == "crawl":
            # Deep site study: the crawl runs on the dedicated crawl executor
            # (CPU-only HTTP; the GPU lock is taken only for the indexing phase),
            # which stores the collected pages as a document and re-queues the
            # reasoning model over them. The address comes from the user's own
            # message, not from the router's rewritten query, which may drop it;
            # `query` stays the reasoning handoff.
            return self._requeue_crawl_task(
                query,
                session_id,
                user_id,
                lang,
                response_style,
                user_class=user_class,
                url=self._extract_first_url(message_text),
            )

        if stream:
            # Explicit remember request — process through LLM and save to SLM
            if action_type == "remember":
                return self._process_remember_task(
                    task or effective_task,
                    query,
                    current_time_str,
                    session_id,
                    user_id,
                    lang,
                    response_style,
                )
            # Simple query: chat model with tool calling support
            if action_type == "none":
                # The router echoes the request after its marker and can truncate
                # the tail. For an audio message that tail carries the transcript
                # and the attachment marker: a request was answered with "there is
                # no attached audio" twice because the chat never saw them.
                chat_query = query
                original = str(((task or effective_task).get("data") or {}).get("text") or "")
                if original and len(original) > len(chat_query):
                    chat_query = original
                # The voice context and the attachment note are answering
                # evidence; the router never sees either, so the intent still
                # comes from the transcript alone.
                request_payload = (task or effective_task).get("data") or {}
                for key in ("voice_context", "audio_note"):
                    addition = str(request_payload.get(key) or "")
                    if addition:
                        chat_query = f"{chat_query}\n\n{addition}"
                # The kernel picked the tool; a model that then "answers" without
                # calling it produced "there is no attached audio" twice. Run the
                # decision instead of asking for it again.
                from app.tools import execute_tool

                # Only a typed instruction can ask for cleaning. A voice message
                # has no typed text, and the kernel still names the tool for it —
                # running it there isolated a recording nobody asked to clean.
                current = task or effective_task
                data = current.get("data") or {}
                if "isolate_voice" in tuple(router_result.get("tools") or ()) and str(
                    data.get("display_text") or ""
                ).strip():
                    answer = execute_tool(
                        "isolate_voice",
                        {},
                        {
                            "app": self.app,
                            "user_id": user_id,
                            "lang": lang,
                            "message_text": data.get("text", ""),
                            "user_class": current.get("class", current.get("user_class", 100)),
                            "current_message_id": data.get("current_message_id"),
                            "current_session_id": session_id,
                            "display_text": data.get("display_text"),
                        },
                    )
                    # The sentence is fixed, so the style does not shape it: an
                    # emoji in the header would claim a style the text ignores.
                    return self._save_and_respond(
                        session_id,
                        answer,
                        self._get_model_name("multimodal") or "system",
                        router_time,
                        response_style="",
                    )
                return self._process_chat_with_tools(
                    task or effective_task,
                    chat_query,
                    current_time_str,
                    session_id,
                    user_id,
                    lang,
                    response_style,
                    expose_tools=True,
                    tool_selection=router_result.get("tools"),
                    use_memory=router_result.get("memory"),
                    skills=tuple(router_result.get("skills") or ()),
                )
            # Unknown action — safe fallback that still avoids a second router call
            return self._save_and_respond(
                session_id,
                query,
                self._get_model_name("multimodal") or "unknown",
                router_time,
                extra={"model_type": "multimodal"},
                response_style=response_style,
                user_id=user_id,
            )

        # Non-streaming path (legacy behaviour): simple, remember and unknown
        # actions all go through the lean chat prompt without tool instructions.
        # Tool definitions stay exposed so calculator/time tools remain usable.
        return self._process_chat_with_tools(
            task=effective_task,
            query=query,
            current_time_str=current_time_str,
            session_id=session_id,
            user_id=user_id,
            lang=lang,
            response_style=response_style,
            stream=False,
            include_tools=False,
            expose_tools=True,
            tool_selection=router_result.get("tools"),
            use_memory=router_result.get("memory"),
            skills=tuple(router_result.get("skills") or ()),
        )

    def _sanitize_tool_service_text(self, text: str) -> str:
        """Remove pseudo-service tool output that the small chat model sometimes
        fabricates (e.g. "Operation: get_current_time\\nResult: 14:28:51...")
        instead of answering directly. Retains the actual result content."""
        if not text:
            return text
        # Match "Operation: <tool>" optionally followed by "Result: <value>"
        # and strip the prefixes, keeping only the meaningful value(s).
        lines = text.splitlines()
        cleaned = [
            line
            for line in lines
            if not re.match(r"^\s*(Операция|Результат|Инструмент|Operation|Result|Tool)\s*[:：]", line)
        ]
        cleaned_text = "\n".join(cleaned).strip()
        return cleaned_text if cleaned_text else text

    def _preload_skills(self, messages: list[dict[str, Any]], skills: tuple[str, ...], lang: str) -> list[str]:
        """Load the kernel's skills as instructions for this request.

        The body goes into the system prompt, not into a synthetic tool exchange.
        Measured: as a finished assistant/tool pair the model reads the turn as
        "a tool has already run" and answers from memory — the research skill
        loaded that way produced a confidently wrong rate with no search at all.
        As instructions ahead of the question the model still reaches for the
        tools the skill names.
        """
        if not skills:
            return []
        from app.skills import activate

        bodies: list[str] = []
        for name in skills:
            body = activate(name, lang)
            if not body:
                self.logger.warning(f"skill {name!r} was selected but is not installed")
                continue
            bodies.append(body)
            self.logger.info(f"skill {name!r} loaded for this request ({len(body)} chars)")
        if not bodies:
            return []
        block = "\n\n".join(bodies)
        if messages and messages[0].get("role") == "system":
            messages[0]["content"] = f"{messages[0]['content']}\n\n{block}"
        else:
            messages.insert(0, {"role": "system", "content": block})
        return bodies

    # A tool round appends the assistant call and its result verbatim. Measured
    # 2026-11-27: three rounds of a 20 KB drawing pushed one prompt to 65 049
    # tokens inside a 24 576 window — llama-server truncated it, the model lost
    # the instructions, and the answer ended mid-tag. The window is the contract.
    TOOL_HISTORY_SHARE = 0.6
    TOOL_MESSAGE_MAX_CHARS = 12000

    def _bound_tool_context(self, messages: list[dict[str, Any]], lang: str) -> None:
        """Shorten oversized tool-round payloads so the next round fits the model window."""
        from .utils import estimate_tokens

        config = get_model_config("multimodal") or {}
        context_length = int(config.get("context_length") or 8192)
        budget = max(2048, int(context_length * self.TOOL_HISTORY_SHARE))
        note = "\n… [truncated: the payload did not fit the context window]"

        def shorten(text: str) -> str:
            if len(text) <= self.TOOL_MESSAGE_MAX_CHARS:
                return text
            return text[: self.TOOL_MESSAGE_MAX_CHARS - 2000] + note + text[-2000:]

        total = 0
        for message in messages:
            # Only the tool round is bounded here. The system message carries the
            # whole conversation history and the person's own message is the
            # request: shortening either cut the page a follow-up had to change
            # out of the prompt, and the model answered with the marker instead
            # (measured 2026-12-08: a 29 739-character system prompt was cut to
            # 10 000 + 2 000 characters and the answer was a placeholder).
            if message.get("role") not in ("assistant", "tool"):
                continue
            content = message.get("content")
            if isinstance(content, str):
                message["content"] = shorten(content)
                total += estimate_tokens(message["content"], "multimodal", lang)
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                arguments = function.get("arguments")
                if not isinstance(arguments, str) or len(arguments) <= self.TOOL_MESSAGE_MAX_CHARS:
                    continue
                # The arguments are a JSON string and llama-server re-parses every
                # call in the history: cutting them as text left a broken string and
                # the next request was refused with "Failed to parse tool call
                # arguments as JSON" in 3 ms (measured 2026-12-10, a 14 KB page in
                # one write_document call). The long values are replaced instead, so
                # what the call was stays readable and the JSON stays valid.
                function["arguments"] = _bounded_arguments(arguments)
                total += estimate_tokens(function["arguments"], "multimodal", lang)

        # Oldest tool results first: the newest one is what the answer stands on,
        # so it is never the one dropped.
        last_tool = max((i for i, m in enumerate(messages) if m.get("role") == "tool"), default=-1)
        for index, message in enumerate(messages):
            if total <= budget:
                break
            if message.get("role") != "tool" or index == last_tool:
                continue
            content = str(message.get("content") or "")
            if len(content) < 200:
                continue
            total -= estimate_tokens(content, "multimodal", lang)
            message["content"] = "[the tool result was left out: it did not fit the context window]"
            total += estimate_tokens(message["content"], "multimodal", lang)
        if total > budget:
            self.logger.warning(
                f"tool loop: the prompt is still ~{total} tokens against a {budget}-token budget"
            )

    def _run_tool_calls(
        self,
        task: dict[str, Any],
        messages: list[dict[str, Any]],
        tool_calls: list[dict[str, Any]],
        user_id: str,
        lang: str,
        assistant_content: str = "",
        log_label: str = "Tool call",
        loop_guard: ToolCallLoopGuard | None = None,
        session: ChatSession | None = None,
        outcomes: list[tuple[str, str]] | None = None,
        truncated: bool = False,
        allowed_tools: set[str] | frozenset[str] | None = None,
    ) -> str:
        """Execute tool calls and append assistant/tool messages to history.

        Publishes tool_call/tool_result stream events. Returns the last raw
        tool result so the caller can use it as a fallback answer.
        """
        if session is None:
            session = ChatSession(
                messages=messages,
                is_cancelled=lambda: False,
                publish=lambda event, payload: self._publish_stream_event(task, event, payload),
                report_stage=lambda stage: self._publish_stream_event(task, "task_progress", {"stage": stage}),
            )
        schemas = {item["function"]["name"]: item["function"].get("parameters") for item in get_tool_definitions(lang)}
        parsed_calls = [
            (
                tc,
                parse_tool_arguments(
                    tc.get("function", {}).get("arguments", "{}"),
                    schemas.get(tc.get("function", {}).get("name", "")),
                ),
            )
            for tc in tool_calls
        ]
        # An unparsable call must not enter the transcript as it is: llama-server
        # re-parses every tool call in the history, so one malformed one makes the
        # whole conversation fail with the same error on every later round, and the
        # retry without tools cannot help because the poison is in the messages.
        # The call is kept (the model must see that it was rejected) with empty
        # arguments, which are valid JSON.
        session.append_assistant(assistant_content, transcript_safe_calls(tool_calls, schemas))
        last_tool_result = ""
        for tc, (arguments, usable) in parsed_calls:
            tc_id = tc.get("id", "")
            func = tc.get("function", {})
            tool_name = func.get("name", "")
            if not usable:
                # An unparsable call used to run with {} — a search with an empty
                # query, which teaches the model nothing about what went wrong.
                self.logger.warning(f"{log_label}: {tool_name} arguments are not valid JSON, rejecting the call")
                rejection = invalid_arguments_message(lang, tool_name, truncated)
                session.append_tool(tc_id, rejection)
                session.report_tool_result(tool_name, rejection)
                continue
            if allowed_tools is not None and tool_name not in allowed_tools:
                # A model can name a tool that was not in this turn's catalogue
                # (measured 2026-12-19: generate_music for "can you draw me?").
                # Only what was advertised may run, regardless of the catalogue.
                self.logger.warning(f"{log_label}: {tool_name} was not offered for this turn, refusing the call")
                rejection = unavailable_tool_message(lang, tool_name)
                session.append_tool(tc_id, rejection)
                session.report_tool_result(tool_name, rejection)
                continue
            if loop_guard is not None and not loop_guard.check(tool_name, arguments, schemas.get(tool_name)):
                self.logger.warning(f"{log_label}: {tool_name} repeated with the same arguments, refusing the call")
                session.append_tool(tc_id, repeated_call_message(lang))
                session.report_tool_result(tool_name, repeated_call_message(lang))
                continue

            session.report_tool_call(tool_name, arguments)
            self.logger.info(f"{log_label}: {tool_name}({arguments})")

            stage = tool_stage(tool_name, arguments)
            if stage:
                session.report_stage(stage)

            tool_context = {
                "app": self.app,
                "user_id": user_id,
                "lang": lang,
                # The queue task id lets the help check exclude the request that
                # is running it from the queue/lock snapshot (self-diagnostics
                # used to report the current chat as another busy task).
                "task_id": task.get("id"),
                # The network tools compare their argument against what the user
                # actually typed: a small model merges neighbouring words into a
                # host name (measured: prits.ru -> pritns.ru next to a phrase about
                # name servers).
                "message_text": (task.get("data") or {}).get("text", ""),
                "user_class": task.get("class", task.get("user_class", 100)),
                "current_message_id": (task.get("data") or {}).get("current_message_id"),
                "current_session_id": task.get("session_id"),
                "display_text": (task.get("data") or {}).get("display_text"),
                "response_style": (task.get("data") or {}).get("response_style", "neutral"),
            }
            tool_result = execute_tool(tool_name, arguments, tool_context)
            last_tool_result = tool_result
            if outcomes is not None:
                # What the caller needs to know is whether a file was really
                # written: the answer text alone said "saved as X" after four
                # refusals (measured 2026-11-28).
                outcomes.append((tool_name, tool_result))

            self.logger.info(f"Tool result: {tool_result[:200]}")
            session.report_tool_result(
                tool_name, tool_result[:200] + "..." if len(tool_result) > 200 else tool_result
            )
            session.append_tool(tc_id, tool_result)
        return last_tool_result

    def _process_chat_with_tools(
        self,
        task: dict[str, Any],
        query: str,
        current_time_str: str,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
        stream: bool = True,
        include_tools: bool = True,
        expose_tools: bool | None = None,
        tool_selection: tuple[str, ...] | None = None,
        use_memory: bool | None = None,
        skills: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Chat model with tool calling loop.

        Calls the chat model with tools. If the model returns tool_calls,
        executes them and feeds results back. Repeats until the model
        returns a final content response (max MAX_TOOL_ITERATIONS rounds).

        ``include_tools`` controls whether tool/time_calc instructions are
        included in the system prompt.
        ``expose_tools`` controls whether tool definitions are passed to the
        model.  If None, defaults to ``include_tools``.
        """
        from modules.base import get_style_instruction, response_language_name

        base = self.app.modules["base"]
        llamacpp = base.llamacpp
        stream_start = time.time()

        # Build system + user messages for tool calling
        response_language = response_language_name(lang)
        # The kernel may have decided this message needs no long-term memory at
        # all ("what time is it"); skipping the recall saves a daemon round trip
        # and the facts it would have injected. None keeps the old behaviour.
        from .kernel import memory_is_skipped

        context_str = base._get_context_for_model(  # noqa: SLF001
            session_id,
            "multimodal",
            query,
            lang,
            user_id=user_id,
            skip_slm=memory_is_skipped(use_memory),
            user_name=self._user_name_for_task(task),
        )
        try:
            from app.session_images import format_session_images_section, list_session_images

            images_section = format_session_images_section(list_session_images(session_id, user_id), lang)
        except Exception as exc:  # noqa: BLE001 - an image list failure must not lose the answer
            self.logger.warning("chat: session image list failed: %s", exc)
            images_section = ""
        if images_section:
            context_str = f"{context_str}\n\n{images_section}".strip()
        style_instruction = get_style_instruction(lang, response_style)

        # System prompt from language-specific templates:
        # chat.template — with tool usage rules, chat_simple.template — without.
        chat_template = "chat.template" if include_tools else "chat_simple.template"
        system_content = format_prompt(
            chat_template,
            {
                "response_language": response_language,
                "style_instruction": style_instruction,
                "current_time_str": current_time_str,
                "context_str": context_str,
            },
            lang=lang,
        )
        if not system_content:
            return self._build_error_response(
                session_id,
                self.app.modules["base"]._("Error loading prompt template", lang),
                round(time.time() - stream_start, 1),
                lang,
                diagnostic_topic="models",
                task=task,
                user_id=user_id,
            )

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": query},
        ]
        # A dictated message has no typed request (``display_text`` is present
        # and empty), and the kernel still names the cleaning tool for it —
        # offered alone, the model calls it. Hide it there, but leave a normal
        # web/API turn's kernel selection intact.
        tools = _chat_tools_for_turn(
            task,
            tool_selection,
            lang,
            expose_tools=expose_tools if expose_tools is not None else include_tools,
        )
        # A skill the request kernel selected is loaded before the first round:
        # the body arrives as a tool result, exactly as if the model had called
        # `activate_skill` itself, so the instructions are in the transcript and
        # the transport cannot fail. Measured: asked to call the tool on its own,
        # the small model answers with a plain search instead.
        loaded_skills: list[str] = self._preload_skills(messages, skills, lang)
        self._publish_context_estimate(task, messages, tools, lang)

        session = ChatSession(
            messages=messages,
            is_cancelled=lambda: self._is_task_cancelled(task["id"]),
            publish=lambda event, payload: self._publish_stream_event(task, event, payload),
            report_stage=lambda stage: self._publish_stream_event(task, "task_progress", {"stage": stage}),
            on_token=lambda text: self._publish_stream_token(task, text),
        )

        # The multimodal model answers directly here: show "Thinking..." until
        # the first stream_token (auto-removed) so slow CPU generations are not
        # silent. Non-streaming paths have no token to clear the stage — skip.
        if stream and task:
            session.report_stage("reasoning_thinking")

        # One guard per turn: a legitimate repeat in a later turn must not be
        # blocked by a count collected in an earlier one.
        tool_guard = ToolCallLoopGuard()
        # The label only changes for a call the model printed as text; the loop
        # hands the caller one kind of turn either way.
        current_label = {"value": "Tool call"}
        announced: dict[str, str] = {}

        def on_tool_call_started(tool_name: str, arguments: str = "") -> bool:
            # The model spends most of a document request composing the call
            # itself: the SVG in the previous round took 25 s before the tool
            # ran for 0.6 s. The name arrives in the first delta and the format
            # a moment later, so the stage is announced there — and refined to
            # the drawing as soon as the format is readable. True means "the
            # label is final", and the client stops asking.
            stage = tool_stage_from_prefix(tool_name, arguments)
            if stage is None:
                return False
            if announced.get(tool_name) != stage:
                announced[tool_name] = stage
                session.report_stage(stage)
            if tool_name == "write_document":
                # Keep asking until the format is readable: a drawing must replace
                # the generic label rather than never appear.
                return bool(_FORMAT_IN_STREAM.search(arguments or ""))
            return True

        def generate(round_tool_choice: str | dict[str, Any] | None) -> Turn:
            if recovered_page["content"] and not recovered_page["served"]:
                # The page is already written; the only thing left is to hand it
                # over. Asking the model again is what produced the malformed
                # retry (measured 2026-12-07).
                recovered_page["served"] = True
                block = "```html\n" + recovered_page["content"].strip() + "\n```"
                if stream:
                    for offset in range(0, len(block), 4000):
                        session.on_token(block[offset : offset + 4000])
                return Turn(text=block)
            self._bound_tool_context(messages, lang)
            if not stream:
                response = llamacpp.chat(
                    messages,
                    model_type="multimodal",
                    lang=lang,
                    tools=tools,
                    tool_choice=round_tool_choice,
                )
                if isinstance(response, str):
                    if self._is_llm_error_string(response):
                        return Turn(error=response)
                    parsed_tool_call = self._try_parse_text_tool_call(response)
                    if parsed_tool_call:
                        # The assistant message carries no prose: the JSON it
                        # printed is the call, not an answer.
                        current_label["value"] = "Tool call (text-parsed)"
                        return Turn(tool_calls=[parsed_tool_call])
                    return Turn(text=response)
                if isinstance(response, dict) and response.get("tool_calls"):
                    return Turn(text=response.get("content") or "", tool_calls=response["tool_calls"])
                return Turn(text=response if isinstance(response, str) else str(response))

            iteration_text = ""
            error_detected = False
            stream_tool_calls: list[dict[str, Any]] | None = None
            leak_filter = LeakedCallFilter()
            svg_filter = SvgBlockFilter()
            loop_check_at = 0
            for chunk in llamacpp.chat_stream(
                messages,
                model_type="multimodal",
                lang=lang,
                tools=tools,
                tool_choice=round_tool_choice,
                tool_call_started=on_tool_call_started,
            ):
                if isinstance(chunk, dict):
                    if chunk.get("type") == "tool_calls":
                        stream_tool_calls = chunk["tool_calls"]
                        round_meta["truncated"] = chunk.get("finish_reason") == "length"
                    break
                iteration_text += chunk
                if not error_detected:
                    if self._is_llm_error_string(iteration_text):
                        error_detected = True
                    else:
                        visible = leak_filter.feed(chunk)
                        if visible:
                            visible = svg_filter.feed(visible)
                            if visible:
                                session.on_token(visible)
                            elif svg_filter.suppressed and announced.get("svg_block") != "creating_svg":
                                announced["svg_block"] = "creating_svg"
                                session.report_stage("creating_svg")
                if self._is_task_cancelled(task["id"]):
                    break
                # The repetition guard used to be reasoning-only. Measured: a chat
                # answer built an HTML scene with duplicated trees, walked its x
                # coordinate to 9 300 and streamed until the token cap — the user
                # watched it loop. Cutting the stream is what ends that.
                if len(iteration_text) - loop_check_at >= 400:
                    loop_check_at = len(iteration_text)
                    cutoff = _repetition_cutoff(iteration_text)
                    if cutoff is not None:
                        self.logger.warning(f"Chat stream cut at a repetition loop ({cutoff} chars)")
                        iteration_text = iteration_text[:cutoff].rstrip()
                        break
                if leak_filter.leaked:
                    # The model started printing the call as text — measured, a whole
                    # SVG inside an escaped parameter. The rest is noise the user must
                    # not watch, and stopping here is what ends the "hang".
                    break
            if not error_detected:
                if not leak_filter.leaked:
                    tail = leak_filter.flush()
                    if tail:
                        tail = svg_filter.feed(tail)
                        if tail:
                            session.on_token(tail)
                # The svg filter holds its last characters to catch a fence split
                # across chunks. They must be released on every exit path: a leaked
                # call left the last word truncated on screen while the tool ran
                # (measured 2026-11-27).
                rest = svg_filter.flush()
                if rest:
                    session.on_token(rest)
            if error_detected:
                return Turn(error=iteration_text)
            if leak_filter.leaked:
                calls, remaining = parse_leaked_tool_calls(iteration_text)
                self.logger.warning(
                    f"Tool call printed as text: recovered {[c['function']['name'] for c in calls]}"
                )
                if not stream_tool_calls and calls:
                    return Turn(text=remaining, tool_calls=calls)
                return Turn(text=remaining, tool_calls=stream_tool_calls or [])
            return Turn(text=iteration_text, tool_calls=stream_tool_calls or [])

        # Every executed call, in order, so the turn can tell whether a file
        # really reached the library before the answer claims one did.
        executed_calls: list[tuple[str, str]] = []
        # A refused HTML write already holds the page; deliver it as a block
        # instead of letting the model retry a call llama-server cannot parse.
        recovered_page: dict[str, Any] = {"content": "", "served": False}
        # True when the round that produced the tool calls stopped at the output
        # limit — the call's JSON is cut, and repeating it cannot succeed.
        round_meta: dict[str, bool] = {"truncated": False}

        # What the model may actually call this turn. ``tools`` is None when the
        # tool definitions were not exposed at all: then no call is offered.
        allowed_tool_names = frozenset(
            str(item.get("function", {}).get("name") or "")
            for item in (tools or [])
            if item.get("function", {}).get("name")
        )

        def execute(tool_calls: list[dict[str, Any]], assistant_content: str) -> str:
            label = current_label["value"]
            current_label["value"] = "Tool call"
            result = self._run_tool_calls(
                task,
                messages,
                tool_calls,
                user_id,
                lang,
                assistant_content=assistant_content,
                log_label=label,
                loop_guard=tool_guard,
                session=session,
                outcomes=executed_calls,
                truncated=round_meta["truncated"],
                allowed_tools=allowed_tool_names,
            )
            page = _refused_html_page(tool_calls, result)
            if page and not recovered_page["content"]:
                recovered_page["content"] = page
                self.logger.info("chat: recovered an HTML page from a refused write_document call")
            self.logger.info(
                f"Tool calling round: executed {len(tool_calls)} tools: "
                f"{[tc.get('function', {}).get('name', '?') for tc in tool_calls]}"
            )
            return result

        def refuse_tool_calls() -> None:
            # Tools were withdrawn; a server that ignores tool_choice can still
            # send one. Running it would only burn a call the loop has no room
            # for. Dropping the raw result matters: without this the turn would
            # end by showing the tool output as the answer.
            self.logger.warning("Tool calls returned on the final round despite tool_choice=none")
            session.report_tool_result("", cap_reached_message(lang))

        # The kernel may narrow the catalogue to a single tool; the model still
        # sometimes answers in prose instead of calling it (measured 2026-12-02:
        # the reply said the music was being created, with no generate_music
        # call and no task queued).
        force_tool = tools[0]["function"]["name"] if tools and len(tools) == 1 else None
        loop_result = run_tool_loop(
            max_iterations=MAX_TOOL_ITERATIONS,
            generate=generate,
            execute=execute,
            is_cancelled=lambda: self._is_task_cancelled(task["id"]),
            on_final_round=refuse_tool_calls,
            on_cancelled=lambda: session.publish("stream_cancelled", {}),
            force_tool=force_tool,
        )
        if loop_result.error:
            saved_answer = _saved_file_answer(executed_calls)
            if not saved_answer:
                loop_status = self._request_error_status(str(loop_result.error), lang)
                return self._build_error_response(
                    session_id,
                    loop_result.error,
                    round(time.time() - stream_start, 1),
                    lang,
                    http_status=loop_status,
                    diagnostic_topic="models" if loop_status is None else None,
                    task=task,
                    user_id=user_id,
                )
            # The file reached the library before the round failed: saying it was
            # not created would be false, so the writer's own result is the answer.
            self.logger.warning(
                f"chat: the round failed after a file was written — answering with the writer's result "
                f"({str(loop_result.error)[:200]})"
            )
            loop_result = LoopResult(
                text=saved_answer,
                last_tool_result=loop_result.last_tool_result,
                rounds=loop_result.rounds,
                tools_used=loop_result.tools_used,
            )
        # The last round withdrew the tools and the model still tried to call
        # one — printed as text, or returned no content at all. One answer-only
        # call turns that into a reply built from the material already collected
        # (measured 2026-12-12: five rag_search rounds ended with a leaked call,
        # and the raw fragments were shown as the finished report).
        if (
            not loop_result.error
            and not loop_result.cancelled
            and not str(loop_result.text or "").strip()
            and executed_calls
        ):
            self.logger.info("chat: the tool rounds ended without an answer — one answer-only call")
            session.messages.append(
                {
                    "role": "system",
                    "content": (
                        "The tool rounds are over. Answer the user's request now from the results "
                        "already collected above. Do not call another tool and do not print a tool call."
                    ),
                }
            )
            final_turn = generate("none")
            if final_turn.text and not final_turn.error:
                loop_result = LoopResult(
                    text=final_turn.text,
                    last_tool_result=loop_result.last_tool_result,
                    rounds=loop_result.rounds + 1,
                    tools_used=loop_result.tools_used,
                )
            else:
                self.logger.warning(
                    "chat: the answer-only call after the tool rounds produced nothing: "
                    f"{str(final_turn.error or final_turn.text)[:200] or 'empty'}"
                )
        # A file name in the request is a promise: the loop twice ended with "the
        # data is ready" and nothing in the library (measured 2026-11-27). One
        # corrective round names the missing call explicitly; it costs a model call
        # only when the writer really did not run.
        # ``chat_query`` is what the person typed; ``data["text"]`` is empty for
        # a request whose text travelled in another field (measured: the camera
        # case never reached the corrective round because of it).
        # The router's query is shortened ("IP addresses in register" lost "save a
        # report"), so the check also reads the text the person typed.
        request_text = str(query or "") or str((task.get("data") or {}).get("text") or "")
        file_named = _file_asked(request_text)
        # A refused write is not a dead end: the turn gets ONE round to either fix
        # the call or say plainly that the file was not created. Measured
        # 2026-11-28: after a refusal the model answered "I will simplify the SVG…"
        # and the turn ended on that promise.
        for tool_name_used, tool_result_used in executed_calls:
            text_result = str(tool_result_used)
            if tool_name_used == "activate_skill" and "\n\n" in text_result:
                # The tool result carries a "these are instructions" line ahead of
                # the body; the body itself is what a leaking answer repeats.
                loaded_skills.append(text_result.split("\n\n", 1)[1])
        refused_writes = [
            result.lstrip("⚠️ ").strip()
            for name, result in executed_calls
            if name in _FILE_WRITING_TOOLS and str(result).startswith("⚠️ ")
        ]
        write_refused = bool(refused_writes) and _file_not_saved(executed_calls)
        turn_saved = _turn_saved_any_file(executed_calls)
        # The request may name no file while the answer invents one (it says it
        # created a spreadsheet). With no writer call in the turn that is the
        # same false claim, so it gets the same single corrective round.
        answer_claims_file = _answer_claims_file(str(loop_result.text or "")) and not turn_saved
        promised_action = _promises_action(str(loop_result.text or "")) and not turn_saved
        if (
            not recovered_page["served"]
            and not loop_result.error
            and not loop_result.cancelled
            and (
                _needs_file_round(file_named, tuple(loop_result.tools_used), executed_calls)
                or answer_claims_file
                or promised_action
            )
        ):
            self.logger.info(
                f"chat: corrective round (file={file_named}, claim={answer_claims_file}, "
                f"promise={promised_action}, tools={list(loop_result.tools_used)})"
            )
            if promised_action and not write_refused and not _file_not_saved(executed_calls):
                instruction = (
                    "Your answer announced an action you have not performed. Perform it now "
                    "with the appropriate tool (and any remaining action the request names), "
                    "then answer. Do not end the turn on a promise."
                )
            elif not write_refused:
                missing_file_tool = _corrective_file_tool(tuple(loop_result.tools_used), allowed_tool_names)
                if missing_file_tool == "run_python":
                    instruction = (
                        "The user asked for files and they do not exist yet. Finish the work "
                        "with run_python now: compute the result and save the requested files "
                        "(charts, tables or reports) in the working directory, then answer "
                        "with their saved names. Never say the data is ready instead of "
                        "saving it."
                    )
                else:
                    instruction = (
                        "The user asked for a file and it does not exist yet. Call "
                        "write_document with the full content now, then answer. Never say "
                        "the data is ready instead of saving it."
                    )
            else:
                instruction = (
                    "The write was refused: "
                    + (refused_writes[-1][:300] or "the content did not pass validation")
                    + ". Fix the call and save the file now, or write one short sentence "
                    "telling the user plainly that the file was NOT created and why. "
                    "Never claim a file exists in this turn."
                )
            session.messages.append({"role": "system", "content": instruction})
            # A file was asked for and the turn ended without one: force the
            # right writer instead of hoping the model chooses it. Measured
            # 2026-12-03: the corrective round ran three times for a request to
            # produce a penalty PDF and only one of the three wrote the file.
            force_file = (
                _corrective_file_tool(tuple(loop_result.tools_used), allowed_tool_names)
                if file_named and not write_refused
                else None
            )
            correction = generate(
                {"type": "function", "function": {"name": force_file}} if force_file else None
            )
            if correction.tool_calls and not correction.error:
                names = tuple(
                    str((call.get("function") or {}).get("name") or "")
                    for call in correction.tool_calls
                )
                last_result = execute(correction.tool_calls, correction.text)
                final = generate(None)
                loop_result = LoopResult(
                    text=final.text or last_result,
                    last_tool_result=last_result,
                    rounds=loop_result.rounds + 2,
                    tools_used=tuple(loop_result.tools_used) + names,
                )
            elif correction.text and not correction.error:
                loop_result = LoopResult(
                    text=correction.text,
                    last_tool_result=loop_result.last_tool_result,
                    rounds=loop_result.rounds + 1,
                    tools_used=loop_result.tools_used,
                )
        full_response = _strip_generic_reasoning(strip_repetition_loop(loop_result.text))
        if len(full_response) < len(loop_result.text):
            self.logger.warning("Chat answer cut at a repetition loop after the stream")
        file_calls = [c for c in executed_calls if c[0] in _FILE_WRITING_TOOLS]
        saved_any = any(not str(result).startswith("⚠️ ") for _, result in file_calls)
        leaked_call = _leaked_file_call(full_response) and not saved_any
        if not recovered_page["served"] and not loop_result.error and (
            _file_not_saved(executed_calls) or leaked_call
        ):
            # Measured 2026-11-28: every write_document call was refused by the SVG
            # validator, and the answer still said "your diagram is saved as …".
            # The library has no such file, so the turn says so — appended, because
            # that is where the streamed text already ended.
            notice_msgid = _DOCUMENT_LEAKED_CALL_NOTICE if leaked_call else _DOCUMENT_NOT_SAVED_NOTICE
            notice = "⚠️ " + str(self.app.modules["base"]._(notice_msgid, lang=lang))
            if leaked_call:
                self.logger.warning(
                    "chat: the answer printed a file-writing tool call as text — notice added"
                )
            else:
                self.logger.warning(
                    f"chat: a file was promised but not written ({len(file_calls)} refused call(s)) — "
                    f"last refusal: {refused_writes[-1][:200] if refused_writes else 'none recorded'}; notice added"
                )
            if stream:
                session.on_token(f"\n\n{notice}")
            full_response = f"{full_response}\n\n{notice}" if full_response.strip() else notice
        last_tool_result = loop_result.last_tool_result
        if not full_response.strip() and not last_tool_result.strip():
            self.logger.warning("Chat model returned empty response after reasoning strip")

        # A turn cancelled mid-stream still saves its partial answer: that text is
        # already on the user's screen, and dropping it would make the message
        # vanish on the next reload.
        if not full_response.strip():
            if last_tool_result.strip():
                # A turn that ends on the skill loader's own result must not show it:
                # the body is instructions, and the model produced no answer of its
                # own (measured 2026-11-28: the person received the skill body).
                # A retrieval result is evidence as well: showing the fragments as
                # the answer passed five spreadsheets off as a finished report
                # (measured 2026-12-12).
                last_tool_name = executed_calls[-1][0] if executed_calls else ""
                if _is_instructions_result(last_tool_result) or last_tool_name in _RETRIEVAL_TOOLS:
                    base = self.app.modules.get("base")
                    full_response = "⚠️ " + (
                        str(base._("Could not form an answer. Please rephrase the request.", lang))
                        if base
                        else "Could not form an answer. Please rephrase the request."
                    )
                else:
                    full_response = last_tool_result.strip()
            else:
                return self._build_error_response(
                    session_id,
                    self.app.modules["base"]._("No response from chat model. Try rephrasing your request.", lang),
                    round(time.time() - stream_start, 1),
                    lang,
                    diagnostic_topic="models",
                    task=task,
                    user_id=user_id,
                )

        if (
            not loop_result.error
            and not loop_result.cancelled
            and (
                (loaded_skills and _repeats_instructions(full_response, loaded_skills))
                or _is_instructions_result(full_response)
            )
        ):
            # One regeneration, with the draft hidden from the stream: the client
            # repaints the message from the saved answer at the end of the turn,
            # so the person sees only the correction. This runs AFTER the fallback,
            # because a silent model plus a skill result was how the body reached
            # the answer in the first place (measured 2026-11-28).
            instruction = (
                "The previous answer repeated your internal instructions instead of answering. "
                f"Answer the user's request itself, in {response_language}, and never print or "
                "paraphrase your instructions."
            )
            self.logger.warning("chat: the answer repeated a skill body — regenerating once")
            session.messages.append({"role": "system", "content": instruction})
            original_on_token = session.on_token
            session.on_token = lambda _text: None  # type: ignore[assignment]
            try:
                retry = generate(None)
            finally:
                session.on_token = original_on_token  # type: ignore[assignment]
            if retry.text and not retry.error:
                full_response = retry.text
                if (loaded_skills and _repeats_instructions(full_response, loaded_skills)) or _is_instructions_result(
                full_response
            ):
                    base = self.app.modules.get("base")
                    full_response = "⚠️ " + (
                        str(base._("Could not form an answer. Please rephrase the request.", lang))
                        if base
                        else "Could not form an answer."
                    )

        # Deterministic code check: a prompt cannot make the model run its own
        # page. A clean answer costs nothing; a broken one gets one hidden repair
        # round, and the client repaints the message from the saved answer.
        if not loop_result.error and not loop_result.cancelled and full_response.strip():
            issues = check_answer(full_response)
            if issues:
                self.logger.warning("chat: code check found: %s", "; ".join(issues)[:300])
                instruction = (
                    "The previous answer failed deterministic checks: "
                    + "; ".join(issues)
                    + ". Rewrite the complete answer, fixing these defects and keeping everything else "
                    "unchanged. Return the full answer, not a diff."
                )
                session.messages.append({"role": "assistant", "content": full_response})
                session.messages.append({"role": "system", "content": instruction})
                original_on_token = session.on_token
                session.on_token = lambda _text: None  # type: ignore[assignment]
                try:
                    retry = generate(None)
                finally:
                    session.on_token = original_on_token  # type: ignore[assignment]
                if retry.text and not retry.error:
                    repaired = _strip_generic_reasoning(strip_repetition_loop(retry.text))
                    remaining = check_answer(repaired)
                    if repaired.strip() and not remaining:
                        full_response = repaired
                        self.logger.info("chat: code check repaired the answer (%d issue(s))", len(issues))
                    else:
                        self.logger.warning(
                            "chat: the repair still fails the check: %s", "; ".join(remaining)[:200]
                        )

        full_response = sanitize_foreign_script_insertions(self._sanitize_tool_service_text(full_response))

        process_time = round(time.time() - stream_start, 1)
        result = self._save_and_respond(
            session_id,
            full_response,
            self._get_model_name("multimodal") or "unknown",
            process_time,
            extra={"model_type": "multimodal"},
            response_style=response_style,
            user_id=user_id,
        )

        # Memory extraction runs on the background queue, idle only: the resident
        # model does the reasoning, so the old regex thread is retired.
        if full_response.strip() and len(full_response) > 20 and not (task.get("data") or {}).get("skip_memory_extract"):
            self.add_memory_extract_task(user_id, session_id, query, full_response[:3000], lang)

        return result

    def _process_remember_task(
        self,
        task: dict[str, Any],
        query: str,
        current_time_str: str,
        session_id: str,
        user_id: str,
        lang: str,
        response_style: str = "neutral",
    ) -> dict[str, Any]:
        """Process explicit 'remember this' request via LLM and save to SLM."""
        slm = self.app.modules.get("slm")
        if not slm or not slm.available:
            # SLM not available — just answer normally
            return self._process_chat_with_tools(
                task,
                query,
                current_time_str,
                session_id,
                user_id,
                lang,
                response_style,
            )

        # LLM processing to extract the essence of the request
        prompt = format_prompt("slm_remember.template", {"query": query}, lang=lang)
        if not prompt:
            return self._process_chat_with_tools(
                task,
                query,
                current_time_str,
                session_id,
                user_id,
                lang,
                response_style,
            )

        result = self.app.modules["base"].call_llamacpp(
            [{"role": "user", "content": prompt}],
            model_type="multimodal",
            lang=lang,
            temperature=0.1,
        )

        # Parse JSON and save to SLM
        facts = _parse_remember_json(result)
        for fact in facts:
            slm.remember(
                fact,
                metadata={
                    "session_id": session_id,
                    "kind": "profile",
                    "confidence": 1.0,
                    "category": "instruction",
                    "source": "user_request",
                },
                profile=user_id,
            )

        # Answer via chat model (confirmation)
        return self._process_chat_with_tools(
            task,
            query,
            current_time_str,
            session_id,
            user_id,
            lang,
            response_style,
        )

    def add_memory_extract_task(
        self,
        user_id: str,
        session_id: str,
        query: str,
        response: str,
        lang: str = "ru",
    ) -> str | None:
        """Queue LLM fact extraction on the background queue (idle only).

        Never counted against the user's queue counters, never published as a
        chat message: the user sees nothing, the memory simply improves.
        """
        slm = self.app.modules.get("slm")
        if not slm or not slm.available:
            return None
        try:
            from app.memory_facts import auto_extract_enabled
            from app.resource_manager import get_resource_manager

            if not auto_extract_enabled(
                self.app.config.get("SLM_AUTO_EXTRACT", "auto"),
                get_resource_manager().hardware.platform,
            ):
                return None

            import uuid as _uuid

            task_id = str(_uuid.uuid4())
            task = {
                "id": task_id,
                "user_id": user_id,
                "session_id": session_id,
                "type": "memory_extract_task",
                "user_class": 3,
                "data": {
                    "type": "memory_extract_task",
                    "query": (query or "")[:4000],
                    "response": (response or "")[:2000],
                },
                "lang": lang,
                "timestamp": time.time(),
            }
            self._enqueue_ready(self.background_queue_key, self._serialize(task))
            return task_id
        except Exception as e:
            self.logger.debug(f"memory extract enqueue failed: {e}")
            return None

    def add_session_summary_task(self, session_id: str, cut_id: int, lang: str = "ru") -> str | None:
        """Queue a rolling-summary refresh, one per session at a time.

        Called from the request path instead of summarising there: the refresh
        needs the multimodal model, and loading it inside a reasoning request
        cost a second model swap on the critical path.
        """
        if not session_id or cut_id <= 0:
            return None
        try:
            import uuid as _uuid

            if not self.redis.set(f"summary:pending:{session_id}", "1", nx=True, ex=3600):
                return None
            task_id = str(_uuid.uuid4())
            task = {
                "id": task_id,
                "user_id": "",
                "session_id": session_id,
                "type": "session_summary_task",
                "user_class": 3,
                "data": {"type": "session_summary_task", "cut_id": int(cut_id)},
                "lang": lang,
                "timestamp": time.time(),
            }
            self._enqueue_ready(self.background_queue_key, self._serialize(task))
            return task_id
        except Exception as e:
            self.logger.debug(f"session summary enqueue failed: {e}")
            return None

    def _process_session_summary(self, task: dict[str, Any]) -> dict[str, Any]:
        """Fold the messages older than the cut into the stored summary."""
        session_id = task.get("session_id") or ""
        try:
            from app.db import get_session_messages, get_session_summary, update_session_summary

            cut_id = int((task.get("data") or {}).get("cut_id") or 0)
            lang = task.get("lang", "ru")
            if not session_id or cut_id <= 0:
                return {"status": "ok"}

            base = self.app.modules.get("base")
            existing = get_session_summary(session_id) or {}
            previous = existing.get("summary")
            previous_upto = int(existing.get("summary_upto_id") or 0)
            if previous_upto >= cut_id:
                return {"status": "ok"}

            fetched = get_session_messages(session_id, limit=base.summary_max_fetch)
            new_part = [
                message
                for message in fetched
                if previous_upto < int(message.get("id") or 0) < cut_id
            ]
            if not new_part:
                return {"status": "ok"}

            summary = base._summarize_session_history(new_part, lang, previous)
            if summary:
                update_session_summary(session_id, summary, cut_id)
                self.app.logger.info(f"Session summary refreshed: {len(new_part)} messages folded in")
            return {"status": "ok", "summarized": len(new_part)}
        except Exception as e:
            self.app.logger.warning(f"Session summary failed: {e}")
            return {"status": "ok"}
        finally:
            try:
                if session_id:
                    self.redis.delete(f"summary:pending:{session_id}")
            except Exception:
                pass

    def _process_memory_extract(self, task: dict[str, Any]) -> dict[str, Any]:
        """Extract durable facts about the user with the resident multimodal model.

        Runs on the background queue (idle only) under ``_gpu_lock``: the model is
        already resident, so the call costs one short generation and never forces
        a swap. The model's answer is parsed strictly — questions, low-confidence
        guesses and duplicates never reach the store.
        """
        try:
            data = task.get("data", {})
            query = str(data.get("query") or "").strip()
            response = str(data.get("response") or "").strip()
            user_id = task["user_id"]
            session_id = task.get("session_id") or ""
            lang = task.get("lang", "ru")

            slm = self.app.modules.get("slm")
            if not slm or not slm.available:
                return {"status": "ok"}

            from app.database import get_db
            from app.memory_facts import detect_language, looks_personal
            from app.memory_triples import active_triples, parse_answer, store_triple

            if not looks_personal(query):
                return {"status": "ok", "skipped": "not personal"}
            # The prompt follows the message, not the interface: an English UI
            # answered "[]" to a Russian personal statement.
            lang = detect_language(query, fallback=lang)

            # Dedupe against active typed facts, not the free-text memory_entries:
            # an explicit remember stores the statement as a profile entry first,
            # and feeding it back as "known" made the extractor answer [] so no
            # typed fact or validity interval was ever created.
            with get_db() as conn:
                existing = active_triples(conn, user_id, limit=30)
            known = "\n".join(
                f"- {str(item.get('sentence') or item.get('value') or '')[:200]}" for item in existing[:30]
            )
            prompt = format_prompt(
                "memory_triples.template",
                {
                    "known_facts": known or "-",
                    "user_message": query,
                    "assistant_message": response[:1500],
                },
                lang=lang,
            )
            if not prompt:
                return {"status": "ok"}

            # Streamed so that a chat request can cut it short: checked on every
            # raw stream line (throttled in the callback) instead of waiting for
            # yielded text, since a loop guard may hold the answer back until
            # the generation is over. An aborted extraction writes nothing and
            # puts its task back at the head of the background queue.
            chunks: list[str] = []
            interrupted = {"flag": False}
            last_check = [0.0]

            def stop_check() -> bool:
                if interrupted["flag"]:
                    return True
                now = time.monotonic()
                if now - last_check[0] < 0.5:
                    return False
                last_check[0] = now
                try:
                    if self.redis.exists(self.MEMORY_EXTRACT_INTERRUPT_KEY):
                        interrupted["flag"] = True
                except Exception:  # noqa: BLE001 - a broken flag store must not stop extraction
                    return False
                return interrupted["flag"]

            for chunk in self.app.modules["base"].llamacpp.chat_stream(
                [{"role": "user", "content": prompt}],
                model_type="multimodal",
                lang=lang,
                stop_check=stop_check,
            ):
                if isinstance(chunk, dict):
                    break
                chunks.append(chunk)
                if sum(len(part) for part in chunks) > 4000:
                    break
                if stop_check():
                    break

            if interrupted["flag"]:
                self.logger.info("Memory extraction interrupted by a user request — re-queued")
                self.redis.lpush(self.background_queue_key, self._serialize(task))
                return {"status": "interrupted"}

            answer = "".join(chunks)
            facts, notes = parse_answer(answer, source=query)
            if not facts and not notes:
                self.app.logger.info(f"Memory extraction: nothing (answer: {answer[:160]!r})")

            stored = 0
            # A typed fact belongs where its interval can be queried; the notes
            # keep whatever the closed predicate list cannot hold.
            if facts:
                with get_db() as conn:
                    for fact in facts:
                        if store_triple(conn, user_id, fact) in ("added", "superseded"):
                            stored += 1

            for note in notes:
                try:
                    if slm.check_similarity(note, profile=user_id) >= 0.85:
                        continue
                except Exception:
                    pass
                if slm.remember(
                    note,
                    metadata={
                        "session_id": session_id,
                        "kind": "note",
                        "confidence": 0.7,
                        "source": "llm_extract",
                    },
                    profile=user_id,
                ):
                    stored += 1
            if stored:
                self.app.logger.info(f"Memory extraction: {stored} facts for {user_id}")
            return {"status": "ok", "facts_extracted": stored}
        except Exception as e:
            self.app.logger.warning(f"Memory extraction failed: {e}")
            return {"status": "ok"}

    def _process_fact_extraction(self, task: dict[str, Any]) -> dict[str, Any]:
        """Extract facts from Q&A via rule-based patterns (CPU-only, no GPU)."""
        try:
            request_data = task.get("data", {})
            query = request_data.get("query", "")
            response_text = request_data.get("response", "")
            session_id = request_data.get("session_id", task["session_id"])
            user_id = task["user_id"]
            lang = task.get("lang", "ru")

            slm = self.app.modules.get("slm")
            if not slm or not slm.available:
                return {"status": "ok"}

            from app.slm_extract import extract_facts_from_exchange

            existing = slm.list_facts(limit=50, profile=user_id)
            facts = extract_facts_from_exchange(query, response_text, existing, lang=lang)

            for fact in facts:
                # Semantic deduplication before saving
                try:
                    similarity = slm.check_similarity(fact["text"], profile=user_id)
                    if similarity >= 0.85:
                        continue
                except Exception:
                    pass

                slm.remember(
                    fact["text"],
                    metadata={
                        "session_id": session_id,
                        "fact_type": fact.get("fact_type", "general"),
                        "category": fact.get("category", "context"),
                        "source": "extraction",
                    },
                    profile=user_id,
                )

            return {"status": "ok", "facts_extracted": len(facts)}
        except Exception as e:
            self.app.logger.warning(f"Fact extraction failed: {e}")
            return {"status": "ok"}

    def enqueue_graph_extract(self, user_id: str, doc_id: str, chunk_index: int) -> str:
        """Queue one chunk of a document for knowledge-graph extraction."""
        from app.db import count_rag_chunks, get_kg_build_state, set_kg_build_state

        total = count_rag_chunks(user_id, doc_id)
        model = str(self.app.config.get("GRAPH_EXTRACT_MODEL", "multimodal"))
        state = get_kg_build_state(doc_id, user_id)
        if state is None:
            set_kg_build_state(doc_id, user_id, "pending", total, 0, model)
        task = {
            "id": uuid.uuid4().hex,
            "type": "graph_extract_task",
            "user_id": user_id,
            "timestamp": time.time(),
            "data": {"doc_id": doc_id, "chunk_index": int(chunk_index)},
        }
        self._enqueue_ready(self.background_queue_key, self._serialize(task))
        return str(task["id"])

    def _process_graph_extract(self, task: dict[str, Any]) -> dict[str, Any]:
        """Extract one chunk's entities and relations into the graph.

        One chunk per task on purpose: the background queue is shared with fact
        extraction and session summaries, and a document-sized task would keep
        them waiting for minutes.
        """
        data = task.get("data", {})
        user_id = task.get("user_id", "")
        doc_id = str(data.get("doc_id") or "")
        chunk_index = int(data.get("chunk_index") or 0)
        if not user_id or not doc_id:
            return {"status": "error"}
        try:
            return self._run_graph_extract_chunk(user_id, doc_id, chunk_index, task)
        except Exception as e:  # noqa: BLE001 — one bad chunk must not stop the build
            self.app.logger.error(f"graph extract failed for {doc_id}/{chunk_index}: {e}")
            if self._retry_graph_task(task, str(e)[:120]):
                return {"status": "retry"}
            # One chunk that cannot be extracted must not abandon the rest of
            # its document: measured on the live build, a handful of permanent
            # failures stopped 77 of 96 documents mid-way and left the queue
            # empty. The chunk is counted as processed with its error kept, and
            # the build moves on.
            self._advance_graph_build(user_id, doc_id, chunk_index, f"chunk {chunk_index}: {e}")
            return {"status": "error"}

    def _advance_graph_build(self, user_id: str, doc_id: str, chunk_index: int, error: str = "") -> None:
        """Count one chunk as processed and continue its document.

        Every terminal path goes through here. A chunk that failed used to
        return without queueing the next one, so one bad chunk ended the whole
        document's build: measured live, that left the queue empty with 388
        chunks of 840 unprocessed.
        """
        from app.db import get_kg_build_state, set_kg_build_state

        state = get_kg_build_state(doc_id, user_id) or {}
        total = int(state.get("chunks_total") or 0)
        done = int(state.get("chunks_done") or 0) + 1
        finished = done >= total
        set_kg_build_state(
            doc_id,
            user_id,
            "done" if finished else "pending",
            total,
            done,
            str(state.get("model") or ""),
            error[:300],
        )
        if not finished:
            self.enqueue_graph_extract(user_id, doc_id, chunk_index + 1)

    def _retry_graph_task(self, task: dict, reason: str) -> bool:
        """Re-queue one chunk at most twice, then give up on it."""
        attempts = int(task.get("data", {}).get("attempts") or 0) + 1
        # Extraction is a JSON answer from an 8B model: a single malformed reply
        # is ordinary, and giving up after two left 46 of 96 documents unfinished
        # on the first live build.
        if attempts > 4:
            return False
        retry = {**task, "id": uuid.uuid4().hex}
        retry["data"] = {**task.get("data", {}), "attempts": attempts}
        self.app.logger.warning(f"graph extract retry {attempts} ({reason})")
        self._enqueue_ready(self.background_queue_key, self._serialize(retry))
        return True

    def _run_graph_extract_chunk(self, user_id: str, doc_id: str, chunk_index: int, task: dict) -> dict[str, Any]:
        from app.db import (
            count_rag_chunks,
            get_kg_build_state,
            get_rag_chunk_window,
            set_kg_build_state,
        )
        from app.graph_extract import build_extraction_prompt, merge_extraction_with_stats, parse_extraction
        from app.memory_facts import detect_language

        total = count_rag_chunks(user_id, doc_id)
        state = get_kg_build_state(doc_id, user_id)
        model = str(self.app.config.get("GRAPH_EXTRACT_MODEL", "multimodal"))
        if state is None:
            # A task can arrive before anything recorded the document (a queue
            # left over from a restart), so the row is created here as well.
            set_kg_build_state(doc_id, user_id, "pending", total, 0, model)
            state = get_kg_build_state(doc_id, user_id) or {}
        done = int(state.get("chunks_done") or 0)
        model = str(state.get("model") or model)

        if total == 0:
            set_kg_build_state(doc_id, user_id, "empty", 0, 0, model)
            return {"status": "empty"}

        # Checked before the call as well as during it: a chat request that
        # arrived a moment ago must not start a fresh generation.
        if self.redis.exists(self.GRAPH_EXTRACT_INTERRUPT_KEY):
            self.redis.lpush(self.background_queue_key, self._serialize(task))
            return {"status": "interrupted"}

        text, before, after = get_rag_chunk_window(user_id, doc_id, chunk_index)
        if not text:
            self._advance_graph_build(user_id, doc_id, chunk_index, "chunk text missing")
            return {"status": "no such chunk"}

        lang = detect_language(text, fallback="ru")
        prompt = build_extraction_prompt(text, lang=lang, context_before=before, context_after=after)
        if not prompt:
            self._advance_graph_build(user_id, doc_id, chunk_index, "prompt missing")
            return {"status": "error"}

        chunks: list[str] = []
        last_check = 0.0
        for chunk in self.app.modules["base"].llamacpp.chat_stream(
            [{"role": "user", "content": prompt}], model_type=model, lang=lang, temperature=0
        ):
            if isinstance(chunk, dict):
                break
            chunks.append(chunk)
            if sum(len(part) for part in chunks) > 8000:
                break
            now = time.monotonic()
            if now - last_check > 0.5:
                last_check = now
                if self.redis.exists(self.GRAPH_EXTRACT_INTERRUPT_KEY):
                    self.app.logger.info(f"Graph extraction of {doc_id} interrupted — re-queued")
                    self.redis.lpush(self.background_queue_key, self._serialize(task))
                    return {"status": "interrupted"}

        parsed = parse_extraction("".join(chunks))
        if parsed is None:
            # The raw answer is the only way to tell a model that ignored the
            # schema from one that never finished, and the retry hides it.
            self.app.logger.warning(f"graph extract unparsable answer: {''.join(chunks)[:300]!r}")
            if self._retry_graph_task(task, "unparsable extraction"):
                return {"status": "retry"}
            self._advance_graph_build(user_id, doc_id, chunk_index, "unparsable extraction")
            return {"status": "error"}

        # The evidence may come from the neighbouring slice, which is why the
        # whole window is checked rather than the fragment alone.
        window = f"{before} {text} {after}"
        stats = merge_extraction_with_stats(user_id, doc_id, chunk_index, window, parsed)
        nodes, edges = stats["nodes"], stats["edges"]
        from app.db import add_kg_extract_stats

        add_kg_extract_stats(
            doc_id, user_id, stats["entities"], stats["relations_found"], stats["relations_kept"]
        )
        done += 1
        next_index = chunk_index + 1
        finished = next_index >= total
        set_kg_build_state(doc_id, user_id, "done" if finished else "pending", total, done, model)
        if not finished:
            self.enqueue_graph_extract(user_id, doc_id, next_index)
        return {"status": "ok", "nodes": nodes, "edges": edges}

    def _process_fact_merge(self, task: dict[str, Any]) -> dict[str, Any]:
        """Rule-based fact merging (background, CPU-only — no GPU lock)."""
        try:
            request_data = task.get("data", {})
            user_id = request_data.get("user_id", task["user_id"])
            lang = request_data.get("lang", "ru")

            slm = self.app.modules.get("slm")
            if not slm:
                return {"status": "ok"}
            if not slm.available:
                slm.check_availability()
            if not slm.available:
                return {"status": "ok"}

            from app.slm_merge import merge_facts_for_user

            merge_facts_for_user(slm, user_id, lang)

            return {"status": "ok"}
        except Exception as e:
            self.app.logger.warning(f"Fact merge failed: {e}")
            return {"status": "ok"}

    def _process_api_embedding_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Compute embeddings for the public API through the RAG module.

        Runs on the fast worker under `_gpu_lock` because `_get_model_for_task`
        classifies the task as "embedding". No chat message is persisted: an
        embedding request has no session, no history and no assistant turn.
        """
        lang = task.get("lang", "ru")
        texts = task.get("data", {}).get("input")

        if not isinstance(texts, list) or not texts or not all(isinstance(text, str) and text for text in texts):
            error = self.app.modules["base"]._("Invalid embedding input", lang=lang)
            return {"error": f"⚠️ {error}", "is_error": True}

        rag = self.app.modules.get("rag")
        if rag is None or not getattr(rag, "available", False):
            error = self.app.modules["base"]._("Embeddings are temporarily unavailable", lang=lang)
            self.app.logger.warning("API embeddings unavailable: rag module not ready")
            return {"error": f"⚠️ {error}", "is_error": True}

        try:
            vectors = rag._get_batch_embeddings(texts)
        except Exception as e:
            self.app.logger.error(f"API embeddings failed: {e}", exc_info=True)
            vectors = None

        if not vectors or any(vector is None for vector in vectors):
            error = self.app.modules["base"]._("Failed to compute embeddings", lang=lang)
            return {"error": f"⚠️ {error}", "is_error": True}

        return {"status": "completed", "embeddings": vectors, "model": "embedding"}

    def _process_api_transcribe_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Transcribe an uploaded audio file for the public API.

        Same Whisper call as the web transcription task, but without a chat
        session: nothing is written to the conversation and no usage account is
        opened, because `POST /v1/audio/transcriptions` is a stateless call
        that returns text to the caller only.
        """
        lang = task.get("lang", "ru")
        data = task.get("data", {})
        file_data = data.get("file_data")
        file_type = data.get("file_type")
        file_name = data.get("file_name")

        if not file_data:
            error = self.app.modules["base"]._("Invalid audio input", lang=lang)
            return {"error": f"⚠️ {error}", "is_error": True}

        audio_module = self.app.modules.get("audio")
        if audio_module is None:
            error = self.app.modules["base"]._("Audio service unavailable", lang=lang)
            self.app.logger.warning("API transcription unavailable: audio module missing")
            return {"error": f"⚠️ {error}", "is_error": True}

        try:
            text = audio_module.transcribe(file_data, file_type, file_name, lang=lang)
        except AudioTooLongError as exc:
            error = self.app.modules["base"]._(
                "The recording is {seconds} seconds long; the limit is {limit} seconds.", lang=lang
            ).format(seconds=round(exc.duration), limit=exc.limit)
            return {"error": f"⚠️ {error}", "is_error": True}
        except Exception:
            self.app.logger.exception("API transcription failed")
            error = self.app.modules["base"]._("Failed to recognize speech", lang=lang)
            return {"error": f"⚠️ {error}", "is_error": True}
        if not text:
            error = self.app.modules["base"]._("Failed to recognize speech", lang=lang)
            return {"error": f"⚠️ {error}", "is_error": True}

        return {"status": "completed", "text": text}

    # Modified: removed hardcoded is_image_edit block; all image+text now go through _process_image_chat_task
    def _task_failure_text(self, task: dict[str, Any]) -> str:
        """What the person sees when a task dies on an unexpected exception.

        ``str(exc)`` used to be returned here and reached the chat as a raw
        "[Errno 2] No such file or directory" message naming an internal path
        (measured 2026-12-02). The exception stays in the log; the person gets a
        localized sentence.
        """
        lang = task.get("lang", "ru")
        if (task.get("data") or {}).get("type") == "api_transcribe":
            return "⚠️ " + str(self.app.modules["base"]._("Failed to recognize speech", lang=lang))
        return "⚠️ " + str(self.app.modules["base"]._("Internal server error", lang=lang))

    def _process_request(self, task: dict[str, Any]) -> dict[str, Any]:
        """Main entry point — delegates to specialized task handlers."""
        self.app.logger.info(f"RedisRequestQueue._process_request: processing task {task['id']}")
        self.app._last_task_time = time.time()  # Track for merge watcher

        task_type = task.get("type") or task.get("data", {}).get("type")
        self.app.logger.info(f"_process_request: task_type={task_type}, task_id={task.get('id')}")

        # A media task that the account's daily allowance cannot pay for is
        # refused before it takes the card, not billed after it finished.
        from app.gpu_budget import BUDGETED_TYPES

        if task_type in BUDGETED_TYPES:
            refusal = self._gpu_budget_refusal(task, str(task_type))
            if refusal is not None:
                return refusal

        # One per-request usage account for EVERY task type: the router call,
        # RAG, generation and any re-queued continuation all accumulate against
        # it, and _save_and_respond consumes the totals. Re-queued tasks carry
        # the fast worker's half-account (request_id/usage_accum/submitted_at)
        # so phases merge into the same bill. Indexing/merge tasks do not call
        # LLMs or _save_and_respond — their accounts are dropped by the
        # _process_single_task finally clause. The crawl task re-opens the
        # router's carried account and _process_crawl_task closes it again in
        # _requeue_reasoning_task, so router + answer bill together.
        if task_type not in (
            "index_document",
            "reindex_all_embeddings",
            "fact_extraction_task",
            "fact_merge_task",
            "memory_extract_task",
            "session_summary_task",
            "graph_extract_task",
            "api_embedding",
            "api_transcribe",
            "service_run",
        ):
            _requeue_meta = task.get("data", {})
            begin_usage_account(
                _requeue_meta.get("request_id") or task.get("id") or uuid.uuid4().hex,
                bias=_requeue_meta.get("usage_accum") or None,
                submitted_at=_requeue_meta.get("submitted_at") or task.get("timestamp"),
            )

        if task_type == "index_document":
            self.app.logger.info(f"_process_request: calling _process_index_task for task {task.get('id')}")
            return self._process_index_task(task)
        if task_type == "crawl_task":
            return self._process_crawl_task(task)
        if task_type == "camera_task":
            return self._process_camera_subtask(task)
        if task_type == "vision_task":
            return self._process_vision_subtask(task)
        if task_type == "reindex_all_embeddings":
            return self._process_reindex_all_task(task)
        if task_type == "transcribe_audio":
            return self._process_transcribe_task(task)
        if task_type == "video":
            return self._process_video_request(task)
        if task_type == "image_gen":
            return self._process_image_gen_request(task)
        if task_type == "music_gen":
            return self._process_music_request(task)
        if task_type == "media_mux":
            return self._process_media_mux_task(task)
        if task_type == "video_understand":
            return self._process_video_understand_task(task)
        if task_type == "video_frames":
            return self._process_video_frames_task(task)
        if task_type == "voice_isolate":
            return self._process_voice_isolate_task(task)
        if task_type == "stem_separate":
            return self._process_stem_separate_task(task)
        if task_type == "reasoning_task":
            return self._process_reasoning_request(task)
        if task_type == "rlm_analysis":
            return self._process_rlm_task(task)
        if task_type == "doc_chat":
            return self._process_doc_chat_task(task)
        if task_type in ("describe_document_image", "describe_document_pdf"):
            return self._process_describe_document_image_task(task)
        if task_type == "fact_extraction_task":
            return self._process_fact_extraction(task)
        if task_type == "fact_merge_task":
            return self._process_fact_merge(task)
        if task_type == "memory_extract_task":
            return self._process_memory_extract(task)
        if task_type == "graph_extract_task":
            return self._process_graph_extract(task)
        if task_type == "session_summary_task":
            return self._process_session_summary(task)
        if task_type == "service_run":
            return self._process_service_run(task)
        if task_type == "api_embedding":
            return self._process_api_embedding_task(task)
        if task_type == "api_transcribe":
            return self._process_api_transcribe_task(task)
        if task_type == "voice_dialog":
            return self._process_voice_dialog_task(task)
        if task_type == "api_image_edit":
            request_data = task.get("data", {})
            return self._process_image_edit_task(
                request_data.get("text", ""),
                request_data.get("file_data", ""),
                request_data.get("file_type", ""),
                task.get("session_id", ""),
                task.get("user_id", ""),
                task.get("lang", "ru"),
                request_data.get("response_style", "neutral"),
                task=task,
            )
        if task_type == "api_image_edit":
            request_data = task.get("data", {})
            return self._process_image_edit_task(
                request_data.get("text", ""),
                request_data.get("file_data", ""),
                request_data.get("file_type", ""),
                task.get("session_id", ""),
                task.get("user_id", ""),
                task.get("lang", "ru"),
                request_data.get("response_style", "neutral"),
                task=task,
            )

        user_id = task["user_id"]
        session_id = task["session_id"]
        request_data = task["data"]
        lang = task.get("lang", "ru")
        current_time_str = get_current_time_in_timezone(self.app) or get_current_time_in_timezone_for_db(self.app)
        response_style = request_data.get("response_style", "neutral")

        request_type = request_data.get("type", "text")
        message_text = request_data.get("text", "")
        file_data = request_data.get("file_data")
        file_type = request_data.get("file_type")
        file_name = request_data.get("file_name")

        # Audio files → dedicated handler
        if file_type and file_type.startswith("audio/"):
            return self._process_audio_task(task, request_data, session_id, user_id, lang)

        # Text request → router (streaming if requested)
        if request_type == "text":
            if request_data.get("stream", False):
                return self._process_text_task_stream(
                    task, message_text, session_id, user_id, current_time_str, lang, response_style
                )
            return self._process_text_task(message_text, session_id, user_id, current_time_str, lang, response_style)

        # Image + text chat (question about image or edit request)
        # The actual decision between analysis and editing is now made by the multimodal model
        if request_type == "image" and file_data:
            images: list[str] = request_data.get("images") or [file_data]
            if request_data.get("stream", False):
                return self._process_image_chat_task_stream(
                    task,
                    images,
                    file_type or "",
                    file_name or "",
                    message_text,
                    session_id,
                    current_time_str,
                    lang,
                    user_id,
                    response_style,
                )
            return self._process_image_chat_task(
                images,
                file_type or "",
                file_name or "",
                message_text,
                session_id,
                current_time_str,
                lang,
                user_id,
                response_style,
                user_class=task.get("user_class", 2),
                soundtrack_path=task.get("data", {}).get("soundtrack_path"),
            )

        # Unknown request type
        return self._build_error_response(
            session_id, self.app.modules["base"]._("Unknown request type", lang=lang), 0, lang
        )

    # Modified: added handling of [-IMAGE-EDIT-] marker, and user_id parameter
    def _describe_images_fallback(
        self,
        images: list[str],
        message_text: str,
        current_time_str: str,
        lang: str,
        session_id: str,
        response_style: str,
    ) -> tuple[str | None, str | None]:
        """Multi-image fallback: when the joint call fails (VRAM/context), describe
        each image one by one and answer over the collected descriptions."""
        multimodal = self.app.modules.get("multimodal")
        if not multimodal:
            return None, None
        results = multimodal.describe_images_for_context(images, lang)
        sections: list[str] = []
        for idx, (_data, description, error) in enumerate(results, 1):
            if error or not description:
                return None, error
            sections.append(f"{idx}. {description}")
        corpus = "\n\n".join(sections)
        result: tuple[str | None, str | None] = multimodal.process_image_with_text(
            "",  # no image: answer from text descriptions only
            f"{message_text}\n\n{corpus}",
            current_time_str,
            lang=lang,
            session_id=session_id,
            response_style=response_style,
        )
        return result

    def _trace_image_to_svg(self, image_b64: str, file_type: str, lang: str) -> tuple[str | None, str | None]:
        """Trace an in-memory image; returns ``(svg, error)`` with one set.

        The error is already localized and carries the ⚠️ prefix.
        """
        import base64

        from modules import svg_trace

        base = self.app.modules["base"]
        if not svg_trace.available():
            return None, "⚠️ " + str(base._("Image tracing is not available right now.", lang=lang))
        try:
            return svg_trace.trace(base64.b64decode(image_b64), str(file_type or "image/png")), None
        except svg_trace.SvgTraceError as exc:
            self.logger.warning(f"image_to_svg (image chat): {exc}")
            message = (
                "The picture is too complex for the SVG tracer; a diagram or a simpler drawing works better."
                if str(exc) == "too_complex"
                else "The image could not be traced into SVG. Try a cleaner picture or a diagram."
            )
            return None, "⚠️ " + str(base._(message, lang=lang))
        except Exception as exc:  # noqa: BLE001 - the tracer's refusal is the answer
            self.logger.warning(f"image_to_svg (image chat): {exc}")
            return None, "⚠️ " + str(
                base._(
                    "The image could not be traced into SVG. Try a cleaner picture or a diagram.", lang=lang
                )
            )

    def _store_svg_document(
        self, svg: str, file_name: str, user_id: str, lang: str
    ) -> tuple[str, object | None]:
        """Store a traced drawing as an SVG document; a failure is localized."""
        from pathlib import Path

        from app import documents_write

        base = self.app.modules["base"]
        stem = Path(str(file_name or "image")).stem or "image"
        try:
            written = documents_write.write_document_file(user_id, f"{stem}.svg", content=svg, fmt="svg")
        except documents_write.DocumentWriteError as exc:
            from app.tools import _write_document_message

            return _write_document_message(exc.code, exc.detail, lang), None
        return str(
            base._("Traced the image into an editable SVG: {name}", lang=lang, name=written.filename)
        ), written

    _SVG_MARKERS = ("[-SVG-TRACE-]", "[-SVG-SAVE-]", "[-SVG-VECTOR-]", "[-SVG-VECTOR-SAVE-]")

    def _vectorize_image(self, image_b64: str, lang: str) -> tuple[str | None, str | None]:
        """Vectorize a photo/illustration with vtracer; returns ``(svg, error)``."""
        import base64

        from modules import svg_vector

        base = self.app.modules["base"]
        if not svg_vector.available():
            return None, "⚠️ " + str(base._("Image vectorisation is not available right now.", lang=lang))
        try:
            return svg_vector.vectorize_prepared(base64.b64decode(image_b64)), None
        except svg_vector.SvgVectorError as exc:
            self.logger.warning(f"svg_vector: {exc}")
            message = (
                "The picture is too detailed to vectorise; try a simpler image."
                if str(exc) == "too_detailed"
                else "The picture could not be vectorised into SVG."
            )
            return None, "⚠️ " + str(base._(message, lang=lang))
        except Exception as exc:  # noqa: BLE001 - a decoder refusal is the answer
            self.logger.warning(f"svg_vector: {exc}")
            return None, "⚠️ " + str(base._("The picture could not be vectorised into SVG.", lang=lang))

    def _answer_image_svg(
        self, reply: str, image_b64: str, file_type: str, file_name: str, user_id: str, lang: str
    ) -> tuple[str, object | None, bool]:
        """Produce the answer for one of the four SVG markers.

        Returns ``(answer, written, is_error)``. TRACE goes to the generative
        sidecar (diagrams with text), VECTOR to vtracer (photos, logos); the
        SAVE pair stores a document, the plain pair shows the drawing inline.
        """
        stripped = str(reply).strip()
        marker = next((m for m in self._SVG_MARKERS if stripped.startswith(m)), "")
        wants_file = marker.endswith("-SAVE-]")
        if "VECTOR" in marker:
            svg, error = self._vectorize_image(image_b64, lang)
        else:
            svg, error = self._trace_image_to_svg(image_b64, file_type, lang)
        if svg is None:
            return error or "", None, True
        if wants_file:
            answer, written = self._store_svg_document(svg, file_name, user_id, lang)
            return (answer, written, False) if written is not None else (answer, None, True)
        return "```svg\n" + svg + "\n```", None, False

    def _process_image_chat_task(
        self,
        file_data: str | list[str],
        file_type: str,
        file_name: str,
        message_text: str,
        session_id: str,
        current_time_str: str,
        lang: str,
        user_id: str,
        response_style: str = "neutral",
        user_class: int = 2,
        soundtrack_path: str | None = None,
    ) -> dict[str, Any]:
        """Handle image + text chat (user uploads one or several images and asks
        a question or requests an edit). The multimodal model decides: analysis
        answer or edit marker. Several images go out in ONE multimodal call;
        on VRAM/context failure the batch falls back to per-image descriptions."""
        process_start = time.time()
        is_error = False
        images = [file_data] if isinstance(file_data, str) else list(file_data)
        from app.utils import convert_to_supported_format_if_needed

        images = [convert_to_supported_format_if_needed(img, file_type, file_name)[0] for img in images if img]
        first_image = images[0] if images else ""

        if "multimodal" not in self.app.modules or not self.app.modules["multimodal"].available:
            bot_reply = "⚠️ " + self.app.modules["base"]._("Multimodal model unavailable", lang)
            process_time = round(time.time() - process_start, 1)
            is_error = True
        else:
            file_size = int((len(first_image) * 3) / 4) if first_image else 0
            is_valid, error = self.app.modules["multimodal"].validate_image(
                first_image, file_type, file_name, file_size
            )
            if is_valid:
                # Multimodal model is always resident — no VRAM unload/wait needed.
                if len(images) > 1:
                    bot_reply, error = self.app.modules["multimodal"].process_images_with_text(
                        images,
                        message_text,
                        current_time_str,
                        lang=lang,
                        session_id=session_id,
                        response_style=response_style,
                    )
                    if error and self._is_llm_error_string(error or ""):
                        bot_reply, error = self._describe_images_fallback(
                            images, message_text, current_time_str, lang, session_id, response_style
                        )
                else:
                    bot_reply, error = self.app.modules["multimodal"].process_image_with_text(
                        first_image,
                        message_text,
                        current_time_str,
                        lang=lang,
                        session_id=session_id,
                        response_style=response_style,
                    )
                process_time = round(time.time() - process_start, 1)
                if error:
                    bot_reply = f"⚠️ {error}"
                    is_error = True
                else:
                    # The classifier may ask for a drawing instead of an edit:
                    # TRACE for diagrams (generative sidecar), VECTOR for photos
                    # (vtracer); shown inline, saved only for the SAVE markers.
                    if isinstance(bot_reply, str) and bot_reply.strip().startswith(self._SVG_MARKERS):
                        answer, written, is_error = self._answer_image_svg(
                            bot_reply, first_image, file_type, file_name, user_id, lang
                        )
                        process_time = round(time.time() - process_start, 1)
                        return self._save_and_respond(
                            session_id,
                            answer,
                            "system" if is_error else "svg-trace",
                            process_time,
                            is_error=is_error,
                            extra={"model_type": "system"} if is_error else {"model_type": "svg"},
                            response_style=response_style,
                        )
                    # Check if the response indicates an image editing request
                    if isinstance(bot_reply, str) and bot_reply.strip().startswith("[-IMAGE-EDIT-]"):
                        edit_query = bot_reply.strip()[len("[-IMAGE-EDIT-]") :].strip()
                        if edit_query:
                            # Redirect to image editing task
                            return self._process_image_edit_task(
                                edit_query, first_image, file_type, session_id, user_id, lang, response_style
                            )
                        else:
                            # Marker present but no query, treat as error
                            bot_reply = "⚠️ " + self.app.modules["base"]._("Image editing request was empty", lang)
                            is_error = True
                    # Check if the response indicates a video generation request
                    elif isinstance(bot_reply, str) and bot_reply.strip().startswith("[-VIDEO-]"):
                        video_query = bot_reply.strip()[len("[-VIDEO-]") :].strip()
                        if video_query:
                            return self._requeue_video_task(
                                video_query,
                                session_id,
                                user_id,
                                lang,
                                response_style,
                                file_data=first_image,
                                file_type=file_type,
                                file_name=file_name,
                                user_class=user_class,
                                soundtrack_path=soundtrack_path,
                            )
                        else:
                            bot_reply = "⚠️ " + self.app.modules["base"]._("Video request was empty", lang)
                            is_error = True
                    # Check if the response indicates a NEW-image generation request
                    # ("draw something similar" — the attached images are examples)
                    elif isinstance(bot_reply, str) and bot_reply.strip().startswith("[-IMAGE-]"):
                        image_query = bot_reply.strip()[len("[-IMAGE-]") :].strip()
                        if image_query:
                            return self._process_image_gen_task(
                                image_query,
                                session_id,
                                user_id,
                                lang,
                                response_style,
                                images=images,
                            )
                        else:
                            bot_reply = "⚠️ " + self.app.modules["base"]._("Image generation request was empty", lang)
                            is_error = True
                    # Safety net: if model returned edit-like content without the required marker,
                    # treat as a model error, NOT an edit request.
                    elif isinstance(bot_reply, str) and "edit_prompt" in bot_reply:
                        self.app.logger.warning(
                            f"Multimodal model returned 'edit_prompt' without [-IMAGE-EDIT-] marker. "
                            f"Treating as classification error. Response prefix: {bot_reply[:100]}..."
                        )
                        bot_reply = "⚠️ " + self.app.modules["base"]._(
                            "Failed to process image request. Please try again.", lang
                        )
                        is_error = True
            else:
                bot_reply = "⚠️ " + (error or self.app.modules["base"]._("Invalid image", lang))
                process_time = round(time.time() - process_start, 1)
                is_error = True

        mm_model = "system" if is_error else (self._get_model_name("multimodal") or "unknown")
        model_type = "system" if is_error else "multimodal"
        return self._save_and_respond(
            session_id,
            bot_reply,
            mm_model,
            process_time,
            is_error=is_error,
            extra={"model_type": model_type},
            response_style=response_style,
        )

    def _process_image_chat_task_stream(
        self,
        task: dict[str, Any],
        file_data: str | list[str],
        file_type: str,
        file_name: str,
        message_text: str,
        session_id: str,
        current_time_str: str,
        lang: str,
        user_id: str,
        response_style: str = "neutral",
    ) -> dict[str, Any]:
        """Handle image+text with streaming. Buffers early tokens to detect [-IMAGE-EDIT-], [-VIDEO-] or [-IMAGE-] marker."""
        edit_marker = "[-IMAGE-EDIT-]"
        video_marker = "[-VIDEO-]"
        image_marker = "[-IMAGE-]"
        process_start = time.time()
        images = [file_data] if isinstance(file_data, str) else list(file_data)
        from app.utils import convert_to_supported_format_if_needed

        images = [convert_to_supported_format_if_needed(img, file_type, file_name)[0] for img in images if img]
        first_image = images[0] if images else ""

        # Status until the first stream_token arrives (auto-removed by the
        # frontend) — image analysis is especially slow on CPU.
        self._publish_stream_event(task, "task_progress", {"stage": "analyzing_image"})

        if "multimodal" not in self.app.modules or not self.app.modules["multimodal"].available:
            bot_reply = "⚠️ " + self.app.modules["base"]._("Multimodal model unavailable", lang)
            process_time = round(time.time() - process_start, 1)
            return self._save_and_respond(
                session_id,
                bot_reply,
                "system",
                process_time,
                is_error=True,
                extra={"model_type": "system"},
                response_style=response_style,
            )

        from app.utils import convert_to_supported_format_if_needed

        first_image = convert_to_supported_format_if_needed(first_image, file_type, file_name)[0]
        file_size = int((len(first_image) * 3) / 4) if first_image else 0
        is_valid, error = self.app.modules["multimodal"].validate_image(first_image, file_type, file_name, file_size)
        if not is_valid:
            bot_reply = "⚠️ " + (error or self.app.modules["base"]._("Invalid image", lang))
            process_time = round(time.time() - process_start, 1)
            return self._save_and_respond(
                session_id,
                bot_reply,
                "system",
                process_time,
                is_error=True,
                extra={"model_type": "system"},
                response_style=response_style,
            )

        # Multimodal model is always resident — no VRAM unload/wait needed.
        # Several images go out in ONE call; per-image fallback describes each
        # image separately and answers over the corpus (streaming path too —
        # the fallback answer is saved whole, no stream tokens are published).
        if len(images) > 1:
            stream_gen = self.app.modules["multimodal"].process_images_with_text_stream(
                images,
                message_text,
                current_time_str,
                lang=lang,
                session_id=session_id,
                response_style=response_style,
            )
        else:
            stream_gen = self.app.modules["multimodal"].process_image_with_text_stream(
                first_image,
                message_text,
                current_time_str,
                lang=lang,
                session_id=session_id,
                response_style=response_style,
            )

        full_response = ""
        cancelled = False

        # No text → no edit possible, stream directly
        if not message_text.strip():
            full_response = ""
            error_detected = False
            for token in stream_gen:
                full_response += token
                # Don't publish error tokens — they need the "⚠️ " prefix added by
                # _build_error_response. Mirrors _process_camera_task_stream.
                if not error_detected:
                    if self._is_llm_error_string(full_response):
                        error_detected = True
                    else:
                        self._publish_stream_token(task, token)
                if self._is_task_cancelled(task["id"]):
                    cancelled = True
                    break
            process_time = round(time.time() - process_start, 1)
            mm_model = self._get_model_name("multimodal") or "unknown"
            if cancelled:
                self.app.logger.info(f"Task {task['id']} cancelled during image chat stream")
                self._publish_stream_event(task, "stream_cancelled")
            if error_detected or self._is_llm_error_string(full_response):
                if len(images) > 1 and not cancelled:
                    fallback = self._stream_multi_image_fallback(
                        task, images, message_text, current_time_str, lang, session_id, response_style, process_time
                    )
                    if fallback is not None:
                        return fallback
                return self._build_error_response(session_id, full_response, process_time, lang, diagnostic_topic="models", task=task, user_id=user_id)
            return self._save_and_respond(
                session_id,
                full_response,
                mm_model,
                process_time,
                extra={"model_type": "multimodal"},
                response_style=response_style,
            )

        # Text present → buffer early tokens to detect edit marker
        buffer = ""
        released = False
        for token in stream_gen:
            full_response += token
            if not released:
                buffer += token
                if any(m in buffer for m in self._SVG_MARKERS):
                    for token in stream_gen:
                        full_response += token
                    self._publish_stream_event(task, "task_progress", {"stage": "creating_svg"})
                    answer, written, is_error = self._answer_image_svg(
                        full_response, first_image, file_type, file_name, user_id, lang
                    )
                    process_time = round(time.time() - process_start, 1)
                    return self._save_and_respond(
                        session_id,
                        answer,
                        "system" if is_error else "svg-trace",
                        process_time,
                        is_error=is_error,
                        extra={"model_type": "system"} if is_error else {"model_type": "svg"},
                        response_style=response_style,
                    )
                if edit_marker in buffer:
                    for token in stream_gen:
                        full_response += token
                    edit_query = full_response.split(edit_marker, 1)[1].strip()
                    if edit_query:
                        return self._process_image_edit_task(
                            edit_query,
                            first_image,
                            file_type,
                            session_id,
                            user_id,
                            lang,
                            response_style,
                            task=task,
                        )
                    bot_reply = "⚠️ " + self.app.modules["base"]._("Image editing request was empty", lang)
                    process_time = round(time.time() - process_start, 1)
                    return self._save_and_respond(
                        session_id,
                        bot_reply,
                        "unknown",
                        process_time,
                        is_error=True,
                        extra={"model_type": "system"},
                        response_style=response_style,
                    )
                if video_marker in buffer:
                    for token in stream_gen:
                        full_response += token
                    video_query = full_response.split(video_marker, 1)[1].strip()
                    if video_query:
                        return self._requeue_video_task(
                            video_query,
                            session_id,
                            user_id,
                            lang,
                            response_style,
                            file_data=first_image,
                            file_type=file_type,
                            file_name=file_name,
                            user_class=task.get("user_class", 2),
                            soundtrack_path=task.get("data", {}).get("soundtrack_path"),
                        )
                    bot_reply = "⚠️ " + self.app.modules["base"]._("Video request was empty", lang)
                    process_time = round(time.time() - process_start, 1)
                    return self._save_and_respond(
                        session_id,
                        bot_reply,
                        "unknown",
                        process_time,
                        is_error=True,
                        extra={"model_type": "system"},
                        response_style=response_style,
                    )
                if image_marker in buffer:
                    for token in stream_gen:
                        full_response += token
                    image_query = full_response.split(image_marker, 1)[1].strip()
                    if image_query:
                        return self._process_image_gen_task(
                            image_query,
                            session_id,
                            user_id,
                            lang,
                            response_style,
                            task=task,
                            images=images,
                        )
                    bot_reply = "⚠️ " + self.app.modules["base"]._("Image generation request was empty", lang)
                    process_time = round(time.time() - process_start, 1)
                    return self._save_and_respond(
                        session_id,
                        bot_reply,
                        "unknown",
                        process_time,
                        is_error=True,
                        extra={"model_type": "system"},
                        response_style=response_style,
                    )
                if len(buffer) > 100:
                    self._publish_stream_token(task, buffer)
                    released = True
                    buffer = ""
            else:
                self._publish_stream_token(task, token)

            if self._is_task_cancelled(task["id"]):
                cancelled = True
                break

        is_stream_error = self._is_llm_error_string(full_response)
        if buffer and not (is_stream_error and len(images) > 1):
            self._publish_stream_token(task, buffer)

        process_time = round(time.time() - process_start, 1)
        mm_model = self._get_model_name("multimodal") or "unknown"
        if cancelled:
            self.app.logger.info(f"Task {task['id']} cancelled during image chat stream")
            self._publish_stream_event(task, "stream_cancelled")
        if is_stream_error:
            if len(images) > 1 and not cancelled:
                fallback = self._stream_multi_image_fallback(
                    task, images, message_text, current_time_str, lang, session_id, response_style, process_time
                )
                if fallback is not None:
                    return fallback
            return self._build_error_response(session_id, full_response, process_time, lang, diagnostic_topic="models", task=task, user_id=user_id)
        return self._save_and_respond(
            session_id,
            full_response,
            mm_model,
            process_time,
            extra={"model_type": "multimodal"},
            response_style=response_style,
        )

    def _stream_multi_image_fallback(
        self,
        task: dict[str, Any],
        images: list[str],
        message_text: str,
        current_time_str: str,
        lang: str,
        session_id: str,
        response_style: str,
        process_time: float,
    ) -> dict[str, Any] | None:
        """When the joint multi-image streaming call errors (context too long /
        VRAM), describe each image separately and answer over the descriptions.
        Returns the fallback response dict, or None when the fallback failed
        (the caller then surfaces the original error)."""
        bot_reply, error = self._describe_images_fallback(
            images, message_text, current_time_str, lang, session_id, response_style
        )
        if error or not bot_reply:
            self.logger.warning(f"Multi-image stream fallback failed: {error}")
            return None
        mm_model = self._get_model_name("multimodal") or "unknown"
        return self._save_and_respond(
            session_id,
            bot_reply,
            mm_model,
            process_time,
            extra={"model_type": "multimodal"},
            response_style=response_style,
        )

    def _process_audio_task(
        self, task: dict[str, Any], request_data: dict[str, Any], session_id: str, user_id: str, lang: str
    ) -> dict[str, Any]:
        """Process audio file (voice message or audio upload) via transcription."""
        file_data = request_data.get("file_data")
        file_type = request_data.get("file_type")
        file_name = request_data.get("file_name")
        voice_record = request_data.get("voice_record", False)
        user_class = task.get("user_class", 2)

        process_start_time = time.time()

        audio_module = self.app.modules.get("audio")
        if not audio_module:
            process_time = round(time.time() - process_start_time, 1)
            error_msg = "⚠️ " + self._diagnosed_error_text(
                session_id,
                self.app.modules["base"]._("Audio service unavailable", lang),
                lang,
                "voice",
                task,
                user_id,
            )
            completion_time_for_db = get_current_time_in_timezone_for_db(self.app)
            message_id = save_message(
                session_id, "assistant", error_msg, model_name="system", response_time=str(process_time)
            )
            return {
                "response": error_msg,
                "session_id": session_id,
                "model_used": "system",
                "assistant_timestamp": completion_time_for_db,
                "response_time": process_time,
                "is_error": True,
                "message_id": message_id,
            }

        try:
            transcribed_text = audio_module.transcribe(file_data, file_type, file_name, lang=lang)
        except AudioTooLongError as exc:
            error_text = self.app.modules["base"]._(
                "The recording is {seconds} seconds long; the limit is {limit} seconds.", lang=lang
            ).format(seconds=round(exc.duration), limit=exc.limit)
            error_msg = "⚠️ " + error_text
            process_time = round(time.time() - process_start_time, 1)
            completion_time_for_db = get_current_time_in_timezone_for_db(self.app)
            message_id = save_message(
                session_id, "assistant", error_msg, model_name="system", response_time=str(process_time)
            )
            return {
                "response": error_msg,
                "session_id": session_id,
                "model_used": "system",
                "assistant_timestamp": completion_time_for_db,
                "response_time": process_time,
                "is_error": True,
                "message_id": message_id,
            }
        process_time = round(time.time() - process_start_time, 1)

        if transcribed_text is None:
            error_msg = "⚠️ " + self._diagnosed_error_text(
                session_id,
                self.app.modules["base"]._("Failed to recognize speech", lang),
                lang,
                "voice",
                task,
                user_id,
            )
            completion_time_for_db = get_current_time_in_timezone_for_db(self.app)
            message_id = save_message(
                session_id, "assistant", error_msg, model_name="system", response_time=str(process_time)
            )
            return {
                "response": error_msg,
                "session_id": session_id,
                "model_used": "system",
                "assistant_timestamp": completion_time_for_db,
                "response_time": process_time,
                "is_error": True,
                "message_id": message_id,
            }

        from flask_babel import force_locale

        with force_locale(lang):
            prefix = "🎤 " + self.app.modules["base"]._("Transcribed", lang) + ": "

        system_content = json.dumps({"prefix": prefix, "text": transcribed_text}, ensure_ascii=False)

        transcribed_message_id = save_message(
            session_id, "assistant", system_content, model_name="whisper", response_time=str(process_time)
        )

        if voice_record:
            response_style = request_data.get("response_style", "neutral")
            text_request_data = {
                "type": "text",
                "text": transcribed_text,
                "preview": (transcribed_text[:50] + "...")
                if transcribed_text
                else self.app.modules["base"]._("Voice request", lang),
                "response_style": response_style,
            }
            if request_data.get("doc_ids"):
                text_request_data["doc_ids"] = [str(value) for value in request_data["doc_ids"] if value]
            new_request_id, _ = self.add_request(user_id, session_id, text_request_data, user_class, lang=lang)

            return {
                "transcribed_text": transcribed_text,
                "transcribed_message_id": transcribed_message_id,
                "request_id": new_request_id,
                "session_id": session_id,
                "response_time": process_time,
            }
        else:
            return {
                "transcribed_text": transcribed_text,
                "transcribed_message_id": transcribed_message_id,
                "session_id": session_id,
                "response_time": process_time,
            }

    def _text_asks_for_media(
        self,
        text: str,
        session_id: str,
        user_id: str,
        lang: str,
        request_data: dict[str, Any],
        task: dict[str, Any] | None,
    ) -> bool:
        """Does the typed text ask for a video or a song?

        Used before transcribing an attached audio file: those two intents make
        the file a soundtrack, not a question, so Whisper has nothing to do with
        it. A router failure answers ``False`` — transcription is the safe side.
        """
        base = self.app.modules["base"]
        try:
            recent_context = base.build_router_context(
                session_id,
                user_id,
                text,
                lang,
                exclude_message_id=(task or {}).get("data", {}).get("current_message_id"),
                marker_hints=not base.KERNEL_ENABLED,
            )
            result = base.process_message(
                text,
                get_current_time_in_timezone(self.app),
                lang=lang,
                session_id=session_id,
                response_style=request_data.get("response_style", "neutral"),
                user_id=user_id,
                recent_context=recent_context,
            )
        except Exception as exc:  # noqa: BLE001 - transcription is the safe fallback
            self.logger.warning(f"Pre-transcription route failed: {exc}")
            return False
        if not isinstance(result, dict) or result.get("error"):
            return False
        if result.get("action") == "video":
            return True
        return "generate_music" in (result.get("tools") or [])

    def _process_transcribe_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Process audio transcription task asynchronously.

        A message may carry several audio items — one voice recording plus audio
        files, at most ``MAX_CHAT_AUDIO`` in total — and every one of them is
        transcribed in order: the transcripts join the question, so the message
        is always answered (a plain audio file next to a typed question used to
        be transcribed and left unanswered, because the answer was gated on the
        voice-recording flag). An item that cannot be read is skipped; the
        localized error appears only when nothing at all was recognized.
        """
        user_id = task["user_id"]
        session_id = task["session_id"]
        request_data = task["data"]
        lang = task.get("lang", "ru")
        user_class = task.get("user_class", 2)

        audio_module = self.app.modules.get("audio")
        if not audio_module:
            error_msg = self._diagnosed_error_text(
                session_id,
                self.app.modules["base"]._("Audio service unavailable", lang),
                lang,
                "voice",
                task,
                user_id,
            )
            message_id = save_message(
                session_id, "assistant", "⚠️ " + error_msg, model_name="system", response_time="0"
            )
            return {"error": error_msg, "session_id": session_id, "is_error": True, "message_id": message_id}

        # A CPU transcription loads ~1.7 GB of model; the GPU profile needs the
        # card. Both go through the guards so the wait is explicit, not a swap
        # storm or an OOM kill. A queue object without a config is a test stub.
        config = getattr(self.app, "config", None)
        if config is not None:
            from app.resource_manager import get_resource_manager

            rm = get_resource_manager()
            if config.get("WHISPER_GPU"):
                if not rm.ensure_vram_for("whisper"):
                    raw_error = self._gpu_refusal_message(lang, "GPU memory unavailable. Try again in a moment.")
                    error_msg = self._diagnosed_error_text(
                        session_id, raw_error, lang, "voice", task, user_id
                    )
                    message_id = save_message(
                        session_id, "assistant", "⚠️ " + error_msg, model_name="system", response_time="0"
                    )
                    return {"error": error_msg, "session_id": session_id, "is_error": True, "message_id": message_id}
                rm._model_last_used["whisper"] = time.time()
            elif not rm.ensure_ram_for("whisper"):
                refusal = rm.last_refusal or {}
                raw_error = self.app.modules["base"]._(
                    "Not enough RAM for {service}: {needed} MB needed, {available} MB available.",
                    lang=lang,
                ).format(
                    service="Whisper",
                    needed=refusal.get("needed_mb"),
                    available=refusal.get("available_mb"),
                )
                error_msg = self._diagnosed_error_text(
                    session_id, raw_error, lang, "voice", task, user_id
                )
                message_id = save_message(
                    session_id, "assistant", "⚠️ " + error_msg, model_name="system", response_time="0"
                )
                return {"error": error_msg, "session_id": session_id, "is_error": True, "message_id": message_id}

        # Every audio item of the message in attachment order (the route puts a
        # voice recording first); a legacy single-audio payload — a requeued
        # task, the /v1 API — is read from the flat fields.
        audios = [a for a in (request_data.get("audios") or []) if isinstance(a, dict) and a.get("data")]
        if not audios and request_data.get("file_data"):
            audios = [
                {
                    "data": request_data.get("file_data"),
                    "type": request_data.get("file_type"),
                    "name": request_data.get("file_name"),
                }
            ]

        from flask_babel import force_locale

        # A soundtrack is not speech. With typed text and no voice recording the
        # router decides the role of the file (design 2026-12-02): when the text
        # asks for a video or a song, Whisper is not spent on the file and no
        # transcript of it appears as the question. Measured 2026-12-02: a song
        # attached to a request to make a video with sound was transcribed into
        # a Whisper credit line while the clip was never muxed.
        typed_text = str(request_data.get("text") or "").strip()
        has_voice_item = any(str(item.get("role") or "") == "voice" for item in audios)
        asks_for_media = False
        if typed_text and not has_voice_item and request_data.get("soundtrack_path"):
            # The router call loads the chat model, so it waits its turn like any
            # other GPU task. A worker that already holds the lock for this task
            # must not be asked for it again — `_gpu_lock` is not reentrant.
            if self._get_model_for_task(task) in _GPU_LOCK_MODELS:
                asks_for_media = self._text_asks_for_media(
                    typed_text, session_id, user_id, lang, request_data, task
                )
            else:
                self._publish_stream_event(task, "task_progress", {"stage": "waiting_for_gpu"})
                with self._gpu_lock:
                    asks_for_media = self._text_asks_for_media(
                        typed_text, session_id, user_id, lang, request_data, task
                    )
        file_is_soundtrack = bool(asks_for_media)

        transcribed: list[str] = []
        too_long_errors: list[str] = []
        process_time = 0.0
        transcribed_message_id = None
        for audio in audios:
            if file_is_soundtrack and str(audio.get("role") or "") != "voice":
                continue
            started = time.time()
            try:
                text = audio_module.transcribe(audio.get("data"), audio.get("type"), audio.get("name"), lang=lang)
            except AudioTooLongError as exc:
                process_time += time.time() - started
                too_long_errors.append(
                    self.app.modules["base"]._(
                        "The recording is {seconds} seconds long; the limit is {limit} seconds.", lang=lang
                    ).format(seconds=round(exc.duration), limit=exc.limit)
                )
                continue
            process_time += time.time() - started
            text = str(text or "").strip()
            if not text:
                continue
            transcribed.append(text)
            name = str(audio.get("name") or "")
            # With several items the file name tells the transcripts apart; a
            # lone one keeps the familiar plain label.
            suffix = f" ({name})" if name and len(audios) > 1 else ""
            with force_locale(lang):
                prefix = "🎤 " + self.app.modules["base"]._("Transcribed", lang) + suffix + ": "
            transcribed_message_id = save_message(
                session_id,
                "assistant",
                json.dumps({"prefix": prefix, "text": text}, ensure_ascii=False),
                model_name="whisper",
                response_time=str(round(process_time, 1)),
            )

        if too_long_errors and (transcribed or str(request_data.get("text") or "").strip() or file_is_soundtrack):
            for error_text in too_long_errors:
                save_message(
                    session_id, "assistant", "⚠️ " + error_text, model_name="system", response_time="0"
                )

        # A typed question about an attached image or clip must still be answered
        # when the audio has no speech: the visual is the subject (measured
        # 2026-12-07, F41/F49 — the turn ended with "Failed to recognize speech").
        if not transcribed and not file_is_soundtrack and not str(request_data.get("text") or "").strip():
            if too_long_errors:
                error_msg = too_long_errors[0]
            else:
                error_msg = self._diagnosed_error_text(
                    session_id,
                    self.app.modules["base"]._("Failed to recognize speech", lang),
                    lang,
                    "voice",
                    task,
                    user_id,
                )
            message_id = save_message(
                session_id, "assistant", "⚠️ " + error_msg, model_name="system", response_time="0"
            )
            return {"error": error_msg, "session_id": session_id, "is_error": True, "message_id": message_id}

        transcribed_text = "\n\n".join(transcribed)
        process_time = round(process_time, 1)

        # The router reads the utterance, the model reads the labelled
        # conversation. Measured 2026-11-27: with the label in front, a dictated
        # "How are things in the kitchen?" reached the request kernel as
        # "Transcription of the voice message: …" and came back intent=none at
        # 0.95 confidence — a sentence about a transcript is not a request, so
        # the camera route was never taken.
        typed = str(request_data.get("text") or "").strip()
        routing_text = typed or transcribed_text
        with force_locale(lang):
            transcript_label = self.app.modules["base"]._("Transcribed from the voice message", lang)
        labelled = f"{transcript_label}: {transcribed_text}"
        if not transcribed_text:
            # The file is a soundtrack: the typed text is the whole request.
            answer_text = typed
        elif typed:
            answer_text = f"{typed}\n\n{labelled}"
        else:
            answer_text = labelled
        # The chat model sees text only: without a name it reads the transcript
        # and answers that no recording is attached (observed live: an "isolate
        # the voice" request plus an mp3 came back as "the message carries no
        # attached audio file", and the tool was never called).
        # The attachment sentence is evidence for the answering turn, never for
        # the router: appended to the routing text it turned a dictated "How are
        # things in the kitchen?" into intent=none (measured 2026-11-27), because
        # the kernel reads the message as a statement about a file.
        names = [str(item.get("name") or "") for item in audios if item.get("name")]
        audio_note = ""
        if names:
            with force_locale(lang):
                attached = self.app.modules["base"]._("The message carries an attached audio file", lang)
            audio_note = f"{attached}: {', '.join(names)}"
        if transcribed_text:
            preview = transcribed_text[:50] + "..."
        elif typed:
            preview = typed[:50] + "..."
        else:
            preview = self.app.modules["base"]._("Voice request", lang=lang)
        response_style = request_data.get("response_style", "neutral")
        images = [img for img in (request_data.get("images") or []) if img]
        image_data = request_data.get("image_data")

        if request_data.get("doc_file_data"):
            # A document attached next to the audio scopes the answer (the same
            # doc_chat chain a document-only message takes), with the transcripts
            # as the question — the document used to win the request type and the
            # audio was never transcribed.
            requeue_request_data: dict[str, Any] = {
                "type": "doc_chat",
                "text": answer_text,
                "doc_file_data": request_data.get("doc_file_data"),
                "doc_file_type": request_data.get("doc_file_type"),
                "doc_file_name": request_data.get("doc_file_name"),
                "preview": preview,
                "response_style": response_style,
                "stream": True,
            }
            if images:
                requeue_request_data["images"] = images
        elif image_data:
            # Image + audio: requeue as image task (multimodal processing).
            # Multi-attachment: extra images beyond the primary one travel
            # in "images" and reach the joint vision call.
            requeue_request_data = {
                "type": "image",
                "text": answer_text,
                "file_data": image_data,
                "file_type": request_data.get("image_type"),
                "file_name": request_data.get("image_name"),
                "preview": preview,
                "response_style": response_style,
                "stream": True,
            }
            extra_images = [img for img in images if img != image_data]
            if extra_images:
                requeue_request_data["images"] = [image_data] + extra_images
        else:
            # No image and no document: continue as a text task (router
            # processing). Every audio message is answered — a plain audio file
            # next to a typed question used to be left unanswered.
            requeue_request_data = {
                "type": "text",
                "text": routing_text,
                "display_text": typed,
                "preview": preview,
                "response_style": response_style,
                "stream": True,
            }

        # The audio message id survives the requeue, so a tool that runs in the
        # answering turn can still reach the attachment it belongs to.
        if answer_text != routing_text:
            requeue_request_data["voice_context"] = answer_text
        if audio_note:
            requeue_request_data["audio_note"] = audio_note
        # The video task reads the file when the router names a video intent.
        if request_data.get("soundtrack_path"):
            requeue_request_data["soundtrack_path"] = request_data["soundtrack_path"]
        # A clip attached to the message is the visual half of a mux; the text
        # task hands it to the router's video branch.
        if request_data.get("video_path"):
            requeue_request_data["video_path"] = request_data["video_path"]
        requeue_request_data.setdefault(
            "current_message_id", (task.get("data") or {}).get("current_message_id")
        )
        new_request_id, _ = self.app.request_queue.add_request(
            user_id, session_id, requeue_request_data, user_class, lang=lang
        )
        return {
            "transcribed_text": transcribed_text,
            "transcribed_message_id": transcribed_message_id,
            "request_id": new_request_id,
            "session_id": session_id,
            "response_time": process_time,
            "assistant_timestamp": get_current_time_in_timezone_for_db(self.app),
        }

    def _publish_document_event(self, user_id: str, doc_id: str, index_status: str) -> None:
        """Publish a document_indexed event to the user's SSE stream."""
        _publish_document_index_event(self.app, user_id, doc_id, index_status)

    def _process_doc_chat_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Handle a chat message with an attached document: save it as a full
        user document, run the shared indexing pipeline (text extraction or
        page OCR), then re-queue the question as a normal text request with
        doc_ids so the router serves it through RAG."""
        task_id = task.get("id", "unknown")
        data = task.get("data", {})
        user_id = task["user_id"]
        session_id = task["session_id"]
        lang = task.get("lang", "ru")
        message_text = data.get("text", "")
        doc_b64 = data.get("doc_file_data") or ""
        doc_name = data.get("doc_file_name") or "document"

        self.app.logger.info(f"_process_doc_chat_task: STARTING for task {task_id}")

        if not doc_b64:
            return self._build_error_response(
                session_id,
                self.app.modules["base"]._("No file provided", lang),
                0,
                lang,
            )

        import base64

        try:
            doc_bytes = base64.b64decode(doc_b64)
        except Exception:
            doc_bytes = b""

        # Save as a full user document (same layout as Documents uploads).
        documents_folder = self.app.config["DOCUMENTS_FOLDER"]
        user_folder = os.path.join(documents_folder, user_id)
        os.makedirs(user_folder, exist_ok=True)
        doc_id = uuid.uuid4().hex
        safe_ext = os.path.splitext(doc_name)[1].lower() or ".bin"
        safe_filename = f"{doc_id}{safe_ext}"
        file_path = os.path.join(user_folder, safe_filename)
        with open(file_path, "wb") as f:
            f.write(doc_bytes)

        save_document(
            user_id,
            doc_id,
            doc_name,
            len(doc_bytes),
            safe_ext,
            os.path.join(user_id, safe_filename),
            source="chat",
        )
        update_document_index_status(doc_id, INDEX_STATUS_INDEXING)
        self._publish_document_event(user_id, doc_id, INDEX_STATUS_INDEXING)

        success, _message, _embedding_model, _published = _run_document_indexing(
            self.app,
            doc_id,
            file_path,
            user_id,
            indexing_started_at=None,
            publish=lambda status: self._publish_document_event(user_id, doc_id, status),
            lang=lang,
        )
        if not success:
            update_document_index_status(doc_id, INDEX_STATUS_FAILED)
            self._publish_document_event(user_id, doc_id, INDEX_STATUS_FAILED)
            from flask_babel import gettext as _

            with force_locale(lang):
                error_text = _(
                    "Could not index the attached document. It was saved to your Documents; try again later."
                )
            return self._build_error_response(session_id, error_text, 0, lang, diagnostic_topic="documents_upload", task=task, user_id=user_id)

        # Re-queue the question as a normal text task carrying the new doc_ids
        # (+ images for the visual context, if any were attached).
        requeue_data: dict[str, Any] = {
            "type": "text",
            "text": message_text,
            "doc_ids": [doc_id] + [
                str(value) for value in (data.get("doc_ids") or []) if value and str(value) != doc_id
            ],
            "current_message_id": data.get("current_message_id"),
            "preview": data.get("preview"),
            "response_style": data.get("response_style", "neutral"),
            "stream": data.get("stream", True),
        }
        images = data.get("images")
        if images:
            requeue_data["images"] = images
        self.last_request_data = requeue_data
        request_id, position_info = self.add_request(
            user_id, session_id, requeue_data, task.get("user_class", 2), lang=lang
        )
        self.app.logger.info(f"_process_doc_chat_task: doc {doc_id} indexed; requeued request_id={request_id}")
        return {
            "status": "requeued",
            "request_id": request_id,
            "session_id": session_id,
            "doc_id": doc_id,
            "position": position_info.get("position", 0),
        }

    def _process_index_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Index a document and store embeddings in Qdrant."""
        task_id = task.get("id", "unknown")
        self.app.logger.info(f"_process_index_task: STARTING for task {task_id}")

        data = task.get("data", {})
        doc_id = data.get("doc_id")
        file_path = data.get("file_path")
        user_id = task["user_id"]
        if data.get("preserve_indexing_started_at"):
            indexing_started_at = None
            update_document_index_status(doc_id, INDEX_STATUS_INDEXING)
        else:
            indexing_started_at = get_current_time_for_db()
            update_document_index_status(doc_id, INDEX_STATUS_INDEXING, indexing_started_at=indexing_started_at)
        self._publish_document_event(user_id, doc_id, INDEX_STATUS_INDEXING)
        success, message, embedding_model, raised = _run_document_indexing(
            self.app,
            doc_id,
            file_path,
            user_id,
            indexing_started_at,
            lambda status: self._publish_document_event(user_id, doc_id, status),
            lang=task.get("lang", "ru"),
        )
        if success:
            self.app.logger.info(f"Set embedding_model for doc {doc_id} to {embedding_model}")
            return {"success": True, "message": message, "doc_id": doc_id}
        if not raised and str(file_path).lower().endswith(".pdf") and message == "Failed to extract text from document":
            self.app.logger.info(f"PDF {doc_id} has no extractable text; queueing page OCR")
            update_document_index_status(doc_id, INDEX_STATUS_PENDING)
            self._publish_document_event(user_id, doc_id, INDEX_STATUS_PENDING)
            self.app.request_queue.add_request(
                user_id=user_id,
                session_id="",
                request_data={
                    "type": "describe_document_pdf",
                    "doc_id": doc_id,
                    "file_path": file_path,
                    "preserve_indexing_started_at": True,
                },
                user_class=task.get("user_class", 100),
                lang=task.get("lang", "ru"),
            )
            return {"success": True, "message": "Scanned PDF queued for OCR", "doc_id": doc_id}
        update_document_index_status(doc_id, INDEX_STATUS_FAILED)
        self._publish_document_event(user_id, doc_id, INDEX_STATUS_FAILED)
        return {"success": False, "error": message, "doc_id": doc_id}

    def _process_describe_document_image_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Describe an uploaded image using the multimodal model and save the result
        as a companion .recognized_text file for RAG indexing."""
        task_id = task.get("id", "unknown")
        self.app.logger.info(f"_process_describe_document_image_task: STARTING for task {task_id}")

        data = task.get("data", {})
        doc_id = data.get("doc_id")
        file_path = data.get("file_path")
        user_id = task["user_id"]
        lang = task.get("lang", "ru")

        if not doc_id or not file_path:
            error_msg = "Missing doc_id or file_path in task data"
            self.app.logger.error(f"_process_describe_document_image_task: {error_msg}")
            if doc_id:
                update_document_index_status(doc_id, INDEX_STATUS_FAILED)
                self._publish_document_event(user_id, doc_id, INDEX_STATUS_FAILED)
            return {"success": False, "error": error_msg, "doc_id": doc_id}

        is_pdf = str(file_path).lower().endswith(".pdf")

        # Get the multimodal module
        multimodal = self.app.modules.get("multimodal")
        if not multimodal or (not is_pdf and not multimodal.available):
            error_msg = "Multimodal module unavailable"
            self.app.logger.error(f"_process_describe_document_image_task: {error_msg}")
            update_document_index_status(doc_id, INDEX_STATUS_FAILED)
            self._publish_document_event(user_id, doc_id, INDEX_STATUS_FAILED)
            return {"success": False, "error": error_msg, "doc_id": doc_id}

        # Resolve full file path
        import base64
        import os

        from app.database import get_db

        documents_folder = self.app.config.get("DOCUMENTS_FOLDER", "/app/documents")
        full_path = os.path.join(documents_folder, file_path)

        if not os.path.exists(full_path):
            error_msg = f"Image file not found: {full_path}"
            self.app.logger.error(f"_process_describe_document_image_task: {error_msg}")
            update_document_index_status(doc_id, INDEX_STATUS_FAILED)
            self._publish_document_event(user_id, doc_id, INDEX_STATUS_FAILED)
            return {"success": False, "error": error_msg, "doc_id": doc_id}

        if is_pdf:
            update_document_index_status(doc_id, INDEX_STATUS_INDEXING)
        else:
            update_document_index_status(doc_id, INDEX_STATUS_INDEXING, indexing_started_at=get_current_time_for_db())
        self._publish_document_event(user_id, doc_id, INDEX_STATUS_INDEXING)

        # Set for every document, not only for a PDF: the flag is read after the
        # work for both branches, and a missing name killed the whole image
        # description with UnboundLocalError (measured 2026-11-27).
        ocr_partial = False
        try:
            descriptions = []
            if is_pdf:
                if not multimodal.available:
                    raise RuntimeError("Multimodal module unavailable")
                page_count_result = subprocess.run(["pdfinfo", full_path], capture_output=True, text=True, timeout=30)
                page_count_match = re.search(r"^Pages:\s+(\d+)\s*$", page_count_result.stdout, re.MULTILINE)
                if page_count_result.returncode != 0 or not page_count_match:
                    detail = page_count_result.stderr.strip() or "unable to determine page count"
                    raise RuntimeError(f"Failed to read PDF page count: {detail}")
                page_count = int(page_count_match.group(1))
                # Time budget: a 25 MB scan may hold hundreds of pages; after
                # the budget the collected pages are indexed and the user is
                # notified how far recognition got.
                ocr_budget_s = int(self.app.config.get("OCR_TIME_BUDGET_S", 1800))
                ocr_deadline = time.monotonic() + ocr_budget_s if ocr_budget_s > 0 else None
                ocr_partial = False
                ocr_quota_hit = False
                from app.index_budget import charge_ocr_page

                with tempfile.TemporaryDirectory(prefix="flai-pdf-ocr-") as temp_dir:
                    for page_number in range(1, page_count + 1):
                        if ocr_deadline is not None and page_number > 1 and time.monotonic() > ocr_deadline:
                            ocr_partial = True
                            self.app.logger.warning(
                                f"OCR time budget expired for doc {doc_id} after page {page_number - 1}/{page_count}"
                            )
                            break
                        if not charge_ocr_page(self.app, user_id):
                            ocr_partial = True
                            ocr_quota_hit = True
                            self.app.logger.warning(
                                f"OCR daily page quota reached for {user_id} at page {page_number}/{page_count}"
                            )
                            break
                        prefix = os.path.join(temp_dir, "page")
                        render_result = subprocess.run(
                            [
                                "pdftoppm",
                                "-f",
                                str(page_number),
                                "-l",
                                str(page_number),
                                "-singlefile",
                                "-jpeg",
                                "-scale-to",
                                "1536",
                                full_path,
                                prefix,
                            ],
                            capture_output=True,
                            text=True,
                            timeout=60,
                        )
                        page_image = f"{prefix}.jpg"
                        if render_result.returncode != 0 or not os.path.exists(page_image):
                            detail = render_result.stderr.strip() or f"failed to render page {page_number}"
                            raise RuntimeError(f"PDF page rendering failed: {detail}")
                        with open(page_image, "rb") as image_file:
                            image_b64 = base64.b64encode(image_file.read()).decode("ascii")
                        description, error = multimodal.describe_image_for_rlm(image_b64, lang)
                        if error:
                            raise RuntimeError(f"Multimodal description failed for PDF page {page_number}: {error}")
                        if not description or not description.strip():
                            raise RuntimeError(
                                f"Multimodal model returned empty description for PDF page {page_number}"
                            )
                        descriptions.append(f"--- Page {page_number} ---\n{description.strip()}")
            else:
                # Read image as base64
                with open(full_path, "rb") as f:
                    image_bytes = f.read()
                image_b64 = base64.b64encode(image_bytes).decode("ascii")

                # Get description from multimodal model
                self.app.logger.info(f"Describing image for doc {doc_id} using multimodal model")
                description, error = multimodal.describe_image_for_rlm(image_b64, lang)

                if error:
                    self.app.logger.error(f"Multimodal description failed for doc {doc_id}: {error}")
                    return {"success": False, "error": error, "doc_id": doc_id}

                if not description or not description.strip():
                    error_msg = "Multimodal model returned empty description"
                    self.app.logger.error(f"_process_describe_document_image_task: {error_msg}")
                    return {"success": False, "error": error_msg, "doc_id": doc_id}

                descriptions.append(description.strip())

            if is_pdf and ocr_quota_hit and not descriptions:
                update_document_index_status(doc_id, INDEX_STATUS_FAILED)
                self._publish_document_event(user_id, doc_id, INDEX_STATUS_FAILED)
                error_text = self.app.modules["base"]._(
                    "Daily OCR page limit reached; try again tomorrow.", lang=lang
                )
                save_message(
                    session_id=task.get("session_id") or "",
                    role="assistant",
                    content=str(error_text),
                    model_name="system",
                    response_time="0",
                )
                return {"success": False, "error": "Daily OCR page limit reached", "doc_id": doc_id}

            description = "\n\n".join(descriptions)

            # Save as companion .recognized_text file
            base_dir = os.path.dirname(full_path)
            base_name = os.path.splitext(os.path.basename(full_path))[0]
            recognized_path = os.path.join(base_dir, f"{base_name}.recognized_text")

            with open(recognized_path, "w", encoding="utf-8") as f:
                f.write(description)

            self.app.logger.info(f"Saved recognized text for doc {doc_id} to {recognized_path}")

            # Update document with description_model
            multimodal_model_name = self._get_model_name("multimodal") or "unknown"
            with get_db() as conn:
                c = conn.cursor()
                c.execute(
                    """
                    UPDATE documents
                    SET description_model = %s
                    WHERE id = %s
                    """,
                    (multimodal_model_name, doc_id),
                )
                conn.commit()

            update_document_index_status(doc_id, INDEX_STATUS_PENDING)

            # Re-queue index_document for the .recognized_text file
            self.app.request_queue.add_request(
                user_id=user_id,
                session_id="",
                request_data={
                    "type": "index_document",
                    "doc_id": doc_id,
                    "file_path": recognized_path,
                    "preserve_indexing_started_at": True,
                },
                user_class=task.get("user_class", 100),
                lang=lang,
            )

            self.app.logger.info(f"Re-queued index_document for recognized text of doc {doc_id}")
            self._publish_document_event(user_id, doc_id, INDEX_STATUS_PENDING)
            if ocr_partial:
                # The budget expired mid-document: tell the user how far the
                # recognition went; the collected pages are already queued.
                from flask_babel import force_locale
                from flask_babel import gettext as _

                with force_locale(lang):
                    if ocr_quota_hit:
                        partial_notice = _(
                            "Daily OCR page limit reached: recognized the first {pages} of {total} pages. "
                            "They are being indexed now."
                        ).format(pages=len(descriptions), total=page_count)
                    else:
                        partial_notice = _(
                            "OCR time budget reached: recognized the first {pages} of {total} pages. "
                            "They are being indexed now."
                        ).format(pages=len(descriptions), total=page_count)
                save_message(
                    session_id=task.get("session_id") or "",
                    role="assistant",
                    content=partial_notice,
                    model_name="system",
                    response_time="0",
                )
            message = (
                "PDF pages described and indexing queued"
                if full_path.lower().endswith(".pdf")
                else "Image described and indexing queued"
            )
            return {"success": True, "message": message, "doc_id": doc_id}

        except Exception as e:
            self.app.logger.error(f"Describe image failed for doc {doc_id}: {e}")
            update_document_index_status(doc_id, INDEX_STATUS_FAILED)
            self._publish_document_event(user_id, doc_id, INDEX_STATUS_FAILED)
            return {"success": False, "error": str(e), "doc_id": doc_id}

    def _process_reindex_all_task(self, task: dict[str, Any]) -> dict[str, Any]:
        self.app.logger.info("Starting reindex of all documents with new embedding model.")
        from app.database import get_db

        from .db import get_current_time_for_db

        rag = self.app.modules.get("rag")
        if not rag or not rag.available:
            self.app.logger.error("RAG module not available for reindexing")
            error_msg = self.app.modules["base"]._("RAG module unavailable", task.get("lang", "ru"))
            return {"success": False, "error": error_msg}

        batch_size = 50
        offset = 0
        total = 0
        success_count = 0
        fail_count = 0
        all_doc_ids = []

        while True:
            with get_db() as conn:
                c = conn.cursor()
                c.execute("SELECT id, user_id, file_path FROM documents LIMIT %s OFFSET %s", (batch_size, offset))
                documents = c.fetchall()

            if not documents:
                break

            total += len(documents)
            doc_ids = [doc["id"] for doc in documents]
            all_doc_ids.extend(doc_ids)

            placeholders = ",".join(["%s"] * len(doc_ids))
            with get_db() as conn:
                c = conn.cursor()
                c.execute(
                    f"""
                    UPDATE documents
                    SET index_status = %s, indexed_at = NULL, indexing_started_at = NULL, embedding_model = NULL
                    WHERE id IN ({placeholders})
                """,
                    [INDEX_STATUS_PENDING] + doc_ids,
                )

            self.app.logger.info(f"Reindexing batch of {len(documents)} documents (offset={offset})")

            for doc in documents:
                doc_id = doc["id"]
                user_id = doc["user_id"]
                file_path = doc["file_path"]
                documents_folder = self.app.config["DOCUMENTS_FOLDER"]
                full_path = os.path.join(documents_folder, file_path)

                if not os.path.exists(full_path):
                    self.app.logger.warning(f"Document file not found: {full_path}, skipping")
                    update_document_index_status(doc_id, INDEX_STATUS_FAILED)
                    self._publish_document_event(user_id, doc_id, INDEX_STATUS_FAILED)
                    fail_count += 1
                    continue

                try:
                    rag.delete_document(doc_id, user_id)
                except Exception as e:
                    self.app.logger.error(f"Failed to delete old vectors for doc {doc_id}: {e}")

                try:
                    indexing_started_at = get_current_time_for_db()
                    update_document_index_status(doc_id, INDEX_STATUS_INDEXING, indexing_started_at=indexing_started_at)
                    success, message = rag.index_document(user_id, doc_id, full_path)
                    if success:
                        indexed_at = get_current_time_for_db()
                        embedding_model = self._get_model_name("embedding") or "unknown"
                        update_document_index_status(
                            doc_id, INDEX_STATUS_INDEXED, indexed_at=indexed_at, embedding_model=embedding_model
                        )
                        self._publish_document_event(user_id, doc_id, INDEX_STATUS_INDEXED)
                        success_count += 1
                    else:
                        update_document_index_status(doc_id, INDEX_STATUS_FAILED)
                        self._publish_document_event(user_id, doc_id, INDEX_STATUS_FAILED)
                        fail_count += 1
                        self.app.logger.error(f"Reindex failed for doc {doc_id}: {message}")
                except Exception as e:
                    self.app.logger.error(f"Reindex error for doc {doc_id}: {e}")
                    update_document_index_status(doc_id, INDEX_STATUS_FAILED)
                    self._publish_document_event(user_id, doc_id, INDEX_STATUS_FAILED)
                    fail_count += 1

            offset += batch_size

        self.app.logger.info(f"Reindex complete: total={total}, success={success_count}, failed={fail_count}")
        return {"success": True, "total": total, "success_count": success_count, "failed_count": fail_count}

    # Task types that run in the background and are invisible to the user.
    # They should not trigger ⚡ or ⏳ indicators in the UI.
    _BACKGROUND_TASK_TYPES = frozenset(
        {"fact_extraction_task", "fact_merge_task", "memory_extract_task", "session_summary_task", "graph_extract_task"}
    )

    # Types the person did not ask for and must not watch in the queue panel. Separate
    # from `_BACKGROUND_TASK_TYPES` on purpose: that set also skips the counter decrement,
    # and a run is counted on enqueue. Hiding it there would drift every counter upward.
    _HIDDEN_FROM_STATUS_TYPES = _BACKGROUND_TASK_TYPES | {"service_run"}

    # Set by every user-facing request; the memory extraction (and the idle
    # merge queue behind it) waits it out.
    MEMORY_EXTRACT_INTERRUPT_KEY = "memory_extract:interrupt"
    GRAPH_EXTRACT_INTERRUPT_KEY = "graph_extract:interrupt"

    def get_user_requests_status(self, user_id: str, lang: str = "ru") -> dict[str, Any]:
        """Get status of user's requests (processing, queued, completed).

        Collects ALL tasks from both fast and slow processing queues.
        The first one is returned as ``processing`` (⚡), the rest are
        added to ``queued`` (⏳) so no active task is invisible.
        Background tasks (fact extraction, fact merge) are excluded.
        """
        result: dict = {"processing": None, "queued": [], "recent_completed": []}
        processing_session_ids: set[str] = set()

        # Collect ALL processing tasks from both queues
        all_processing: list[dict] = []
        for proc_key in [self.processing_key, self.slow_processing_key, self.crawl_processing_key]:
            processing_tasks = self.redis.hgetall(proc_key)
            for req_id, task_data in processing_tasks.items():
                req_id = req_id.decode() if isinstance(req_id, bytes) else req_id
                task = self._deserialize(task_data)
                if task and task.get("user_id") == user_id:
                    if task.get("type") in self._HIDDEN_FROM_STATUS_TYPES:
                        continue
                    task["status"] = "processing"
                    task["position_info"] = {"position": 1, "estimated_seconds": 0}
                    all_processing.append(task)
                    sid = task.get("session_id")
                    if sid:
                        processing_session_ids.add(sid)

        # First → ⚡, rest → ⏳ (shown as queued but are actually processing)
        if all_processing:
            result["processing"] = self._format_request_info(all_processing[0], lang)
            for task in all_processing[1:]:
                task["status"] = "queued"
                task["position_info"] = {"position": 0, "estimated_seconds": 0}
                result["queued"].append(self._format_request_info(task, lang))

        # Enrich processing entry with current stage from Redis progress hash
        if result["processing"]:
            task_id = result["processing"].get("id")
            if task_id:
                try:
                    stage = self.redis.hget(f"task_progress:{task_id}", "stage")
                    if stage:
                        result["processing"]["stage"] = stage
                except Exception:
                    pass

        # Collect items actually waiting in queues
        position = 1
        for q_key in [self.queue_key, self.slow_queue_key, self.crawl_queue_key]:
            queue_tasks = self._ready_entries(q_key)
            for task_data in queue_tasks:
                task = self._deserialize(task_data)
                if task and task.get("user_id") == user_id:
                    if task.get("type") in self._HIDDEN_FROM_STATUS_TYPES:
                        continue
                    if task.get("session_id") in processing_session_ids:
                        continue
                    task["status"] = "queued"
                    task["position_info"] = {"position": position, "estimated_seconds": max(1, position * 5)}
                    result["queued"].append(self._format_request_info(task, lang))
                    position += 1

        return result

    def _format_request_info(self, task: dict[str, Any], lang: str = "ru") -> dict[str, Any]:
        type_icons = {
            "text": "💬",
            "image": "🎨",
            "camera": "📷",
            "reasoning": "🧠",
            "audio": "🎤",
            "index_document": "📄",
            "transcribe_audio": "🎤",
            "crawl_task": "🌐",
        }
        request_info = {
            "id": task["id"],
            "session_id": task.get("session_id"),
            "session_title": task.get("session_title", self.app.modules["base"]._("Unknown session", lang=lang)),
            "type": task.get("data", {}).get("type", task.get("type", "unknown")),
            "type_icon": type_icons.get(task.get("data", {}).get("type", task.get("type", "unknown")), "📄"),
            "status": task.get("status", "queued"),
            "position_info": task.get("position_info", {"position": 0, "estimated_seconds": 0}),
            "preview": task.get("data", {}).get("preview", ""),
        }
        doc_id = task.get("data", {}).get("doc_id")
        if doc_id:
            request_info["doc_id"] = doc_id
        return request_info

    def check_result(self, request_id: str) -> dict[str, Any] | None:
        """Check if result is available for a request."""
        result_data = self.redis.hget(self.results_key, request_id)
        if result_data:
            return self._deserialize(result_data)
        return None

    def _publish_stream_token(self, task: dict[str, Any], token: str) -> None:
        """Publish a single stream token to the user's SSE event stream."""
        user_id = task.get("user_id")
        if not user_id or not token:
            return
        publisher = get_events_publisher()
        if publisher is None:
            return
        publisher.publish(
            user_id,
            "stream_token",
            {
                "task_id": task.get("id"),
                "session_id": task.get("session_id"),
                "token": token,
            },
        )

    def _publish_context_estimate(
        self, task: dict[str, Any] | None, messages: list[dict[str, Any]], tools: Any, lang: str
    ) -> None:
        """Announce the assembled prompt's size before the model answers.

        The real prompt_tokens arrive only in the final usage chunk of a
        streaming response, so the badge sat on the previous turn's value for
        the whole generation (measured 2026-12-12). The estimate uses the
        calibrated chars-per-token coefficient and is replaced by the real
        count when the answer is saved.
        """
        if not task or not messages:
            return
        parts: list[str] = []
        for message in messages:
            content = message.get("content")
            if isinstance(content, str):
                parts.append(content)
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("text"):
                        parts.append(str(part["text"]))
        if tools:
            parts.append(json.dumps(tools, ensure_ascii=False))
        text = "\n".join(parts)
        if not text:
            return
        tokens = estimate_tokens(text, "multimodal", lang)
        if tokens > 0:
            self._publish_stream_event(task, "context_usage", {"tokens": tokens})

    def _save_progress(self, task_id: str, progress_type: str, data: dict[str, Any]) -> None:
        """Persist latest progress state in Redis for restore after reconnect/page reload."""
        key = f"task_progress:{task_id}"
        mapping = {"type": progress_type, "timestamp": str(time.time())}
        if progress_type == "task_progress":
            mapping["stage"] = data.get("stage", "")
            # Generic counter (step/chunks/results) so the restored label can
            # fill the "%s" placeholder instead of showing it unsubstituted.
            count = data.get("step", data.get("chunks", data.get("results")))
            if count is not None:
                mapping["count"] = str(count)
        elif progress_type in ("video_step", "image_step"):
            mapping["step"] = str(data.get("step", 0))
            mapping["total"] = str(data.get("total", 0))
            mapping["percent"] = str(data.get("percent", 0))
        try:
            pipe = self.redis.pipeline()
            pipe.hset(key, mapping=mapping)  # type: ignore[arg-type]
            pipe.expire(key, 1800)
            pipe.execute()
        except Exception:
            pass  # non-critical

    def _cleanup_progress(self, task_id: str) -> None:
        """Remove progress hash when task completes."""
        with contextlib.suppress(Exception):
            self.redis.delete(f"task_progress:{task_id}")

    def _publish_stream_event(self, task: dict[str, Any] | None, event_type: str, extra: dict | None = None) -> None:
        """Publish a streaming lifecycle event (e.g. stream_cancelled)."""
        if task is None:
            raise AttributeError(f"{type(task).__name__!r} object has no attribute 'get'")
        if event_type == "task_progress" and extra and extra.get("stage"):
            metrics_store.stage_transition(str(task.get("id") or ""), str(extra.get("stage")))
        user_id = task.get("user_id")
        if not user_id:
            return
        publisher = get_events_publisher()
        if publisher is None:
            return
        payload = {
            "task_id": task.get("id"),
            "session_id": task.get("session_id"),
        }
        if extra:
            payload.update(extra)
        publisher.publish(user_id, event_type, payload)
        if event_type == "task_progress" and extra:
            self._save_progress(task.get("id", ""), "task_progress", extra)

    def _is_background_task(self, task: dict[str, Any]) -> bool:
        data = task.get("data") or {}
        return (
            str(task.get("type") or "") in self._BACKGROUND_TASK_TYPES
            or str(data.get("type") or "") in self._BACKGROUND_TASK_TYPES
        )

    def _publish_result_event(self, task: dict[str, Any], status: str, result_data: dict[str, Any]) -> None:
        """Publish task result to the user's SSE event stream."""
        if self._is_background_task(task):
            return
        if task.get("type") == "service_run" or task.get("data", {}).get("type") == "service_run":
            # A run's answer is delivered by the scheduler tick as a message. The
            # client's result handler also hides the chat stop button, which would
            # cancel the appearance of the person's own generation.
            return
        user_id = task.get("user_id")
        if not user_id:
            return
        publisher = get_events_publisher()
        if publisher is None:
            return
        publisher.publish(
            user_id,
            "result_completed",
            {
                "task_id": task.get("id"),
                "session_id": task.get("session_id"),
                "status": status,
                "result": result_data,
            },
        )
        self._cleanup_progress(task.get("id", ""))

    def cancel_task(self, task_id: str) -> bool:
        """Mark a task as cancelled in Redis. Returns True if the task exists."""
        exists = self.redis.hexists(self.processing_key, task_id)
        if not exists:
            exists = self.redis.hexists(self.slow_processing_key, task_id)
        if not exists:
            exists = self.redis.hexists(self.background_processing_key, task_id)
        if not exists:
            exists = self.redis.hexists(self.crawl_processing_key, task_id)
        if not exists:
            exists = self.redis.hexists(self.results_key, task_id)
        if not exists:
            exists = self._find_in_queue_lists(task_id)
        if not exists:
            return False
        ttl = self.app.config.get("QUEUE_MAX_WAIT_TIME", 300) + 120
        self.redis.setex(f"task:cancel:{task_id}", ttl, "1")
        self.app.logger.info(f"Task {task_id} marked as cancelled")
        return True

    def _find_in_queue_lists(self, task_id: str) -> bool:
        """True when the request is still waiting in one of the queue lists.

        The lookup used to scan only the processing hashes, so the ■ button
        answered «Task not found» for a request that had not been dequeued yet;
        the client swallows that error and the stop silently did nothing.
        """
        target = str(task_id)
        for key in (self.queue_key, self.slow_queue_key, self.background_queue_key, self.crawl_queue_key):
            try:
                for raw in self._ready_entries(key):
                    task = self._deserialize(raw if isinstance(raw, str) else raw.decode("utf-8", "ignore"))
                    if task and str(task.get("id")) == target:
                        return True
            except Exception as e:  # noqa: BLE001 — a broken list must not break the cancel
                self.app.logger.warning(f"queue list scan failed ({key}): {e}")
        return False

    def _iter_queue_tasks(self):
        """Yield every request payload the queue machinery currently knows.

        Sources: the four waiting lists and the four processing hashes. Used to
        find the requests of one chat session, so an undecodable entry is skipped
        rather than raising.
        """
        list_keys = (self.queue_key, self.slow_queue_key, self.background_queue_key, self.crawl_queue_key)
        hash_keys = (
            self.processing_key,
            self.slow_processing_key,
            self.background_processing_key,
            self.crawl_processing_key,
        )
        for key in (*list_keys, *hash_keys):
            try:
                raw_values = self._ready_entries(key) if key in list_keys else self.redis.hvals(key)
                for raw in raw_values or []:
                    task = self._deserialize(raw if isinstance(raw, str) else raw.decode("utf-8", "ignore"))
                    if task:
                        yield task
            except Exception as e:  # noqa: BLE001 — one broken source must not hide the rest
                self.app.logger.warning(f"queue scan failed ({key}): {e}")

    def _tasks_of_session(self, session_id: str) -> list[dict[str, Any]]:
        """Every queued/in-flight request belonging to one chat session."""
        target = str(session_id)
        return [task for task in self._iter_queue_tasks() if str(task.get("session_id") or "") == target]

    def cancel_session_tasks(self, session_id: str) -> int:
        """Cancel every queued/in-flight request of one chat session.

        Deleting a chat used to cancel nothing at all: an ``rlm_analysis``
        already running held the GPU and ``_gpu_lock`` for another 85 s, the
        task created right after could not start (its gate requires a free GPU),
        and the answer was written into the deleted session as an orphan
        ``messages`` row. Returns the number of requests flagged (best effort).
        """
        if not session_id:
            return 0
        ttl = self.app.config.get("QUEUE_MAX_WAIT_TIME", 300) + 120
        flagged = 0
        try:
            # A requeue child of this chat is enqueued AFTER the delete and has no
            # per-id flag yet — the session flag catches it at dequeue time.
            self.redis.setex(f"{self.SESSION_CANCEL_KEY_PREFIX}{session_id}", ttl, "1")
            for task in self._tasks_of_session(session_id):
                task_id = str(task.get("id") or "")
                if task_id:
                    self.redis.setex(f"task:cancel:{task_id}", ttl, "1")
                    flagged += 1
        except Exception as e:  # noqa: BLE001 — the delete itself must go on
            self.app.logger.warning(f"session cancel failed ({session_id}): {e}")
        if flagged:
            self.app.logger.info(f"Session {session_id} cancelled: {flagged} request(s) flagged")
        return flagged

    def _is_session_cancelled(self, session_id: str) -> bool:
        """Has the chat session been deleted? Its requests must not run."""
        if not session_id:
            return False
        try:
            return bool(self.redis.exists(f"{self.SESSION_CANCEL_KEY_PREFIX}{session_id}"))
        except Exception as e:  # noqa: BLE001 — a Redis hiccup must not block work
            self.app.logger.warning(f"session cancel check failed ({session_id}): {e}")
            return False

    def _drop_cancelled_task(self, task: dict[str, Any]) -> bool:
        """Drop a request cancelled before it started; store a terminal result.

        A request cancelled while still waiting (■ in the UI, a deleted chat)
        used to run to completion: it held the GPU and the queue slot, and its
        answer was written into a chat that may no longer exist. The client's
        poll still terminates because a cancellation envelope is stored under the
        queue id.
        """
        task_id = str(task.get("id") or "")
        if not task_id:
            return False
        session_id = str(task.get("session_id") or "")
        if not self._is_task_cancelled(task_id) and not self._is_session_cancelled(session_id):
            return False
        with self.app.app_context():
            error_text = self.app.modules["base"]._("Task cancelled", lang=task.get("lang", "ru"))
        try:
            self.redis.hset(
                self.results_key,
                task_id,
                self._serialize(
                    {
                        "status": "error",
                        "error": error_text,
                        "result": {"session_id": session_id, "cancelled": True},
                        "timestamp": time.time(),
                    }
                ),
            )
            self.redis.expire(self.results_key, self.app.config.get("REDIS_RESULT_TTL", 3600))
        except Exception as e:  # noqa: BLE001 — the drop itself must not fail on Redis
            self.app.logger.warning(f"cancellation result write failed ({task_id}): {e}")
        self.app.logger.info(f"Task {task_id} dropped before processing (cancelled)")
        self._finalize_dropped_service_run(task, "cancelled")
        user_id = task.get("user_id")
        if user_id and not self._is_background_task(task):
            try:
                pipe = self.redis.pipeline()
                pipe.srem(f"{self.user_requests_key}:{user_id}", task_id)
                pipe.hincrby(f"{self.queue_key}:user_counts", user_id, -1)
                pipe.hincrby(f"{self.queue_key}:user_counts", "__total__", -1)
                pipe.execute()
            except Exception as e:  # noqa: BLE001 — counters are best effort
                self.app.logger.warning(f"cancelled task counter cleanup failed ({task_id}): {e}")
        if not self._is_background_task(task) and task.get("data", {}).get("type") not in (
            "api_embedding",
            "api_transcribe",
        ):
            self._publish_result_event(task, "error", {"error": error_text, "session_id": session_id})
        return True

    @staticmethod
    def _try_parse_text_tool_call(text: str) -> dict[str, Any] | None:
        """Try to parse a raw JSON tool call from model text output.

        Small models sometimes output tool calls as JSON text instead of
        using the structured tool_calls API. Detect and parse these.
        Supports:
        1. JSON with "name"/"arguments" keys (standard format)
        2. "tool_name {args_json}" — tool name as prefix, JSON is arguments
        3. ```json blocks and <tool_call> tags
        """
        known_tool_names = {
            "get_current_time",
            "calculator",
            "web_search",
            "rag_search",
            "camera_snapshot",
            "time_calc",
        }
        text = text.strip()

        # Try <tool_call>...</tool_call> format
        tc_match = re.search(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", text, re.DOTALL)
        if tc_match:
            text = tc_match.group(1).strip()

        # Try ```json...``` code block
        if "```" in text:
            code_match = re.search(r"```(?:json)?\s*\n?\s*(\{.*?\})\s*\n?\s*```", text, re.DOTALL)
            if code_match:
                text = code_match.group(1).strip()

        # Find JSON object { ... }
        idx = text.find("{")
        if idx < 0:
            return None

        json_text = text[idx:]

        # Find balanced closing brace
        depth = 0
        end = -1
        for i, ch in enumerate(json_text):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        if end < 0:
            return None
        json_text = json_text[: end + 1]

        try:
            data = json.loads(json_text)
        except json.JSONDecodeError:
            try:
                data = ast.literal_eval(json_text)
            except (ValueError, SyntaxError):
                return None

        # Format 1: JSON has "name" and "arguments" keys
        if "name" in data and "arguments" in data:
            name = data["name"]
            args = data["arguments"]
            if not isinstance(args, dict):
                return None
            return {
                "id": f"text_{name}",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(args, ensure_ascii=False),
                },
            }

        # Format 2: text before { contains a known tool name, JSON is args
        # e.g. 'time_calc {"operation": "days_until_end_of", "period": "month"}'
        prefix = text[:idx].strip().split()[-1] if text[:idx].strip() else ""
        if prefix in known_tool_names and isinstance(data, dict):
            return {
                "id": f"text_{prefix}",
                "type": "function",
                "function": {
                    "name": prefix,
                    "arguments": json.dumps(data, ensure_ascii=False),
                },
            }

        return None

    def _is_task_cancelled(self, task_id: str) -> bool:
        """Check if a task has been cancelled (polled by the streaming worker)."""
        return bool(self.redis.exists(f"task:cancel:{task_id}"))

    def _start_cancel_checker(self, task_id: str, interval: float = 2.0) -> "threading.Event":
        """Start a background thread that polls _is_task_cancelled and restarts
        the LTX-Video container when cancellation is detected.

        Returns a threading.Event that can be set() to stop the checker.
        """
        stop_event = threading.Event()

        def _checker():
            while not stop_event.is_set():
                stop_event.wait(interval)
                if stop_event.is_set():
                    break
                if self._is_task_cancelled(task_id):
                    self.logger.info(f"Cancelling task {task_id} — restarting LTX-Video container")
                    try:
                        from app.resource_manager import get_resource_manager

                        get_resource_manager()._force_restart_ltx_video()
                    except Exception as e:
                        self.logger.debug(f"Container restart during cancel: {e}")
                    return

        t = threading.Thread(target=_checker, daemon=True)
        t.start()
        return stop_event
