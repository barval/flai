# app/tools.py
"""Tool Calling registry and executors for FLAI.

Provides OpenAI-compatible tool definitions for llama.cpp and safe executors.
Tools are available to the chat model for direct responses.
"""

from __future__ import annotations

import ast
import base64
import json
import logging
import math
import operator
import re
import time
from pathlib import Path
from typing import Any

import pendulum
from flask_babel import force_locale
from flask_babel import gettext as _

from app.app_types import current_flai_app
from app.config import setting
from app.mcp_client import NAMESPACE_PREFIX

logger = logging.getLogger(__name__)

MAX_TOOL_ITERATIONS = 8

# One tool result larger than the window destroys an 8k conversation. The bound
# is character-based, not line-based, because a minified page is a single line.
TOOL_OUTPUT_MAX_CHARS = 4000
TOOL_OUTPUT_HEAD_SHARE = 0.6
# Room for the truncation marker, whose only variable part is the digit count.
TOOL_OUTPUT_MARKER_RESERVE = 50
MAX_EXPRESSION_LENGTH = 200

# ── Safe eval for calculator ─────────────────────────────────────────

_SAFE_BINOPS: dict[type, Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Pow: operator.pow,
    ast.Mod: operator.mod,
}

_SAFE_UNARYOPS: dict[type, Any] = {
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}

_SAFE_CONSTANTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
    "tau": math.tau,
    "inf": math.inf,
    "nan": math.nan,
}

_SAFE_FUNCTIONS: dict[str, Any] = {
    "sqrt": math.sqrt,
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "log": math.log,
    "log2": math.log2,
    "log10": math.log10,
    "exp": math.exp,
    "ceil": math.ceil,
    "floor": math.floor,
    "pow": pow,
}


def _eval_node(node: ast.AST) -> Any:
    """Recursively evaluate an AST node using only safe operations."""
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float, complex)):
            return node.value
        raise ValueError(f"Unsupported constant type: {type(node.value).__name__}")
    if isinstance(node, ast.BinOp):
        op_type = type(node.op)
        if op_type not in _SAFE_BINOPS:
            raise ValueError(f"Unsupported operator: {op_type.__name__}")
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        return _SAFE_BINOPS[op_type](left, right)
    if isinstance(node, ast.UnaryOp):
        unary_op_type = type(node.op)
        if unary_op_type not in _SAFE_UNARYOPS:
            raise ValueError(f"Unsupported unary operator: {unary_op_type.__name__}")
        operand = _eval_node(node.operand)
        return _SAFE_UNARYOPS[unary_op_type](operand)
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ValueError("Only direct function calls are allowed")
        func_name = node.func.id
        if func_name not in _SAFE_FUNCTIONS:
            raise ValueError(f"Unknown function: {func_name}")
        args = [_eval_node(arg) for arg in node.args]
        kwargs = {str(kw.arg): _eval_node(kw.value) for kw in node.keywords}
        return _SAFE_FUNCTIONS[func_name](*args, **kwargs)
    if isinstance(node, ast.Name):
        if node.id in _SAFE_CONSTANTS:
            return _SAFE_CONSTANTS[node.id]
        raise ValueError(f"Unknown variable: {node.id}")
    if isinstance(node, ast.Tuple):
        return tuple(_eval_node(elt) for elt in node.elts)
    if isinstance(node, ast.List):
        return [_eval_node(elt) for elt in node.elts]
    raise ValueError(f"Unsupported expression: {type(node).__name__}")


def safe_eval(expression: str) -> float | int | tuple | list:
    """Evaluate a math expression safely using AST parsing.

    Only arithmetic operations, math functions, and constants are allowed.
    No imports, no assignments, no side effects.
    """
    if len(expression) > MAX_EXPRESSION_LENGTH:
        raise ValueError(f"Expression too long (max {MAX_EXPRESSION_LENGTH} characters)")
    expression = expression.strip()
    if not expression:
        raise ValueError("Empty expression")
    tree = ast.parse(expression, mode="eval")
    result = _eval_node(tree.body)
    return result  # type: ignore[no-any-return]


# ── Tool definitions (OpenAI format for llama.cpp) ───────────────────

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_current_time",
            "description": "Get the current date and time. Use this when the user asks about the current time, date, day of the week, or any temporal information.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculator",
            "description": "Perform a precise mathematical calculation. Use this for any arithmetic, math operations, or when the user asks to calculate something. Supports: +, -, *, /, **, %, sqrt, sin, cos, tan, log, abs, round, min, max, pi, e.",
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "Mathematical expression to evaluate, e.g. '2 + 2', 'sqrt(144)', '15 * 37 + 128'",
                    },
                },
                "required": ["expression"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "isolate_voice",
            "description": (
                "Clean a voice recording: remove music, traffic, room noise and other "
                "voices while keeping the speaker's timbre, breaths and laughter. Use when "
                "the person asks to isolate the voice, remove the noise or the music from an "
                "attached recording, or to clean up audio. The audio must already be attached "
                "to the message."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_music",
            "description": (
                "Create a song, or instrumental music when no lyrics are given. Use when the "
                "person asks for a song, a track, background music or to sing given words. "
                "The lyrics are the words to sing; add structure tags [verse]/[chorus] when you "
                "write them. Leave lyrics empty when the person asks for music, a melody, a track or background "
                "and did not give words — do not invent them. Duration fits the lyric length: "
                "about 6 seconds per line, 30 s when there is no lyric."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "Style and arrangement, e.g. 'russian pop ballad, warm female vocal, acoustic guitar'",
                    },
                    "lyrics": {
                        "type": "string",
                        "description": "The words to sing, with [verse]/[chorus] structure tags",
                    },
                    "duration_s": {
                        "type": "integer",
                        "description": "Song length in seconds, 10-600. Match it to the lyrics: about 6 s per line.",
                    },
                    "seed": {
                        "type": "integer",
                        "description": "Reproduce a previous take: pass the seed number from its answer. Omit for a new random take.",
                    },
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the internet for up-to-date information: news, weather, exchange rates, prices, latest events, releases, statistics. Use when the user needs fresh information that is not in their documents.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query",
                    },
                    "lang": {
                        "type": "string",
                        "description": "Language for search results (ru/en)",
                        "default": "ru",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_page",
            "description": "Open and read a specific web page (URL) with a real browser and return its text content. Use when the user gives a link and asks what is on it or to analyze it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Full page URL, starting with http(s)://"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rag_search",
            "description": "Search for information in the user's uploaded documents. Use when the user asks about their files, documents, people, biography, addresses, dates, or facts that might be stored in their documents.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query within documents",
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "Number of results to return (default 5)",
                        "default": 5,
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "history_search",
            "description": "Search the user's past conversation history. Use when the user asks about things said, discussed, decided, or mentioned in earlier chats ('when did we talk about...', 'what did I say about...', 'find in our chats...').",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query: the words that must appear in past messages",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Number of fragments to return (default 5)",
                        "default": 5,
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "camera_snapshot",
            "description": (
                "Take a fresh snapshot of ONE room and return a DESCRIPTION of what is visible in it "
                "(people, animals, objects, activity). Use it to answer a question about a room's current "
                "state; call it once per room when the question needs several rooms compared."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "room": {
                        "type": "string",
                        "description": "Room code or name (e.g. 'gos', 'kab', 'living room')",
                    },
                },
                "required": ["room"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_rooms",
            "description": (
                "List the camera rooms this user may look at, with their codes and names. "
                "Call it before checking several rooms so every camera_snapshot call names a real room."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "time_calc",
            "description": (
                "Date and time calculations; use it for ANY question about dates, weekdays or periods.\n"
                "days_until_weekday(weekday) — days to the next such weekday: 'сколько дней до понедельника'\n"
                "days_until_date(date) — days until a date: 'сколько дней до 30 июня' → date='2026-06-30'\n"
                "days_until_end_of(period) — days until a period ends: 'до конца года', 'до конца лета'\n"
                "days_since_end_of(period) — days since it ended: 'сколько дней назад закончилась весна'\n"
                "find_next_weekday_on_day(weekday, day) — 'ближайший четверг на 30 число'\n"
                "day_of_week(date) — 'какой день недели 12 июня'\n"
                "days_between(from_date, to_date) — 'сколько дней между 11 и 15 июня'\n"
                "add_days(date, days) — 'какая дата через 5 дней'\n"
                "format_date(date) — 'какое сегодня число'"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "description": "Operation to perform",
                        "enum": [
                            "days_until_weekday",
                            "days_until_date",
                            "days_until_end_of",
                            "days_since_end_of",
                            "find_next_weekday_on_day",
                            "day_of_week",
                            "days_between",
                            "add_days",
                            "format_date",
                        ],
                    },
                    "weekday": {
                        "type": "string",
                        "description": "Day name in Russian or English: 'понедельник'/'monday', 'вторник'/'tuesday', 'среда'/'wednesday', 'четверг'/'thursday', 'пятница'/'friday', 'суббота'/'saturday', 'воскресенье'/'sunday'",
                    },
                    "date": {
                        "type": "string",
                        "description": "Date in YYYY-MM-DD format, or 'today'",
                    },
                    "from_date": {
                        "type": "string",
                        "description": "Start date in YYYY-MM-DD format, or 'today'",
                    },
                    "to_date": {
                        "type": "string",
                        "description": "End date in YYYY-MM-DD format, or 'today'",
                    },
                    "days": {
                        "type": "integer",
                        "description": "Number of days to add",
                    },
                    "day": {
                        "type": "integer",
                        "description": "Day of month (1-31) for find_next_weekday_on_day",
                    },
                    "period": {
                        "type": "string",
                        "description": (
                            "year/год, half/полугодие, quarter/квартал, month/месяц, "
                            "spring/весна, summer/лето, autumn/осень, winter/зима, "
                            "Q1-Q4, H1/H2, W1-W52 (week of year). Seasons are meteorological."
                        ),
                    },
                    "format": {
                        "type": "string",
                        "description": "Output format: 'long' (11 июня 2026, четверг), 'short' (11.06.2026), 'iso' (2026-06-11)",
                        "enum": ["long", "short", "iso"],
                        "default": "long",
                    },
                },
                "required": ["operation"],
            },
        },
    },
]



SCHEDULER_TOOLS = ("schedule_reminder", "schedule_action")

_WHEN_SCHEMA = {
    "type": "string",
    "description": (
        "The moment as the user's local wall clock: 'YYYY-MM-DD HH:MM' when a date was named, "
        "just 'HH:MM' when only a time was — the server fills the date. Never invent a date: a "
        "guessed one lands in the past or the wrong month."
    ),
}

_IN_MINUTES_SCHEMA = {
    "type": "integer",
    "description": (
        "For a relative request ('in two minutes'): minutes from now. Use it instead of `when` — "
        "a date you compute yourself is the mistake this field prevents."
    ),
}

_REPEAT_SCHEMA = {
    "type": "string",
    "enum": ["once", "minutes", "daily", "weekly", "monthly"],
    "description": (
        "Once by default. daily/weekly/monthly repeat at the same local time; weekly repeats on "
        "`weekdays`, or on the day of `when` when none are given."
    ),
}

_WEEKDAYS_SCHEMA = {
    "type": "array",
    "items": {"type": "integer", "minimum": 1, "maximum": 7},
    "description": (
        "For repeat=weekly with several days: ISO numbers, 1 = Monday … 7 = Sunday. One item "
        "covers the set — 'every Tuesday and Thursday at 19:45' is [2, 4], not two reminders. "
        "Omit it for a single day: the day of `when` is used."
    ),
}

_SCHEDULER_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "schedule_reminder",
            "description": (
                "Schedule a reminder: a sentence sent at that moment, without thinking. Use it "
                "when the user asks to be reminded of something. The text is written now and may "
                "contain {when} for the time it fires."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "when": _WHEN_SCHEMA,
                    "in_minutes": _IN_MINUTES_SCHEMA,
                    "text": {"type": "string", "description": "What to send at that moment"},
                    "title": {"type": "string", "description": "Short label for the list"},
                    "repeat": _REPEAT_SCHEMA,
                    "weekdays": _WEEKDAYS_SCHEMA,
                    "every_minutes": {
                        "type": "integer",
                        "description": "For repeat=minutes: the interval, at least 15",
                    },
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "schedule_action",
            "description": (
                "Schedule real work at a moment: it plans and runs by itself, with the user's "
                "tools and skills, and its result arrives in the actions chat. Use it when "
                "something must be DONE later ('every morning at eight send me the news'), not "
                "just remembered. The goal is the user's request and nothing else — no steps "
                "they did not ask for."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "when": _WHEN_SCHEMA,
                    "in_minutes": _IN_MINUTES_SCHEMA,
                    "goal": {"type": "string", "description": "What has to be done, in full"},
                    "title": {"type": "string", "description": "Short label for the list"},
                    "repeat": _REPEAT_SCHEMA,
                    "weekdays": _WEEKDAYS_SCHEMA,
                    "every_minutes": {
                        "type": "integer",
                        "description": "For repeat=minutes: the interval, at least 15",
                    },
                },
                "required": ["goal"],
            },
        },
    },
]


START_TASK_TOOL = "start_task"

_START_TASK_DEFINITION: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": START_TASK_TOOL,
        "description": (
            "Start a real background task for work that needs planning: several steps, several "
            "sources, files to write. Use it when the goal says to start or launch a task. The "
            "task appears in the user's own task list and its result stays there; this run only "
            "reports that it started, in one sentence."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "The work, in full, as the user asked it"},
                "title": {"type": "string", "description": "A short name for the task list"},
            },
            "required": ["goal", "title"],
        },
    },
}

def scheduler_run_tool_definitions(lang: str = "ru") -> list[dict[str, Any]]:
    """The tools one scheduler run may use."""
    definitions = [
        item for item in get_tool_definitions(lang)
        if item.get("function", {}).get("name") not in SCHEDULER_RUN_EXCLUDED_TOOLS
    ]
    return definitions + [dict(_START_TASK_DEFINITION)]


SEPARATE_STEMS_TOOL = "separate_stems"

IMAGE_TO_SVG_TOOL = "image_to_svg"
VIEW_IMAGE_TOOL = "view_image"
CODE_INTERPRETER_TOOL = "run_python"

_RUN_PYTHON_DEFINITION: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": CODE_INTERPRETER_TOOL,
        "description": (
            "Run Python code in a separate CPU sandbox with pandas, matplotlib and "
            "openpyxl. Use it for data analysis, calculations over tables, building "
            "charts, transforming files or checking a generated script. The first row "
            "of a CSV/XLSX is the header; save output files (chart.png, result.xlsx, "
            "table.csv, report.md) in the current directory and they are returned as "
            "documents of the user. Pass documents (exact display names from "
            "list_documents) to copy files from the library into the working directory. "
            "The tool result is capped at about 4000 characters, so print compact "
            "summaries (shape, columns, head, groupby aggregates) instead of a whole "
            "sheet; inspect briefly, then compute and save the requested files in one "
            "script. Do not use it to write HTML pages, images other than charts, or "
            "to touch the network or the machine's files: it has none."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "Python source code to execute, using the working directory for input and output files",
                },
                "documents": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional document display names or ids to copy into the working directory",
                },
            },
            "required": ["code"],
        },
    },
}

_VIEW_IMAGE_DEFINITION: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": VIEW_IMAGE_TOOL,
        "description": (
            "Look at an image already present in this conversation and answer a question about "
            "it: an image the user sent earlier, a camera snapshot or an image the assistant "
            "generated. Use it when the person asks a follow-up about an earlier image without "
            "attaching it again. Image ids and file names are listed in the conversation context; "
            "pass the image id or file name, or omit it for the most recent image."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "image": {
                    "type": "string",
                    "description": (
                        "Image id from the conversation image list (for example '42:0'), its file "
                        "name, or a task image name; omit to use the most recent image"
                    ),
                },
                "question": {
                    "type": "string",
                    "description": "What to find out from the image, in the user's language",
                },
            },
            "required": ["question"],
        },
    },
}

_IMAGE_TO_SVG_DEFINITION: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": IMAGE_TO_SVG_TOOL,
        "description": (
            "Redraw the image attached to this message as an editable SVG document. Use it when "
            "the person asks to trace, vectorise or convert a picture, diagram, chart or "
            "screenshot into SVG. The result is a new SVG document in the library; it is never "
            "a generated photo and never an HTML page."
        ),
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
}

_SEPARATE_STEMS_DEFINITION: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": SEPARATE_STEMS_TOOL,
        "description": (
            "Split an attached recording into the voice and everything else: two files, vocals "
            "and accompaniment, delivered as one zip. Use it when the person asks to separate "
            "the vocals from the music, to remove the voice for karaoke, or to get the "
            "instrumental. This is not cleaning: for noise, traffic or other voices around a "
            "speaker, use isolate_voice instead."
        ),
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
}

FLAI_CHECK_TOOL = "flai_check"
FLAI_CHECK_RATE_PER_MINUTE = 10
FLAI_CHECK_RATE_PER_HOUR = 60

_FLAI_CHECK_DEFINITION: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": FLAI_CHECK_TOOL,
        "description": (
            "Read-only guide and live check for FLAI itself. Call it for any question "
            "about how to use, set up or troubleshoot a feature of this installation, "
            "and for a self-diagnosis request. Pass the exact topic id from the topic "
            "list (e.g. 'net_tools' for network permissions, 'camera' for room access, "
            "'web_search' or 'video') for its current state and steps; omit topic to "
            "list the available topics; pass topic=\"all\" for a full self-check. "
            "A help turn only explains: do not call action tools such as net_ping, "
            "camera_snapshot or web_search to answer a how-to question."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "topic": {
                    "type": "string",
                    "description": (
                        "Help topic id, e.g. 'web_search' or 'video'; empty to list "
                        "the topics; 'all' for a full self-diagnostic."
                    ),
                },
            },
            "required": [],
        },
    },
}

WRITE_DOCUMENT_TOOL = "write_document"

# A page is a chat answer unless the person asked to keep it. The rule is in the
# prompt and the documents skill, but a 3-bit model still invented "rubik.html"
# for a request to create one HTML file (measured 2026-12-12), so the tool boundary
# enforces it: a dot-name or an explicit save/keep verb, nothing else.
_HTML_FILE_NAME_RE = re.compile(r"[A-Za-z\u0400-\u04ff0-9_.-]+\.html?\b", re.IGNORECASE)
_HTML_SAVE_MARKERS = ("сохран", "остав", "запиш", "save", "keep", "в файл")


def _html_save_requested(text: str) -> bool:
    if _HTML_FILE_NAME_RE.search(text or ""):
        return True
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _HTML_SAVE_MARKERS)

_WRITE_DOCUMENT_DEFINITION: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": WRITE_DOCUMENT_TOOL,
        "description": (
            "Save a document the user keeps: a report, summary, letter or table. It joins the "
            "library and is searchable only after its index switch is ticked. Use it whenever the "
            "answer is a file. Name is a display name, no path; format sets the extension.\n"
            "csv/xlsx take rows (a list of lists of cells), never a hand-built string; a sheet "
            "needs at least one row. '# ' headings, '- ' bullets and **bold**/*italic* are kept. "
            "A '.doc' request is saved as .docx. svg is a diagram, chart or icon: all markup in "
            "content, one string, not title/desc/defs fields. A drawing to view is a ```svg block, not a document. "
            "An HTML page is answered as a ```html block, or saved with "
            "format html when the person names the file or asks to keep it; an invented name is "
            "no save request. 'допиши/append to X' means append=true with the new line only; the "
            "same name otherwise makes a second file. One call holds 256 KB of text (5 MB for "
            "containers)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Display name, e.g. 'October report'"},
                "content": {"type": "string", "description": "The whole text of the document"},
                "format": {
                    "type": "string",
                    "enum": ["md", "csv", "json", "txt", "svg", "html", "docx", "xlsx", "pdf"],
                    "description": (
                        "md prose, csv with rows, json (must parse), txt plain, svg vector "
                        "graphics, docx Word (headings and bullets), xlsx spreadsheet (rows or "
                        "sheets), pdf fixed layout, html a page the person asked to keep"
                    ),
                },
                "rows": {
                    "type": "array",
                    "description": "For csv or xlsx: the rows, each a list of cell values",
                    "items": {"type": "array", "items": {"type": "string"}},
                },
                "sheets": {
                    "type": "array",
                    "description": (
                        "For xlsx: several sheets, each {name, rows}; otherwise use rows."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Sheet name, up to 31 characters"},
                            "rows": {
                                "type": "array",
                                "items": {"type": "array", "items": {"type": "string"}},
                            },
                        },
                        "required": ["name", "rows"],
                    },
                },
                "append": {
                    "type": "boolean",
                    "description": (
                        "Add to a document this assistant wrote instead of a new one; for a "
                        "growing log."
                    ),
                },
            },
            "required": ["name"],
        },
    },
}

LIST_DOCUMENTS_TOOL = "list_documents"

_LIST_DOCUMENTS_DEFINITION: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": LIST_DOCUMENTS_TOOL,
        "description": (
            "List the documents in the user's library, newest first. Call it when the request "
            "refers to a document by a short name (\"the report\", \"the journal\"), asks what "
            "files exist, or when a name is needed for edit_document, restore_document_version "
            "or write_document with append. It returns the exact display names. When several "
            "names match what the user said, ask which one they mean."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Return only names containing this text (case-insensitive); omit for the newest documents",
                },
                "limit": {"type": "integer", "description": "How many names to return (default 20, max 50)"},
            },
            "required": [],
        },
    },
}

READ_DOCUMENT_TOOL = "read_document"

_READ_DOCUMENT_DEFINITION: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": READ_DOCUMENT_TOOL,
        "description": (
            "Read the text of a document from the library — a file this assistant wrote or a "
            "file the user uploaded. A generated document is read from its newest version; an "
            "upload is read from its indexed text or extracted on demand, and is never edited. "
            "Call it before edit_document, which replaces the whole body: without the current "
            "text the edit cannot preserve the parts the user did not ask to change. "
            "Call list_documents first when the name is short or not exact. A request to create or save a file is write_document, not this tool: never read a file only because its name appears in the request."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "document": {
                    "type": "string",
                    "description": "The document's display name, e.g. 'October report.md'",
                },
                "limit": {
                    "type": "integer",
                    "description": "How many characters to return (default 20000, max 50000)",
                },
            },
            "required": ["document"],
        },
    },
}

EDIT_DOCUMENT_TOOL = "edit_document"
RESTORE_DOCUMENT_VERSION_TOOL = "restore_document_version"

_EDIT_DOCUMENT_DEFINITION: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": EDIT_DOCUMENT_TOOL,
        "description": (
            "Change a document this assistant wrote. Call it whenever the user names a document "
            "and asks to change it — the document lives in the library, not at a URL, so never "
            "try to open it with read_page. Only a generated document can be changed: an uploaded "
            "file is never modified in place, because its bytes may be shared — write a NEW "
            "document from it with write_document instead — and say so at once, without asking "
            "what to change. Prefer targeted `edits` with a locator (replace one exact snippet, "
            "rewrite a markdown heading section, or update one table row/cell) so the rest of "
            "the body is preserved; the whole body may still be passed with `content`/`rows`/"
            "`sheets`, never both modes at once. The format stays what it was, and the previous "
            "state is kept as a version so the change can be undone."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "document": {
                    "type": "string",
                    "description": "The document's display name as the user sees it, e.g. 'October report.md'",
                },
                "content": {"type": "string", "description": "The whole new text of the document"},
                "rows": {
                    "type": "array",
                    "description": "For a csv or xlsx document: the replacement rows",
                    "items": {"type": "array", "items": {"type": "string"}},
                },
                "sheets": {
                    "type": "array",
                    "description": "For an xlsx document with several sheets: each {name, rows}",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
                        },
                        "required": ["name", "rows"],
                    },
                },
                "edits": {
                    "type": "array",
                    "description": (
                        "Targeted edits applied in order to the current body. Each item has kind: "
                        "'replace' with find+replace (one exact unique text), 'heading' with "
                        "heading+content (markdown section), 'row' with row+values (+ sheet for "
                        "xlsx), or 'cell' with cell+value (+ sheet). Do not combine with content/rows/sheets."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "kind": {"type": "string", "enum": ["replace", "heading", "row", "cell"]},
                            "find": {"type": "string", "description": "Exact text to replace (must occur once)"},
                            "replace": {"type": "string", "description": "Replacement text for kind=replace"},
                            "heading": {"type": "string", "description": "Markdown heading text for kind=heading"},
                            "content": {"type": "string", "description": "New section body for kind=heading"},
                            "row": {"type": "integer", "description": "1-based row number for kind=row"},
                            "values": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "New cell values for kind=row",
                            },
                            "cell": {"type": "string", "description": "A1-style cell address, e.g. B2"},
                            "value": {"type": "string", "description": "New value for kind=cell"},
                            "sheet": {"type": "string", "description": "Sheet name for xlsx (default first)"},
                        },
                        "required": ["kind"],
                    },
                },
            },
            "required": ["document"],
        },
    },
}

_RESTORE_DOCUMENT_VERSION_DEFINITION: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": RESTORE_DOCUMENT_VERSION_TOOL,
        "description": (
            "Bring back an earlier version of a document this assistant wrote. Use it when the "
            "user says the last change was wrong. Omit version to undo the most recent edit; "
            "history is append-only, so a restore is itself a new version."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "document": {"type": "string", "description": "The document's display name"},
                "version": {"type": "integer", "description": "The version to bring back; omit for the previous one"},
            },
            "required": ["document"],
        },
    },
}

# ── Network diagnostics (v13.5) ───────────────────────────────────────────────
# Advertised only when the netdiag sidecar answers, and gated per user at execution
# time: a hidden tool cannot tell the person why it refused.

NET_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "net_dns",
            "description": "Resolve a name through DNS. Use for 'why does this domain not open', mail records, or what a name points to. Copy the name exactly as the user wrote it; the words around it are not part of it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Domain or host name, e.g. 'example.com'"},
                    "type": {"type": "string", "description": "Record type: A, AAAA, MX, TXT, NS, SOA, CNAME, PTR"},
                    "server": {"type": "string", "description": "Resolver to ask, e.g. '8.8.8.8'"},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "net_whois",
            "description": "Look up the registration of a domain or the allocation of an address. Copy the name exactly as the user wrote it; the words around it are not part of it.",
            "parameters": {
                "type": "object",
                "properties": {"target": {"type": "string", "description": "Domain or IP address"}},
                "required": ["target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "net_ping",
            "description": "Check whether a host answers, and how long it takes. One host per call.",
            "parameters": {
                "type": "object",
                "properties": {
                    "host": {"type": "string", "description": "Host name or IP address"},
                    "count": {"type": "integer", "description": "Packets to send, 1-5 (default 3)"},
                },
                "required": ["host"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "net_trace",
            "description": "Trace the route to a host and report latency and loss per hop.",
            "parameters": {
                "type": "object",
                "properties": {
                    "host": {"type": "string", "description": "Host name or IP address"},
                    "hops": {"type": "integer", "description": "Maximum hops, 1-15"},
                },
                "required": ["host"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "net_ports",
            "description": "Scan the 100 most common TCP ports of one host, or discover which addresses answer in a network (at most /24).",
            "parameters": {
                "type": "object",
                "properties": {
                    "host": {"type": "string", "description": "One host, or a network such as '192.168.1.0/24' for a discovery sweep"},
                    "services": {"type": "boolean", "description": "Also identify the service on open ports (slower)"},
                },
                "required": ["host"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "net_http",
            "description": "Fetch the HTTP response headers and the TLS certificate of a URL, to see why a page fails or what a server answers.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "http or https URL"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "net_speed",
            "description": "Measure throughput to a host running an iperf3 server.",
            "parameters": {
                "type": "object",
                "properties": {
                    "host": {"type": "string", "description": "Host name or IP address"},
                    "port": {"type": "integer", "description": "Server port (default 5201)"},
                    "seconds": {"type": "integer", "description": "Test duration, 1-10 seconds"},
                },
                "required": ["host"],
            },
        },
    },
]


def net_tool_definitions(lang: str = "ru") -> list[dict[str, Any]]:
    """The diagnostics tools, offered only while the sidecar answers."""
    from app import netdiag

    if not netdiag.available():
        return []
    return [d for d in NET_TOOL_DEFINITIONS]


def _camera_available() -> bool:
    """Is the camera module registered and reachable? Unknown counts as no."""
    try:
        cam = current_flai_app().modules.get("cam")
    except Exception:  # noqa: BLE001 — no app context means not configured
        return False
    return bool(cam is not None and getattr(cam, "available", False))


def get_tool_definitions(lang: str = "ru") -> list[dict[str, Any]]:
    """Return tool definitions in OpenAI format for llama.cpp.

    ``read_page`` is only offered to the model when the crawler module is
    registered and available; otherwise the returned list excludes it.

    Operator-configured MCP tools are appended. A registry failure contributes
    nothing: losing an external tool must not cost the user their answer.
    """
    if get_crawler_module() is None:
        definitions = [d for d in TOOL_DEFINITIONS if d["function"]["name"] != "read_page"]
    else:
        definitions = list(TOOL_DEFINITIONS)
    if not _camera_available():
        # A tool that can only answer "the service is unavailable" is noise in
        # the catalogue; the camera module is optional.
        definitions = [d for d in definitions if d["function"]["name"] != "list_rooms"]
    from modules import stems as _stems

    extras = [
        _FLAI_CHECK_DEFINITION,
        _WRITE_DOCUMENT_DEFINITION,
        _EDIT_DOCUMENT_DEFINITION,
        _RESTORE_DOCUMENT_VERSION_DEFINITION,
        _LIST_DOCUMENTS_DEFINITION,
        _READ_DOCUMENT_DEFINITION,
        _VIEW_IMAGE_DEFINITION,
    ]
    if _stems.available():
        # Without the sidecar the tool can do nothing but apologise, so it is
        # not offered at all — the same rule the camera follows.
        extras.insert(1, _SEPARATE_STEMS_DEFINITION)
    from modules import svg_trace as _svg_trace

    if _svg_trace.available():
        extras.insert(1, _IMAGE_TO_SVG_DEFINITION)
    from app import code_interpreter as _code_interpreter

    if _code_interpreter.available():
        extras.insert(1, _RUN_PYTHON_DEFINITION)
    return (
        list(definitions)
        + extras
        + _scheduler_definitions()
        + skill_tool_definitions()
        + mcp_tool_definitions()
        + net_tool_definitions()
    )


def _scheduler_definitions() -> list[dict[str, Any]]:
    """The scheduling tools, offered unless the installation switched the scheduler off."""
    try:
        from flask import current_app

        if not current_app.config.get("SCHEDULER_ENABLED", True):
            return []
    except Exception:  # noqa: BLE001 - no app context: offer them, the tool checks again
        pass
    return list(_SCHEDULER_DEFINITIONS)


# A restricted profile's catalogue, named here rather than in the module that
# runs it: "which tools may a research step reach" is a property of the tool
# catalogue, and a tuple living in the runner was the same drift the capability
# manifest put an end to. A role absent from this map is unrestricted (chat).
ROLE_TOOLS: dict[str, frozenset[str]] = {
    "research": frozenset(
        {
            "web_search",
            "read_page",
            "rag_search",
            "history_search",
            "get_current_time",
        }
    ),
}


def definitions_for_role(role: str, lang: str = "ru") -> list[dict[str, Any]]:
    """The catalogue one profile may see.

    Pruning is physical: a tool outside the role's set is absent from the list
    the model is given, so it cannot call what it was never shown. An unknown
    role means the full catalogue — the restricted roles are the exception, and
    a typo in a role name must not silently empty a profile's tool list.
    """
    definitions = get_tool_definitions(lang)
    allowed = ROLE_TOOLS.get(role)
    if allowed is None:
        return definitions
    return [item for item in definitions if item["function"]["name"] in allowed]


def skill_tool_definitions() -> list[dict[str, Any]]:
    """The activation tool, or nothing when no skill is installed."""
    try:
        from app.skills import skill_tool_definition

        definition = skill_tool_definition()
    except Exception:  # noqa: BLE001 - a broken skills folder must not fail the request
        logger.warning("Skill discovery failed; the activation tool is not offered", exc_info=True)
        return []
    return [definition] if definition else []


def mcp_tool_definitions() -> list[dict[str, Any]]:
    """The advertised MCP tools, or nothing when the feature is off or broken."""
    try:
        from flask import current_app

        if not current_app.config.get("MCP_ENABLED", False):
            return []
    except Exception:  # noqa: BLE001 - no app context means not configured
        return []
    try:
        from app.mcp_registry import tool_definitions

        return tool_definitions()
    except Exception:  # noqa: BLE001 - a down registry must not fail the request
        logger.warning("MCP tool enumeration failed; the MCP tools are not offered", exc_info=True)
        return []


# ── Tool executors ───────────────────────────────────────────────────


def get_crawler_module() -> Any:
    """Return the crawler module when it is enabled and reachable, else None."""
    from flask import current_app, has_app_context

    if not has_app_context():
        return None
    app = current_app._get_current_object()  # type: ignore[attr-defined]  # noqa: SLF001 — tools run inside app context
    module = app.modules.get("crawler")  # type: ignore[attr-defined]
    if module and module.available:
        return module
    return None


def _flai_check_rate_allowed(ctx: dict[str, Any]) -> bool:
    """Per-account frequency cap for flai_check (topic=all sweeps up to 6 s).

    Redis counters with minute and hour windows mirror the network-tool budget:
    a refused call is not counted, and a Redis failure fails open so the help
    tool stays available when the counter store is down.
    """
    login = str(ctx.get("user_id") or "")
    app = ctx.get("app")
    if not login or app is None:
        return True
    queue = getattr(app, "request_queue", None)
    redis_client = getattr(queue, "redis", None) if queue is not None else None
    if redis_client is None:
        return True
    now = int(time.time())
    minute_key = f"help_check:rate:{login}:m{now // 60}"
    hour_key = f"help_check:rate:{login}:h{now // 3600}"

    def _used(key: str) -> int:
        value = redis_client.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float, str, bytes)):
            return 0
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    try:
        used_minute = _used(minute_key)
        used_hour = _used(hour_key)
        if used_minute >= FLAI_CHECK_RATE_PER_MINUTE or used_hour >= FLAI_CHECK_RATE_PER_HOUR:
            return False
        redis_client.incr(minute_key)
        redis_client.expire(minute_key, 120)
        redis_client.incr(hour_key)
        redis_client.expire(hour_key, 7200)
    except Exception:  # noqa: BLE001 - a broken counter must not block the tool
        return True
    return True


def _exec_flai_check(ctx: dict[str, Any], topic: str = "") -> str:
    """Render the read-only help check for a topic, the topic list or a self-check."""
    from app.help_checks import help_tool_text

    lang = ctx.get("lang", "ru")
    if not _flai_check_rate_allowed(ctx):
        with force_locale(lang):
            return "⚠️ " + str(_("Too many help checks; try again in a minute."))
    kwargs: dict[str, Any] = {
        "login": ctx.get("user_id"),
        "lang": lang,
        "app": ctx.get("app") or current_flai_app(),
    }
    task_id = str(ctx.get("task_id") or "")
    if task_id:
        kwargs["exclude_task_id"] = task_id
    return help_tool_text(str(topic or ""), **kwargs)


def _exec_get_current_time(ctx: dict[str, Any]) -> str:
    """Get current time using the app's timezone settings."""
    from app.utils import get_current_time_in_timezone

    app = ctx.get("app")
    lang = ctx.get("lang", "ru")
    time_str = get_current_time_in_timezone(app, lang=lang)
    if time_str:
        return time_str
    with force_locale(lang):
        return str(_("Current time unavailable"))


def _exec_calculator(ctx: dict[str, Any], expression: str) -> str:
    """Evaluate a math expression safely."""
    try:
        result = safe_eval(expression)
        if isinstance(result, float):
            if result == int(result) and not math.isinf(result):
                return str(int(result))
            return f"{result:.10g}"
        return str(result)
    except ZeroDivisionError:
        lang = ctx.get("lang", "ru")
        with force_locale(lang):
            return str(_("Division by zero"))
    except (ValueError, SyntaxError) as e:
        # A parse message is about the user's own expression and carries nothing
        # from the environment, so it is more useful to the model than a generic
        # sentence. Unexpected exceptions take the path below instead.
        lang = ctx.get("lang", "ru")
        with force_locale(lang):
            return str(_("Calculation error: {error}").format(error=str(e)))
    except Exception:
        logger.exception("calculator failed")
        lang = ctx.get("lang", "ru")
        with force_locale(lang):
            return str(_("The tool could not complete the request."))


def _exec_web_search(ctx: dict[str, Any], query: str, lang: str = "ru") -> str:
    """Search the web via Tavily (when the user has a key) or SearXNG."""
    from app.tavily_keys import get_tavily_key

    app = ctx.get("app")
    search_module = app.modules.get("search") if app else None
    user_id = ctx.get("user_id")
    api_key = get_tavily_key(user_id) if isinstance(user_id, str) and user_id else None
    if not search_module or (not search_module.available and not api_key):
        with force_locale(lang):
            return str(_("Web search service unavailable"))

    max_results = app.config.get("SEARXNG_MAX_RESULTS", 7) if app else 7
    results, _provider = search_module.search_with_fallback(
        query, lang=lang, max_results=max_results, api_key=api_key, user_id=user_id
    )
    if not results:
        with force_locale(lang):
            return str(_("No results found for query: {query}").format(query=query))

    base = app.modules.get("base") if app else None
    search_max_chars = base.get_search_context_limit() if base and hasattr(base, "get_search_context_limit") else 7000
    formatted = search_module.format_results_context(results, lang=lang, max_chars=search_max_chars)
    return formatted  # type: ignore[no-any-return]


def _exec_read_page(ctx: dict[str, Any], url: str) -> str:
    """Read one web page through the crawler container."""
    from app.crawler_guard import BlockedUrlError, validate_url

    lang = ctx.get("lang", "ru")
    crawler = get_crawler_module()
    if not crawler:
        with force_locale(lang):
            return str(_("Page reading service is unavailable"))
    try:
        validate_url(url)
    except BlockedUrlError:
        with force_locale(lang):
            return str(_("This address is not available for reading"))
    try:
        return str(crawler.read_page(url, user_id=ctx.get("user_id")))
    except Exception:
        logger.error(f"read_page tool failed for {url[:256]}")
        with force_locale(lang):
            return str(_("Failed to read the page"))


def _exec_rag_search(ctx: dict[str, Any], query: str, top_k: int = 5) -> str:
    """Search user's documents via RAG module."""
    app = ctx.get("app")
    user_id = ctx.get("user_id")
    lang = ctx.get("lang", "ru")
    rag_module = app.modules.get("rag") if app else None
    if not rag_module or not rag_module.available:
        with force_locale(lang):
            return str(_("Document search service unavailable"))
    if not user_id:
        with force_locale(lang):
            return str(_("User not identified for document search"))

    try:
        chunks, _scores = rag_module.search(user_id, query, top_k=top_k)
    except Exception:
        logger.exception("RAG search tool failed")
        with force_locale(lang):
            return str(_("The tool could not complete the request."))

    if not chunks:
        with force_locale(lang):
            return str(_("No relevant documents found for query: {query}").format(query=query))

    parts = []
    for i, chunk in enumerate(chunks):
        text = chunk.get("text", "")
        filename = chunk.get("filename", "")
        parts.append(f"[{i + 1}. {filename}]\n{text}")

    result = "\n\n".join(parts)
    max_rag_chars = app.config.get("RAG_MAX_RESULTS_CHARS", 5000) if app else 5000
    if len(result) > max_rag_chars:
        result = result[:max_rag_chars] + "..."
    return result


def _exec_history_search(ctx: dict[str, Any], query: str, limit: int = 5) -> str:
    """Search the user's past conversations via lexical history search."""
    app = ctx.get("app")
    user_id = ctx.get("user_id")
    lang = ctx.get("lang", "ru")
    if not user_id:
        with force_locale(lang):
            return str(_("User not identified for conversation search"))

    from modules.history import format_history_context, search_history

    try:
        fragments = search_history(
            user_id,
            query,
            limit=limit,
            exclude_message_id=ctx.get("current_message_id"),
            exclude_session_id=ctx.get("current_session_id"),
            max_message_chars=app.config.get("HISTORY_MAX_MESSAGE_CHARS", 20000) if app else 20000,
        )
    except Exception:
        logger.exception("History search tool failed")
        with force_locale(lang):
            return str(_("The tool could not complete the request."))

    if not fragments:
        with force_locale(lang):
            return str(_("No past conversations found for query: {query}").format(query=query))

    max_chars = app.config.get("HISTORY_MAX_RESULTS_CHARS", 5000) if app else 5000
    return format_history_context(fragments, max_chars=max_chars)


def _exec_camera_snapshot(ctx: dict[str, Any], room: str) -> dict[str, Any]:
    """Get a snapshot from a camera. Returns dict with image_data or error."""
    app = ctx.get("app")
    user_id = ctx.get("user_id")
    lang = ctx.get("lang", "ru")
    cam_module = app.modules.get("cam") if app else None
    if not cam_module or not cam_module.available:
        with force_locale(lang):
            return {"success": False, "error": _("CCTV service unavailable")}

    result = cam_module.get_snapshot(user_id, room, lang=lang)
    if not result.get("success"):
        return result  # type: ignore[no-any-return]

    # A tool result reaches the model as TEXT: the base64 image would burn the
    # window and tell it nothing. The snapshot is described by the multimodal
    # model instead, which is the answer the tool loop needs ("is a cat there?").
    image_data = result.get("image_data") or ""
    multimodal = app.modules.get("multimodal") if app else None
    if image_data and multimodal is not None and getattr(multimodal, "available", False):
        with force_locale(lang):
            question = str(_("What is visible in this room right now? Name people, animals, objects and activity."))
        description, error = multimodal.process_image_with_text(
            image_data, question, "", lang=lang, session_id=None, response_style="neutral", mode="camera"
        )
        if error or not description:
            return {"success": False, "error": str(error or "description failed")}
        return {"success": True, "room": result.get("room_name", room), "description": description}
    return {
        "success": True,
        "room": result.get("room_name", room),
        "description": str(_("Snapshot captured; no description is available.")),
    }


def _exec_list_rooms(ctx: dict[str, Any]) -> dict[str, Any]:
    """The rooms this user may look at, code and localized name."""
    app = ctx.get("app")
    user_id = ctx.get("user_id")
    lang = ctx.get("lang", "ru")
    cam_module = app.modules.get("cam") if app else None
    if not cam_module or not cam_module.available:
        with force_locale(lang):
            return {"success": False, "error": _("CCTV service unavailable")}
    rooms = cam_module.get_available_rooms(user_id) or {}
    return {
        "success": True,
        "rooms": [{"code": code, "name": cam_module.get_room_name(code, lang=lang)} for code in sorted(rooms)],
    }


# ── Time calculation helpers ────────────────────────────────────────

_WEEKDAY_MAP_RU = {
    "понедельник": 0,
    "вторник": 1,
    "среда": 2,
    "четверг": 3,
    "пятница": 4,
    "суббота": 5,
    "воскресенье": 6,
    "пн": 0,
    "вт": 1,
    "ср": 2,
    "чт": 3,
    "пт": 4,
    "сб": 5,
    "вс": 6,
}
_WEEKDAY_MAP_EN = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}
_WEEKDAY_NAMES_RU = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
_WEEKDAY_NAMES_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _parse_date_param(date_str: str, tz: str = "Europe/Moscow") -> pendulum.DateTime:
    """Parse a date parameter, supporting 'today' keyword."""
    import pendulum

    if not date_str or date_str.lower() == "today":
        return pendulum.now(tz).start_of("day")
    return pendulum.parse(date_str, exact=True)  # type: ignore[return-value]


def _format_date_result(dt: pendulum.DateTime, fmt: str, lang: str = "ru") -> str:
    """Format a date for display."""
    if fmt == "iso":
        return dt.to_date_string()
    if fmt == "short":
        return dt.format("DD.MM.YYYY")
    # long format
    if lang == "ru":
        return dt.format("D MMMM YYYY, dddd", locale="ru")
    return dt.format("MMMM D, YYYY, dddd", locale="en")


def _exec_time_calc(
    ctx: dict[str, Any],
    operation: str,
    weekday: str = "",
    date: str = "",
    from_date: str = "",
    to_date: str = "",
    days: int = 0,
    day: int = 0,
    period: str = "",
    format: str = "long",
) -> str:
    """Execute date/time calculations using Pendulum."""
    lang = ctx.get("lang", "ru")
    tz = "Europe/Moscow"

    try:
        if operation == "days_until_weekday":
            if not weekday:
                with force_locale(lang):
                    return str(_("Date calculation error: {error}").format(error="weekday is required"))
            weekday_lower = weekday.lower()
            weekday_num = _WEEKDAY_MAP_RU.get(weekday_lower)
            if weekday_num is None:
                weekday_num = _WEEKDAY_MAP_EN.get(weekday_lower)
            if weekday_num is None:
                with force_locale(lang):
                    return str(_("Date calculation error: {error}").format(error=f"unknown weekday: {weekday}"))
            d = _parse_date_param(date, tz)
            days_ahead = (weekday_num - d.weekday()) % 7
            if days_ahead == 0:
                days_ahead = 7
            return str(days_ahead)

        elif operation == "days_until_date":
            d = _parse_date_param(date, tz)
            today = pendulum.now(tz).start_of("day")
            diff = (d - today).in_days()
            return str(diff)

        elif operation == "days_until_end_of":
            if not period:
                with force_locale(lang):
                    return str(_("Date calculation error: {error}").format(error="period is required"))
            now = pendulum.now(tz)
            today = now.start_of("day")
            year, month = now.year, now.month

            if period in ("month", "месяц"):
                end = now.end_of("month")
            elif period in ("quarter", "квартал"):
                q = (month - 1) // 3
                q_end_month = q * 3 + 3
                end = pendulum.datetime(year, q_end_month, 28, tz=tz).end_of("month")
            elif period in ("Q1", "q1"):
                end = pendulum.datetime(year, 3, 31, tz=tz)
            elif period in ("Q2", "q2"):
                end = pendulum.datetime(year, 6, 30, tz=tz)
            elif period in ("Q3", "q3"):
                end = pendulum.datetime(year, 9, 30, tz=tz)
            elif period in ("Q4", "q4"):
                end = pendulum.datetime(year, 12, 31, tz=tz)
            elif period in ("H1", "h1", "1H", "1h"):
                end = pendulum.datetime(year, 6, 30, tz=tz)
            elif period in ("H2", "h2", "2H", "2h"):
                end = pendulum.datetime(year, 12, 31, tz=tz)
            elif period in ("half", "полугодие"):
                end = pendulum.datetime(year, 6, 30, tz=tz) if month <= 6 else pendulum.datetime(year, 12, 31, tz=tz)  # noqa: SIM108
            elif period in ("year", "год"):
                end = pendulum.datetime(year, 12, 31, tz=tz)
            elif period in ("spring", "весна"):
                end = pendulum.datetime(year, 5, 31, tz=tz)
            elif period in ("summer", "лето"):
                end = pendulum.datetime(year, 8, 31, tz=tz)
            elif period in ("autumn", "осень"):
                end = pendulum.datetime(year, 11, 30, tz=tz)
            elif period in ("winter", "зима"):
                end = pendulum.datetime(year + 1, 2, 28, tz=tz)
            elif period.upper().startswith("W"):
                try:
                    week_num = int(period[1:])
                    if week_num < 1 or week_num > 52:
                        raise ValueError
                    # ISO week 1 is the week containing Jan 4
                    jan4 = pendulum.datetime(year, 1, 4, tz=tz)
                    week1_start = jan4.start_of("week")
                    target_start = week1_start.add(weeks=week_num - 1)
                    end = target_start.add(days=6)
                except (ValueError, IndexError):
                    with force_locale(lang):
                        return str(_("Date calculation error: {error}").format(error=f"invalid week number: {period}"))
            else:
                with force_locale(lang):
                    return str(_("Date calculation error: {error}").format(error=f"unknown period: {period}"))

            diff = (end - today).in_days()
            return str(diff)

        elif operation == "days_since_end_of":
            if not period:
                with force_locale(lang):
                    return str(_("Date calculation error: {error}").format(error="period is required"))
            now = pendulum.now(tz)
            today = now.start_of("day")
            year, month = now.year, now.month

            if period in ("month", "месяц"):
                end = now.end_of("month")
            elif period in ("quarter", "квартал"):
                q = (month - 1) // 3
                q_end_month = q * 3 + 3
                end = pendulum.datetime(year, q_end_month, 28, tz=tz).end_of("month")
            elif period in ("Q1", "q1"):
                end = pendulum.datetime(year, 3, 31, tz=tz)
            elif period in ("Q2", "q2"):
                end = pendulum.datetime(year, 6, 30, tz=tz)
            elif period in ("Q3", "q3"):
                end = pendulum.datetime(year, 9, 30, tz=tz)
            elif period in ("Q4", "q4"):
                end = pendulum.datetime(year, 12, 31, tz=tz)
            elif period in ("H1", "h1", "1H", "1h"):
                end = pendulum.datetime(year, 6, 30, tz=tz)
            elif period in ("H2", "h2", "2H", "2h"):
                end = pendulum.datetime(year, 12, 31, tz=tz)
            elif period in ("half", "полугодие"):
                end = pendulum.datetime(year, 6, 30, tz=tz) if month <= 6 else pendulum.datetime(year, 12, 31, tz=tz)  # noqa: SIM108
            elif period in ("year", "год"):
                end = pendulum.datetime(year, 12, 31, tz=tz)
            elif period in ("spring", "весна"):
                end = pendulum.datetime(year, 5, 31, tz=tz)
            elif period in ("summer", "лето"):
                end = pendulum.datetime(year, 8, 31, tz=tz)
            elif period in ("autumn", "осень"):
                end = pendulum.datetime(year, 11, 30, tz=tz)
            elif period in ("winter", "зима"):
                end = pendulum.datetime(year + 1, 2, 28, tz=tz)
            elif period.upper().startswith("W"):
                try:
                    week_num = int(period[1:])
                    if week_num < 1 or week_num > 52:
                        raise ValueError
                    jan4 = pendulum.datetime(year, 1, 4, tz=tz)
                    week1_start = jan4.start_of("week")
                    target_start = week1_start.add(weeks=week_num - 1)
                    end = target_start.add(days=6)
                except (ValueError, IndexError):
                    with force_locale(lang):
                        return str(_("Date calculation error: {error}").format(error=f"invalid week number: {period}"))
            else:
                with force_locale(lang):
                    return str(_("Date calculation error: {error}").format(error=f"unknown period: {period}"))

            diff = (today - end).in_days()
            return str(diff)

        elif operation == "find_next_weekday_on_day":
            if not weekday or not day:
                with force_locale(lang):
                    return str(_("Date calculation error: {error}").format(error="weekday and day are required"))
            weekday_lower = weekday.lower()
            weekday_num = _WEEKDAY_MAP_RU.get(weekday_lower)
            if weekday_num is None:
                weekday_num = _WEEKDAY_MAP_EN.get(weekday_lower)
            if weekday_num is None:
                with force_locale(lang):
                    return str(_("Date calculation error: {error}").format(error=f"unknown weekday: {weekday}"))
            now = pendulum.now(tz).start_of("day")
            current = now
            for _day_offset in range(366):
                if current.day == day and current.weekday() == weekday_num:
                    if lang == "ru":
                        return current.format("D MMMM YYYY, dddd", locale="ru")
                    return current.format("MMMM D, YYYY, dddd", locale="en")
                current = current.add(days=1)
            with force_locale(lang):
                return str(_("Date calculation error: {error}").format(error="no matching date found in next year"))

        elif operation == "day_of_week":
            d = _parse_date_param(date, tz)
            if lang == "ru":
                return _WEEKDAY_NAMES_RU[d.weekday()]
            return _WEEKDAY_NAMES_EN[d.weekday()]

        elif operation == "days_between":
            d1 = _parse_date_param(from_date or date, tz)
            d2 = _parse_date_param(to_date, tz)
            diff = (d2 - d1).in_days()
            return str(diff)

        elif operation == "add_days":
            d = _parse_date_param(date, tz)
            result = d.add(days=days)
            return _format_date_result(result, format, lang)

        elif operation == "format_date":
            d = _parse_date_param(date, tz)
            return _format_date_result(d, format, lang)

        else:
            with force_locale(lang):
                return str(_("Unknown time_calc operation: {op}").format(op=operation))

    except ValueError as e:
        with force_locale(lang):
            return str(_("Date calculation error: {error}").format(error=str(e)))
    except Exception:
        logger.exception("time_calc failed")
        with force_locale(lang):
            return str(_("The tool could not complete the request."))


# ── Tool dispatch ────────────────────────────────────────────────────

def _ground_target(value: str, message: str) -> str:
    """The host the user actually typed, when the model's copy is off by a character.

    A small model merges the word next to a name into the name — measured on the
    live installation, a question about the name servers of ``prits.ru`` reached
    ``net_dns`` as ``pritns.ru`` while the kernel's own query was correct, so the
    mistake is the tool argument and not the routing. The message is the source of
    truth: a candidate replaces the argument only when the argument does not appear
    in the message verbatim and a host-like token there is a near match. Nothing is
    rewritten when the user typed what the model sent.
    """
    text = str(value or "").strip()
    if not text or not message:
        return text
    lowered = str(message).lower()
    if text.lower() in lowered:
        return text
    _original = text

    import difflib
    import re

    candidates = re.findall(r"[0-9a-z](?:[0-9a-z.-]*[0-9a-z])?", lowered)
    best: tuple[float, str] | None = None
    for candidate in candidates:
        if "." not in candidate or abs(len(candidate) - len(text)) > 2:
            continue
        ratio = difflib.SequenceMatcher(None, candidate, text.lower()).ratio()
        if ratio >= 0.85 and (best is None or ratio > best[0]):
            best = (ratio, candidate)
    if best is None:
        return text
    logger.info(f"network target repaired from the user's message: {_original} -> {best[1]}")
    return best[1]


def _run_net_tool(tool: str, endpoint: str, ctx: dict[str, Any], payload: dict[str, Any], target: str) -> str:
    """Permission, blocked address, rate limit, one call, one audit line.

    The audit is written in a ``finally``: a call that failed still happened, and
    "who scanned what" must survive the failure that made it interesting.
    """
    from app import netdiag

    lang = ctx.get("lang", "ru")
    login = str(ctx.get("user_id") or "")
    with force_locale(lang):
        if not login:
            return "⚠️ " + str(_("User not identified for network tools"))
        if not netdiag.user_allowed(login):
            return "⚠️ " + str(_("Network tools are not available to you."))
        if not netdiag.available():
            return "⚠️ " + str(_("The network diagnostics service is not running"))

    if netdiag.blocked_target(target):
        # The guard's phrase is English; the user reads their own language.
        with force_locale(lang):
            return "⚠️ " + str(_("This address is refused: {reason}").format(reason=_("loopback or link-local")))

    if not netdiag.check_rate_limit(login):
        with force_locale(lang):
            return "⚠️ " + str(_("Too many network calls; try again in a minute."))

    started = time.monotonic()
    ok = False
    try:
        answer = netdiag.call(endpoint, payload)
        text = netdiag.output_of(answer)
        if not text:
            with force_locale(lang):
                text = "⚠️ " + str(_("The diagnostics service returned nothing"))
        ok = not text.startswith("⚠️ ")
        return text
    except Exception:  # noqa: BLE001 - a failed call is a sentence, not a crash
        logger.exception(f"network tool {tool} failed")
        with force_locale(lang):
            return "⚠️ " + str(_("The tool could not complete the request."))
    finally:
        netdiag.record_call(login, tool, target, ok, time.monotonic() - started)


def _exec_net_dns(ctx: dict[str, Any], **kw: Any) -> str:
    name = _ground_target(str(kw.get("name", "")).strip(), str(ctx.get("message_text") or ""))
    payload = {"name": name}
    if kw.get("type"):
        payload["type"] = str(kw["type"])
    if kw.get("server"):
        payload["server"] = str(kw["server"])
    return _run_net_tool("net_dns", "dns", ctx, payload, name)


def _exec_net_whois(ctx: dict[str, Any], **kw: Any) -> str:
    target = _ground_target(str(kw.get("target", "")).strip(), str(ctx.get("message_text") or ""))
    return _run_net_tool("net_whois", "whois", ctx, {"target": target}, target)


def _exec_net_ping(ctx: dict[str, Any], **kw: Any) -> str:
    host = _ground_target(str(kw.get("host", "")).strip(), str(ctx.get("message_text") or ""))
    payload = {"host": host}
    if kw.get("count") is not None:
        payload["count"] = kw["count"]
    return _run_net_tool("net_ping", "ping", ctx, payload, host)


def _exec_net_trace(ctx: dict[str, Any], **kw: Any) -> str:
    host = _ground_target(str(kw.get("host", "")).strip(), str(ctx.get("message_text") or ""))
    payload = {"host": host}
    if kw.get("hops") is not None:
        payload["hops"] = kw["hops"]
    return _run_net_tool("net_trace", "trace", ctx, payload, host)


def _exec_net_ports(ctx: dict[str, Any], **kw: Any) -> str:
    host = _ground_target(str(kw.get("host", "")).strip(), str(ctx.get("message_text") or ""))
    payload: dict[str, Any] = {"host": host}
    if kw.get("services"):
        payload["service_version"] = True
    return _run_net_tool("net_ports", "ports", ctx, payload, host)


def _exec_net_http(ctx: dict[str, Any], **kw: Any) -> str:
    url = str(kw.get("url", "")).strip()
    return _run_net_tool("net_http", "http", ctx, {"url": url}, url)


def _exec_net_speed(ctx: dict[str, Any], **kw: Any) -> str:
    host = _ground_target(str(kw.get("host", "")).strip(), str(ctx.get("message_text") or ""))
    payload = {"host": host}
    for key in ("port", "seconds"):
        if kw.get(key) is not None:
            payload[key] = kw[key]
    return _run_net_tool("net_speed", "speed", ctx, payload, host)


def _schedule_refusal(language: str, refusal) -> str:
    """A refusal is a question back, never a guess at the time."""
    from flask_babel import force_locale

    with force_locale(language):
        if refusal.code == "time_unclear":
            return "⚠️ " + str(_("I could not tell the time. When should it happen?"))
        if refusal.code == "interval_too_small":
            # Literal gettext calls: a message chosen through a variable is invisible to the
            # extractor and would ship in the source language.
            if refusal.params.get("kind") == "action":
                return "⚠️ " + str(
                    _("An action cannot run more often than every {minutes} minutes on this installation")
                ).format(minutes=refusal.params.get("floor"))
            return "⚠️ " + str(_("A reminder cannot repeat more often than every {minutes} minutes")).format(
                minutes=refusal.params.get("floor")
            )
        if refusal.code == "repeat_unclear":
            return "⚠️ " + str(_("That repetition is not one I know: once, daily, weekly, monthly or minutes"))
        if refusal.code == "weekdays_unclear":
            return "⚠️ " + str(_("I could not tell which weekdays. Name them as 1 = Monday … 7 = Sunday"))
        if refusal.code == "weekdays_not_weekly":
            return "⚠️ " + str(_("Several weekdays only make sense for a weekly schedule"))
        if refusal.code == "in_the_past":
            return "⚠️ " + str(_("That time has already passed: {when}. When should it happen?")).format(
                when=refusal.params.get("when").strftime("%Y-%m-%d %H:%M")
            )
        if refusal.code == "empty_body":
            return "⚠️ " + str(_("There is nothing to send or do. What should happen?"))
        if refusal.code == "too_long":
            return "⚠️ " + str(_("That is too long to schedule (max {limit} characters)")).format(
                limit=refusal.params.get("limit")
            )
        return "⚠️ " + str(_("The schedule could not be created"))


def _exec_start_task(ctx: dict[str, Any], **kw: Any) -> str:
    """Launch an ordinary task: it is the person's, and its result stays in their list."""
    from flask import current_app
    from flask_babel import force_locale

    from app import userdb
    from app.scheduler import _SERVICE_TO_TASK_CLASS
    from app.tasks import store as task_store

    language = str(ctx.get("lang") or "ru")
    login = str(ctx.get("user_id") or "")
    goal = str(kw.get("goal") or "").strip()
    title = (str(kw.get("title") or "").strip() or goal[:60])[:300]

    if not ctx.get("scheduler_run"):
        # The tool belongs to a run. Chat is never offered it, and a hallucinated
        # name from a chat turn must not create a task behind the person's back.
        with force_locale(language):
            return "⚠️ " + str(_("Only a scheduled action can start a task"))
    if not login:
        with force_locale(language):
            return "⚠️ " + str(_("User not identified for the scheduler"))
    if not goal:
        with force_locale(language):
            return "⚠️ " + str(_("There is nothing to do: the task needs a goal"))
    if not current_app.config.get("TASKS_ENABLED", False):
        with force_locale(language):
            return "⚠️ " + str(_("Background tasks are disabled on this installation"))

    service_class = 2
    try:
        row = userdb.get_user_by_login(login) or {}
        service_class = int(row.get("service_class", 2))
    except Exception:  # noqa: BLE001 - an unknown account still gets the lowest class
        service_class = 2

    with force_locale(language):
        prefixed = str(_("🛠️ Scheduler: {name}")).format(name=title)
    task_id = task_store.create_task(
        login,
        _SERVICE_TO_TASK_CLASS.get(service_class, 5),
        prefixed,
        language,
        str(ctx.get("response_style") or "neutral"),
    )
    # The title is the list label; the planner reads its goal from step_plan.task_request.
    # Without this the task would plan by "Scheduler: <name>" and lose the actual work.
    task = task_store.update_task(task_id, step_plan={"task_request": goal})
    try:
        from app.tasks.events import publish_task_update

        if task is not None:
            publish_task_update(current_app, task)
    except Exception:  # noqa: BLE001 - a live view is advisory, never fatal
        current_app.logger.debug("could not publish the new task")
    current_app.logger.info(f"service run started task {task_id} ({prefixed})")
    with force_locale(language):
        return str(_("🛠️ {title} — the task is started and its result will appear in Tasks")).format(
            title=title
        )


def _exec_schedule(ctx: dict[str, Any], kind: str, **kw: Any) -> str:
    """Create one scheduled item from the model's structured fields."""
    from flask import current_app
    from flask_babel import force_locale

    from app import scheduler_tools

    language = str(ctx.get("lang") or "ru")
    login = str(ctx.get("user_id") or "")
    if not login:
        with force_locale(language):
            return "⚠️ " + str(_("User not identified for the scheduler"))

    body = kw.get("goal") if kind == "action" else kw.get("text")
    zone_name = scheduler_tools.installation_zone_name(current_app)
    try:
        _item_id, local = scheduler_tools.create_item(
            kind,
            login,
            kw.get("when"),
            str(body or ""),
            title=str(kw.get("title") or ""),
            repeat=kw.get("repeat"),
            every_minutes=kw.get("every_minutes"),
            zone_name=zone_name,
            in_minutes=kw.get("in_minutes"),
            weekdays=kw.get("weekdays"),
        )
    except scheduler_tools.ScheduleRefusalError as refusal:
        return _schedule_refusal(language, refusal)

    from app.scheduler import render_when

    when = render_when(local, language)
    with force_locale(language):
        template = _("Action scheduled for {when}") if kind == "action" else _("Reminder set for {when}")
        head = str(template).format(when=when)
        if str(kw.get("repeat") or "once") == "minutes":
            every = int(kw.get("every_minutes") or 0)
            if every:
                head += ", " + str(_("then every {minutes} minutes")).format(minutes=every)
    return f"🔔 {head}" if kind == "reminder" else f"⚙️ {head}"


def _exec_schedule_reminder(ctx: dict[str, Any], **kw: Any) -> str:
    return _exec_schedule(ctx, "reminder", **kw)


def _exec_schedule_action(ctx: dict[str, Any], **kw: Any) -> str:
    return _exec_schedule(ctx, "action", **kw)


ISOLATE_VOICE_TOOL = "isolate_voice"

# Measured on the reference CPU host: cleaning costs 12-20x the length of the
# recording. 15 is the middle of that range and is used only to tell the person
# how long to expect; the real time is whatever the sidecar takes.
_CPU_COST_FACTOR = 15


def _attachment_bytes(app: Any, attachment: dict[str, Any]) -> bytes | None:
    """The attachment's bytes, from disk or the legacy base64 payload."""
    path = str(attachment.get("file_path") or "")
    if path:
        try:
            return (Path(app.config["UPLOAD_FOLDER"]) / path).read_bytes()
        except (OSError, KeyError, AttributeError, TypeError):
            return None
    data = str(attachment.get("file_data") or "")
    if not data:
        return None
    try:
        return base64.b64decode(data)
    except (TypeError, ValueError):
        return None


def _message_audio_attachment(session_id: str, message_id: Any) -> dict[str, Any] | None:
    """The first audio or video part of one message, or None.

    Every attachment part carries its own ``file_path``, written before the row;
    the row-level columns are the legacy shape a single attachment used. The
    bytes are read by the task, so only a path or a base64 payload is returned.
    """
    try:
        numeric_id = int(message_id)
    except (TypeError, ValueError):
        return None
    from app.database import get_db

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT content, file_type, file_name, file_path, file_data "
            "FROM messages WHERE id = %s AND session_id = %s",
            (numeric_id, session_id),
        )
        row = cursor.fetchone()
    if not row:
        return None
    row = dict(row)

    def _is_audio(part: dict[str, Any]) -> bool:
        kind = str(part.get("type") or "")
        mime = str(part.get("file_type") or "")
        return kind in ("audio", "video") or mime.startswith(("audio/", "video/"))

    parts: list[dict[str, Any]] = []
    try:
        parsed = json.loads(row.get("content") or "[]")
        if isinstance(parsed, list):
            parts = [part for part in parsed if isinstance(part, dict) and _is_audio(part)]
    except (TypeError, ValueError):
        parts = []
    if not parts and _is_audio(row):
        parts = [row]
    if not parts:
        return None
    part = parts[0]
    return {
        "file_path": part.get("file_path") or row.get("file_path"),
        "file_data": None if part.get("file_path") else row.get("file_data"),
        "file_name": part.get("file_name") or row.get("file_name") or "audio",
        "file_type": part.get("file_type") or row.get("file_type") or "audio/webm",
    }


def _message_image_attachment(session_id: str, message_id: Any) -> dict[str, Any] | None:
    """The first image part of one message, or None."""
    try:
        numeric_id = int(message_id)
    except (TypeError, ValueError):
        return None
    from app.database import get_db

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT content, file_type, file_name, file_path, file_data "
            "FROM messages WHERE id = %s AND session_id = %s",
            (numeric_id, session_id),
        )
        row = cursor.fetchone()
    if not row:
        return None
    row = dict(row)

    def _is_image(part: dict[str, Any]) -> bool:
        return str(part.get("type") or "") == "image" or str(part.get("file_type") or "").startswith("image/")

    parts: list[dict[str, Any]] = []
    try:
        parsed = json.loads(row.get("content") or "[]")
        if isinstance(parsed, list):
            parts = [part for part in parsed if isinstance(part, dict) and _is_image(part)]
    except (TypeError, ValueError):
        parts = []
    if not parts and _is_image(row):
        parts = [row]
    if not parts:
        return None
    part = parts[0]
    return {
        "file_path": part.get("file_path") or row.get("file_path"),
        "file_data": None if part.get("file_path") else row.get("file_data"),
        "file_name": part.get("file_name") or row.get("file_name") or "image",
        "file_type": part.get("file_type") or row.get("file_type") or "image/png",
    }


def voice_isolation_allowance(
    redis: Any, login: str, seconds: float, limit_minutes: int
) -> tuple[bool, int | None]:
    """May this user clean a recording of ``seconds`` today?

    Measured 2026-12-04: five minutes of audio costs 75-100 minutes on the CPU and
    the sidecar serves one request at a time, so a day needs a ceiling. The counter
    is per login and per day in Redis (two-day TTL), charged in input seconds: the
    real cost, not the file size. ``0`` disables the ceiling.

    Returns ``(allowed, remaining_seconds)``; ``remaining`` is ``None`` when the
    ceiling is off.
    """
    if limit_minutes <= 0:
        return True, None
    limit_seconds = int(limit_minutes) * 60
    key = f"voice_iso:seconds:{login}"
    used = int(redis.get(key) or 0)
    remaining = max(0, limit_seconds - used)
    if float(seconds) > remaining:
        return False, remaining
    redis.incrby(key, int(round(seconds)))
    redis.expire(key, 2 * 24 * 3600)
    return True, remaining - int(round(seconds))


def _exec_isolate_voice(ctx: dict[str, Any]) -> str:
    """Queue speech cleaning for the audio attached to this message."""
    language = str(ctx.get("lang") or "ru")
    app = ctx.get("app") or current_flai_app()

    def _refusal(text: str) -> str:
        with force_locale(language):
            return "⚠️ " + text

    login = str(ctx.get("user_id") or "")
    session_id = str(ctx.get("current_session_id") or "")
    if not login or not session_id or not ctx.get("current_message_id"):
        with force_locale(language):
            return _refusal(str(_("There is no audio attached to this message. Attach the recording and ask again.")))

    from modules import voice_isolation

    if not voice_isolation.available():
        with force_locale(language):
            return _refusal(str(_("Voice isolation is not available right now.")))

    attachment = _message_audio_attachment(session_id, ctx.get("current_message_id"))
    if not attachment:
        with force_locale(language):
            return _refusal(str(_("There is no audio attached to this message. Attach the recording and ask again.")))

    # A dictated voice message carries a transcript, not a request to clean it:
    # the kernel still names the tool, and the model then calls it on its own.
    if not str(ctx.get("display_text") or "").strip():
        with force_locale(language):
            return _refusal(str(_("No cleaning was requested for this message.")))

    # Refuse before promising anything: the task used to answer "cleaning has
    # started" and only then fail with the length error, which reads as two
    # contradictory messages.
    cap_seconds = int(setting("VOICE_ISOLATION_ACTION_MAX_SECONDS", 300) or 300)
    on_gpu = voice_isolation.device() == "cuda"
    seconds = 0.0
    audio_bytes = _attachment_bytes(app, attachment)
    if audio_bytes:
        try:
            seconds = voice_isolation.duration(
                audio_bytes,
                str(attachment.get("file_type") or "application/octet-stream"),
                str(attachment.get("file_name") or "audio"),
            )
        except voice_isolation.IsolationError as exc:
            logger.info("Voice isolation duration unknown: %s", exc)
    if seconds > cap_seconds:
        with force_locale(language):
            return _refusal(
                str(_("The recording is {seconds} seconds long; the limit is {limit} seconds.")).format(
                    seconds=round(seconds), limit=cap_seconds
                )
            )

    limit_minutes = int(setting("VOICE_ISOLATION_DAILY_MINUTES", 60) or 0)
    allowed, _remaining = voice_isolation_allowance(
        app.request_queue.redis, login, seconds or 0, limit_minutes
    )
    if not allowed:
        with force_locale(language):
            return _refusal(
                str(_("The daily voice-isolation limit is used up ({minutes} minutes). Try again tomorrow.")).format(
                    minutes=limit_minutes
                )
            )

    display = (
        str(ctx.get("display_text") or "").strip()
        or str(ctx.get("message_text") or "").strip()
        or str(attachment.get("file_name") or "")
    )
    _task_id, queue_info = app.request_queue.add_request(
        login,
        session_id,
        {
            "type": "voice_isolate",
            "text": display,
            "display_text": display,
            "file_path": attachment.get("file_path"),
            "file_data": attachment.get("file_data"),
            "file_name": attachment.get("file_name"),
            "file_type": attachment.get("file_type"),
            "preview": (display[:50] + "...") if display else "Voice",
        },
        int(ctx.get("user_class") or 2),
        language,
        task_type="voice_isolate",
    )
    # Measured: ~0.3x the recording on a card plus ~10 s for the process and the
    # model swap; 15x on the CPU. Short recordings used to be rounded up to a
    # whole minute, which promised 60 s for a 7 s file that took 5.
    wait_seconds = 0
    if seconds:
        wait_seconds = (
            int(round(seconds * 0.3 + 10)) if on_gpu else int(round(seconds * _CPU_COST_FACTOR))
        )
    # The sidecar serves one request at a time; a position above one is the wait
    # the person actually has, and it is known exactly at enqueue time.
    position = int((queue_info or {}).get("position") or 0)
    ahead = max(0, position - 1)

    with force_locale(language):
        if ahead:
            wait_seconds += int((queue_info or {}).get("estimated_seconds") or 0)
        if 0 < wait_seconds < 60:
            return str(
                _(
                    "The recording is being cleaned and will arrive as a separate message. "
                    "On this machine it takes about {seconds} seconds."
                )
            ).format(seconds=max(5, wait_seconds))
        if wait_seconds:
            answer = str(
                _(
                    "The recording is being cleaned and will arrive as a separate message. "
                    "On this machine it takes about {minutes} minutes."
                )
            ).format(minutes=max(1, round(wait_seconds / 60)))
            if ahead:
                answer += " " + str(_("There are {count} requests ahead of it in the queue.")).format(count=ahead)
            return answer
        answer = str(_("The recording is being cleaned and will arrive as a separate message."))
        if ahead:
            answer += " " + str(_("There are {count} requests ahead of it in the queue.")).format(count=ahead)
        return answer


def _exec_generate_music(ctx: dict[str, Any], **kw: Any) -> str:
    """Queue a song and answer with a sentence the model can repeat."""
    from flask_babel import force_locale

    language = str(ctx.get("lang") or "ru")
    app = ctx.get("app") or current_flai_app()
    module = (getattr(app, "modules", {}) or {}).get("music")
    if module is None:
        with force_locale(language):
            return "⚠️ " + str(_("Music generation module unavailable"))
    login = str(ctx.get("user_id") or "")
    session_id = str(ctx.get("current_session_id") or "")
    if not login or not session_id:
        with force_locale(language):
            return "⚠️ " + str(_("Music generation module unavailable"))

    prompt = str(kw.get("prompt") or "").strip() or "pop song"
    # No lyrics is a request for instrumental music, which the sidecar supports.
    lyrics = str(kw.get("lyrics") or "").strip()
    try:
        duration = int(kw.get("duration_s") or 0)
    except (TypeError, ValueError):
        duration = 0
    from modules.music import fit_duration, lyric_lines

    # Six seconds per line is the sizing; only a text that cannot fit the largest
    # song is refused. A 16-line Russian lyric sung end to end, so the line count
    # is not a limit by itself — the same count in English looped the chorus.
    if lyric_lines(lyrics) * 6 > module.max_duration_s:
        with force_locale(language):
            return "⚠️ " + str(_("The lyrics are too long for one song; split the text into parts"))
    requested = duration or module.default_duration_s
    if requested < 10 or requested > module.max_duration_s:
        with force_locale(language):
            return "⚠️ " + str(_("A song lasts from 10 to 600 seconds"))
    # A duration shorter than the lyrics allows makes the model drop the chorus.
    duration = min(fit_duration(lyrics, requested, module.default_duration_s), module.max_duration_s)

    # The message must quote the person, not the English style prompt the model wrote.
    display = str(ctx.get("message_text") or "").strip() or prompt
    seed: int | None = None
    raw_seed = kw.get("seed")
    if raw_seed is not None and str(raw_seed).strip() != "":
        try:
            seed = int(str(raw_seed))
        except ValueError:
            seed = None
    payload: dict[str, Any] = {
        "type": "music_gen", "text": display, "prompt": prompt, "lyrics": lyrics,
        "duration": duration, "preview": (display[:50] + "...") if display else "Music",
    }
    if seed is not None:
        payload["seed"] = seed
    app.request_queue.add_request(
        login,
        session_id,
        payload,
        int(ctx.get("user_class") or 2),
        language,
        task_type="music_gen",
    )
    with force_locale(language):
        return str(_("The song is still being created and will arrive as a separate message. Do not say it is ready."))


def _exec_separate_stems(ctx: dict[str, Any]) -> str:
    """Queue Demucs separation for the audio attached to this message."""
    from flask_babel import force_locale

    from app.config import setting
    from modules import stems

    language = str(ctx.get("lang") or "ru")
    app = ctx.get("app") or current_flai_app()
    login = str(ctx.get("user_id") or "")
    session_id = str(ctx.get("current_session_id") or "")

    if not stems.available():
        with force_locale(language):
            return "⚠️ " + str(_("Stem separation is not available right now."))

    attachment = _message_audio_attachment(session_id, ctx.get("current_message_id"))
    if not attachment:
        with force_locale(language):
            return "⚠️ " + str(_("There is no audio attached to this message. Attach the recording and ask again."))

    audio_bytes = _attachment_bytes(app, attachment)
    if not audio_bytes:
        with force_locale(language):
            return "⚠️ " + str(_("The attached recording could not be read."))

    cap_seconds = int(setting("STEM_MAX_MINUTES", 15) or 15) * 60
    seconds = 0.0
    try:
        seconds = stems.duration(
            audio_bytes,
            str(attachment.get("file_type") or "application/octet-stream"),
            str(attachment.get("file_name") or "audio"),
        )
    except stems.StemError as exc:
        logger.info("Stem separation duration unknown: %s", exc)
    if seconds > cap_seconds:
        with force_locale(language):
            return "⚠️ " + str(
                _("The recording is {seconds} seconds long; the limit is {limit} seconds.")
            ).format(seconds=round(seconds), limit=cap_seconds)

    display = (
        str(ctx.get("display_text") or "").strip()
        or str(ctx.get("message_text") or "").strip()
        or str(attachment.get("file_name") or "")
    )
    app.request_queue.add_request(
        login,
        session_id,
        {
            "type": "stem_separate",
            "text": display,
            "display_text": display,
            "file_path": attachment.get("file_path"),
            "file_data": attachment.get("file_data"),
            "file_name": attachment.get("file_name"),
            "file_type": attachment.get("file_type"),
            "preview": (display[:50] + "...") if display else "Stems",
        },
        int(ctx.get("user_class") or 2),
        language,
        task_type="stem_separate",
    )
    # Measured 2026-12-04 on the reference CPU host: a 6.2 s song took 6.2 s warm
    # and 14.7 s on the first run; measured 2026-12-09, a 180 s track took 83.5 s.
    # The estimate comes from that point (RTF ~0.46 plus headroom).
    estimate = stems.estimate_seconds(seconds)
    with force_locale(language):
        if 0 < estimate < 60:
            return str(
                _("The recording is being separated and will arrive as a separate message. On this machine it takes about {seconds} seconds.")
            ).format(seconds=max(5, estimate))
        return str(
            _("The recording is being separated and will arrive as a separate message. On this machine it takes about {minutes} minutes.")
        ).format(minutes=max(1, round(estimate / 60)))


_EXECUTOR_MAP: dict[str, Any] = {
    FLAI_CHECK_TOOL: lambda ctx, **kw: _exec_flai_check(ctx, kw.get("topic", "")),
    "get_current_time": lambda ctx, **kw: _exec_get_current_time(ctx),
    "calculator": lambda ctx, **kw: _exec_calculator(ctx, kw.get("expression", "")),
    "generate_music": lambda ctx, **kw: _exec_generate_music(ctx, **kw),
    "isolate_voice": lambda ctx, **kw: _exec_isolate_voice(ctx),
    "separate_stems": lambda ctx, **kw: _exec_separate_stems(ctx),
    "image_to_svg": lambda ctx, **kw: _exec_image_to_svg(ctx),
    CODE_INTERPRETER_TOOL: lambda ctx, **kw: _exec_run_python(ctx, kw.get("code", ""), kw.get("documents")),
    "web_search": lambda ctx, **kw: _exec_web_search(ctx, kw.get("query", ""), kw.get("lang", "ru")),
    "read_page": lambda ctx, **kw: _exec_read_page(ctx, kw.get("url", "")),
    "rag_search": lambda ctx, **kw: _exec_rag_search(ctx, kw.get("query", ""), kw.get("top_k", 5)),
    "history_search": lambda ctx, **kw: _exec_history_search(ctx, kw.get("query", ""), kw.get("limit", 5)),
    "camera_snapshot": lambda ctx, **kw: _exec_camera_snapshot(ctx, kw.get("room", "")),
    "list_rooms": lambda ctx, **kw: _exec_list_rooms(ctx),
    "time_calc": lambda ctx, **kw: _exec_time_calc(ctx, **kw),
    "activate_skill": lambda ctx, **kw: _exec_activate_skill(kw.get("name", ""), kw.get("lang", "ru")),
    WRITE_DOCUMENT_TOOL: lambda ctx, **kw: _exec_write_document(ctx, **kw),
    LIST_DOCUMENTS_TOOL: lambda ctx, **kw: _exec_list_documents(ctx, **kw),
    READ_DOCUMENT_TOOL: lambda ctx, **kw: _exec_read_document(ctx, **kw),
    VIEW_IMAGE_TOOL: lambda ctx, **kw: _exec_view_image(
        ctx, kw.get("question", ""), kw.get("image") or kw.get("image_id") or ""
    ),
    EDIT_DOCUMENT_TOOL: lambda ctx, **kw: _exec_edit_document(ctx, **kw),
    RESTORE_DOCUMENT_VERSION_TOOL: lambda ctx, **kw: _exec_restore_document_version(ctx, **kw),
    "start_task": lambda ctx, **kw: _exec_start_task(ctx, **kw),
    "schedule_reminder": lambda ctx, **kw: _exec_schedule_reminder(ctx, **kw),
    "schedule_action": lambda ctx, **kw: _exec_schedule_action(ctx, **kw),
    "net_dns": lambda ctx, **kw: _exec_net_dns(ctx, **kw),
    "net_whois": lambda ctx, **kw: _exec_net_whois(ctx, **kw),
    "net_ping": lambda ctx, **kw: _exec_net_ping(ctx, **kw),
    "net_trace": lambda ctx, **kw: _exec_net_trace(ctx, **kw),
    "net_ports": lambda ctx, **kw: _exec_net_ports(ctx, **kw),
    "net_http": lambda ctx, **kw: _exec_net_http(ctx, **kw),
    "net_speed": lambda ctx, **kw: _exec_net_speed(ctx, **kw),
}


SKILL_LOADER_TOOL = "activate_skill"

# A run gets the chat catalogue minus these: the skill loader has no turn to load into, and a
# scheduler tool in a run would let a schedule create schedules.
SCHEDULER_RUN_EXCLUDED_TOOLS = frozenset({SKILL_LOADER_TOOL, "schedule_reminder", "schedule_action"})


def _exec_view_image(ctx: dict[str, Any], question: str = "", image: str = "") -> str:
    """Answer a follow-up question about an image already in this conversation."""
    language = str(ctx.get("lang") or "ru")
    app = ctx.get("app") or current_flai_app()

    def _refusal(text: Any) -> str:
        with force_locale(language):
            return "⚠️ " + str(text)

    prompt_question = " ".join(str(question or "").split())
    if not prompt_question:
        prompt_question = " ".join(str(ctx.get("display_text") or ctx.get("message_text") or "").split())
    if not prompt_question:
        with force_locale(language):
            return _refusal(_("State what to check in the image."))

    from app.session_images import (
        available_images_text,
        image_data_url,
        images_from_task,
        list_session_images,
        load_image_bytes,
        select_image,
    )

    login = str(ctx.get("user_id") or "")
    session_id = str(ctx.get("current_session_id") or "")
    task_id = str(ctx.get("task_id") or "")
    candidates: list[dict[str, Any]] = []
    if login and session_id:
        try:
            candidates = list_session_images(session_id, login)
        except Exception as exc:  # noqa: BLE001 - a failed lookup is a refusal, not a crash
            logger.warning("view_image: session images lookup failed: %s", exc)
            candidates = []
    if not candidates and task_id:
        candidates = images_from_task(task_id, ctx.get("task_images") or [])

    if not candidates:
        with force_locale(language):
            return _refusal(_("There are no images in this conversation yet."))

    selected = select_image(candidates, image)
    if selected is None:
        with force_locale(language):
            listing = available_images_text(candidates, language)
            return _refusal(
                str(_("Image not found in this conversation. Available: {images}")).format(images=listing)
            )

    raw = load_image_bytes(app, selected)
    if not raw:
        with force_locale(language):
            return _refusal(_("The image could not be read."))

    multimodal = getattr(app, "modules", {}).get("multimodal")
    if multimodal is None or not getattr(multimodal, "available", False):
        with force_locale(language):
            return _refusal(_("Multimodal model unavailable"))

    from app.utils import get_current_time_in_timezone

    current_time_str = get_current_time_in_timezone(app) or ""
    data_url = image_data_url(selected, raw)
    response_style = str(ctx.get("response_style") or "neutral")
    queue = getattr(app, "request_queue", None)
    guard = getattr(queue, "gpu_lock_guard", None)
    try:
        if callable(guard):
            with guard():
                reply, error = multimodal.process_image_with_text(
                    data_url,
                    prompt_question,
                    current_time_str,
                    lang=language,
                    session_id=None,
                    response_style=response_style,
                    mode="view",
                )
        else:
            reply, error = multimodal.process_image_with_text(
                data_url,
                prompt_question,
                current_time_str,
                lang=language,
                session_id=None,
                response_style=response_style,
                mode="view",
            )
    except Exception as exc:  # noqa: BLE001 - a tool failure becomes a localized sentence
        logger.warning("view_image: vision call failed: %s", exc)
        reply, error = None, str(exc)
    if error:
        with force_locale(language):
            if str(error).startswith("⚠️ "):
                return str(error)
            return _refusal(error)
    text = str(reply or "").strip()
    if not text:
        with force_locale(language):
            return _refusal(_("The image could not be analysed. Try again."))
    return text


def _exec_image_to_svg(ctx: dict[str, Any]) -> str:
    """Trace the attached image into an SVG document of the caller."""
    language = str(ctx.get("lang") or "ru")
    app = ctx.get("app") or current_flai_app()

    def _refusal(text: str) -> str:
        with force_locale(language):
            return "⚠️ " + str(text)

    login = str(ctx.get("user_id") or "")
    session_id = str(ctx.get("current_session_id") or "")
    if not login or not session_id or not ctx.get("current_message_id"):
        with force_locale(language):
            return _refusal(_("There is no image attached to this message. Attach the picture and ask again."))

    from modules import svg_trace

    if not svg_trace.available():
        with force_locale(language):
            return _refusal(_("Image tracing is not available right now."))

    attachment = _message_image_attachment(session_id, ctx.get("current_message_id"))
    image_bytes = _attachment_bytes(app, attachment) if attachment else None
    if not attachment or not image_bytes:
        with force_locale(language):
            return _refusal(_("There is no image attached to this message. Attach the picture and ask again."))

    try:
        svg = svg_trace.trace(image_bytes, str(attachment.get("file_type") or "image/png"))
    except svg_trace.SvgTraceError as exc:
        logger.warning("image_to_svg failed: %s", exc)
        with force_locale(language):
            return _refusal(_("The image could not be traced into SVG. Try a cleaner picture or a diagram."))

    from app import documents_write

    stem = Path(str(attachment.get("file_name") or "image")).stem or "image"
    try:
        written = documents_write.write_document_file(login, f"{stem}.svg", content=svg, fmt="svg")
    except documents_write.DocumentWriteError as exc:
        return _write_document_message(exc.code, exc.detail, language)
    with force_locale(language):
        return str(_("Traced the image into an editable SVG: {name}").format(name=written.filename))


def _clip_tool_text(text: str, limit: int) -> str:
    value = str(text or "")
    if len(value) <= limit:
        return value
    return value[:limit] + "\n… truncated"


def _interpreter_workspace_name(name: str, used: set[str]) -> str:
    import os

    base = str(name or "file").replace("\\", "/").rsplit("/", 1)[-1].strip() or "file"
    if base not in used:
        used.add(base)
        return base
    stem, suffix = os.path.splitext(base)
    for index in range(2, 100):
        candidate = f"{stem} ({index}){suffix}"
        if candidate not in used:
            used.add(candidate)
            return candidate
    used.add(base)
    return base


def _write_interpreter_output(user_id: str, item: dict[str, Any]) -> str:
    """Store one file the interpreter created through the document writer."""
    import base64
    import csv
    import io
    import os

    from app import documents_write

    name = str(item.get("name") or "").strip()
    if not name:
        raise ValueError("empty file name")
    extension = os.path.splitext(name)[1].lower()
    data = base64.b64decode(str(item.get("content_b64") or ""), validate=True)
    if extension == ".png":
        written = documents_write.write_document_file(user_id, name, fmt="png", raw_bytes=data)
    elif extension == ".svg":
        written = documents_write.write_document_file(user_id, name, content=data.decode("utf-8"), fmt="svg")
    elif extension == ".json":
        written = documents_write.write_document_file(user_id, name, content=data.decode("utf-8"), fmt="json")
    elif extension == ".md":
        written = documents_write.write_document_file(user_id, name, content=data.decode("utf-8"), fmt="md")
    elif extension in (".txt",):
        written = documents_write.write_document_file(user_id, name, content=data.decode("utf-8"), fmt="txt")
    elif extension == ".csv":
        rows = list(csv.reader(io.StringIO(data.decode("utf-8"))))
        written = documents_write.write_document_file(user_id, name, fmt="csv", rows=rows)
    elif extension == ".xlsx":
        from openpyxl import load_workbook

        workbook = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        sheets = []
        for sheet in workbook.worksheets:
            rows = [["" if cell is None else str(cell) for cell in row] for row in sheet.iter_rows(values_only=True)]
            if rows:
                sheets.append({"name": sheet.title, "rows": rows})
        workbook.close()
        if not sheets:
            raise ValueError("the workbook has no rows")
        written = documents_write.write_document_file(user_id, name, fmt="xlsx", sheets=sheets)
    else:
        raise ValueError(f"unsupported output format: {extension or 'none'}")
    return written.filename


def _exec_run_python(ctx: dict[str, Any], code: str, documents: Any = None) -> str:
    """Execute Python in the sandbox and save its output files as documents."""
    import base64
    import os

    from app import code_interpreter, documents_write

    language = str(ctx.get("lang") or "ru")
    app = ctx.get("app") or current_flai_app()
    login = str(ctx.get("user_id") or "")

    def _refusal(text: Any) -> str:
        with force_locale(language):
            return "⚠️ " + str(text)

    if not login:
        with force_locale(language):
            return _refusal(_("User not identified for documents"))
    if not code_interpreter.available():
        with force_locale(language):
            return _refusal(_("Python code execution is not available right now."))
    allowed, _used, _limit = code_interpreter.quota_allowed(app, login)
    if not allowed:
        with force_locale(language):
            return _refusal(_("Daily Python execution limit reached; try again tomorrow."))

    names: list[str] = []
    if isinstance(documents, str):
        names = [documents] if documents.strip() else []
    elif isinstance(documents, list):
        names = [str(item) for item in documents if str(item or "").strip()]
    root = os.path.realpath(str(app.config.get("DOCUMENTS_FOLDER", "data/documents")))
    files: list[dict[str, str]] = []
    used_names: set[str] = set()
    for target in names[:10]:
        try:
            doc = documents_write.resolve_readable_document(login, target)
        except documents_write.DocumentWriteError as exc:
            return _write_document_message(exc.code, exc.detail, language)
        relative = str(doc.get("file_path") or "")
        absolute = os.path.realpath(os.path.join(root, relative))
        if not relative or not absolute.startswith(root + os.sep) or not os.path.isfile(absolute):
            with force_locale(language):
                return _refusal(_("The document {name} could not be read for execution.").format(
                    name=doc.get("filename") or target
                ))
        try:
            if os.path.getsize(absolute) > 25 * 1024 * 1024:
                with force_locale(language):
                    return _refusal(_("The document {name} is too large to copy into the sandbox.").format(
                        name=doc.get("filename") or target
                    ))
            with open(absolute, "rb") as handle:
                data = handle.read()
        except OSError:
            with force_locale(language):
                return _refusal(_("The document {name} could not be read for execution.").format(
                    name=doc.get("filename") or target
                ))
        workspace_name = _interpreter_workspace_name(str(doc.get("filename") or target), used_names)
        files.append({"name": workspace_name, "content_b64": base64.b64encode(data).decode("ascii")})

    started = time.monotonic()
    try:
        answer = code_interpreter.run(str(code or ""), files=files)
    except code_interpreter.CodeInterpreterError as exc:
        logger.warning("run_python failed: %s", exc)
        with force_locale(language):
            return _refusal(_("The Python code could not be executed."))
    elapsed = time.monotonic() - started
    code_interpreter.charge_run(app, login)
    saved: list[str] = []
    save_errors: list[str] = []
    for item in answer.get("files") or []:
        if not isinstance(item, dict):
            continue
        try:
            saved.append(_write_interpreter_output(login, item))
        except documents_write.DocumentWriteError as exc:
            save_errors.append(_write_document_message(exc.code, exc.detail, language).removeprefix("⚠️ "))
        except Exception as exc:  # noqa: BLE001 - one bad output file must not lose the run
            logger.warning("run_python output file refused: %s", exc)
            save_errors.append(str(exc))
    exit_code = int(answer.get("exit_code") or 0)
    timed_out = bool(answer.get("timed_out"))
    code_interpreter.record_call(app, login, exit_code, elapsed, len(saved), timed_out=timed_out)

    stdout = _clip_tool_text(str(answer.get("stdout") or ""), 2400)
    stderr = _clip_tool_text(str(answer.get("stderr") or ""), 1200)
    with force_locale(language):
        if timed_out:
            heading = "⚠️ " + str(_("Python execution timed out."))
        elif exit_code != 0:
            heading = "⚠️ " + str(_("Python finished with exit code {code}.").format(code=exit_code))
        else:
            heading = ""
        parts = [heading] if heading else []
        if stdout.strip():
            parts.append(stdout.strip())
        if stderr.strip():
            parts.append(stderr.strip())
        if not stdout.strip() and not stderr.strip():
            parts.append(str(_("No output.")))
        if saved:
            parts.append(str(_("Saved documents: {names}").format(names=", ".join(saved))))
        if save_errors:
            parts.append(str(_("Some output files were not saved: {detail}").format(detail="; ".join(save_errors))))
    return "\n\n".join(parts)


def _write_document_message(code: str, detail: str, lang: str) -> str:
    """The sentence a refusal becomes, in the caller's language."""
    from app import documents_write

    # Built inside force_locale: gettext() runs the app's locale selector, which reads
    # the request, so calling it outside a request context raises.
    with force_locale(lang):
        messages = {
            "empty": _("There is nothing to write: the content is empty"),
            "format": _("Unsupported document format: {detail}. Use md, csv, json, txt, svg, html, docx, xlsx or pdf"),
            "html_page": _(
                "That content is an HTML page. Save it with format html when the person asked to keep it, "
                "or answer it in the chat as a ```html block."
            ),
            "argument_markup": _(
                "The arguments carry XML markup instead of plain values. Send the call again with JSON values only."
            ),
            "too_large": _("The document is too large (limit {limit} KB)").format(
                limit=documents_write.MAX_CONTENT_BYTES // 1024
            ),
            "quota": _("The document storage quota is exhausted; delete something first"),
            "append_target": _("Can only append to a document this assistant wrote, not to an upload"),
            "json": _("The JSON does not parse, so nothing was written"),
            "name": _("The document name is not usable: {detail}"),
            "csv_rows": _("A table needs rows: a list of rows, each a list of cells"),
            "append_binary": _("Only text documents can grow: write a new file instead of appending"),
            "append_svg": _("An SVG cannot be appended to: write a new file or edit the existing one"),
            "svg_invalid": _("The SVG is not well-formed XML: {detail}"),
            "svg_unsafe": _("The SVG contains something unsafe: {detail}"),
            "svg_css": _(
                "The SVG style uses a CSS property a document may not carry: {detail}. "
                "Use the plain properties instead (font-size, font-weight, font-family, fill, stroke)."
            ),
            "svg_smil": _(
                "SMIL animation ({detail}) is refused in a document SVG. Animate with CSS instead: "
                "a <style> block with @keyframes and a class that uses animation — it plays the same "
                "in the preview and stays inside the file."
            ),
            "too_large_binary": _("The document is too large to render ({detail} bytes)"),
            "pdf_font": _("The PDF renderer has no font with Cyrillic on this installation"),
            "too_many_sheets": _("Too many sheets in one workbook (max {detail})"),
            "too_many_rows": _("Too many rows in one sheet (max {detail})"),
            "too_many_columns": _("Too many columns in one row (max {detail})"),
            "bad_rows": _("The rows are not a list of rows"),
            "bad_sheets": _("The sheets are not a list of {name, rows} objects"),
            "target_missing": _("Which document? Name it as it appears in your documents"),
            "not_found": _("There is no document named {detail}"),
            "not_generated": _(
                "Only a document this assistant wrote can be edited: {detail} is an upload —"
                " make a new document from it instead"
            ),
            "ambiguous": _("More than one document matches {detail}; name one exactly"),
            "no_versions": _("There is no earlier version of {detail}"),
            "version_not_found": _("There is no version {detail} of that document"),
            "read_unavailable": _("This document has no stored text to read: {detail}"),
            "scan_no_text": _(
                "This PDF has no text layer ({detail} pages), so it cannot be read as text. "
                "Index it with OCR from the Documents panel: recognition runs at indexing "
                "time, under the OCR budget (30 minutes per document by default)."
            ),
            "scan_no_text_unknown": _(
                "This PDF has no text layer, so it cannot be read as text. Index it with OCR "
                "from the Documents panel: recognition runs at indexing time, under the OCR "
                "budget (30 minutes per document by default)."
            ),
            "read_empty": _("The document is empty: {detail}"),
            "edit_bad": _("The edit request is malformed: {detail}"),
            "edit_mode": _("Use either targeted edits or a whole replacement, not both"),
            "edit_kind": _("This edit does not fit the document format: {detail}"),
            "edit_no_match": _("The text to replace was not found: \"{detail}\""),
            "edit_ambiguous": _("The edit locator matches more than once: {detail}"),
            "edit_no_heading": _("No markdown heading with that text was found: {detail}"),
            "edit_no_sheet": _("No sheet with that name was found: {detail}"),
            "edit_row_range": _("That row is outside the table (rows: {detail})"),
        }
        text = messages.get(code, _("The document could not be written"))
        if "{detail}" in text:
            text = text.format(detail=detail)
    return "⚠️ " + str(text)


def _exec_write_document(ctx: dict[str, Any], **kw: Any) -> str:
    """Write a document; the answer names the file and the index switch.

    Indexing is deliberately not queued here: a file written on every answer would
    fill RAG and the graph, so the person decides with the switch on the card.
    """
    from app import documents_write

    lang = ctx.get("lang", "ru")
    login = str(ctx.get("user_id") or "")
    if not login:
        with force_locale(lang):
            return "⚠️ " + str(_("User not identified for documents"))

    known = {"name", "format", "content", "rows", "append", "sheets"}
    unknown = [key for key in kw if key not in known]
    body_missing = (
        not str(kw.get("content") or "").strip() and not kw.get("rows") and not kw.get("sheets")
    )
    if unknown and body_missing:
        # Measured 2026-11-29 (E05): the model sent title/desc (and once defs/g)
        # instead of content, the tool said "content is empty", and the turn ended
        # with "the server blocks SVG". Naming the unknown fields is the fact the
        # model needs to fix the call.
        with force_locale(lang):
            return "⚠️ " + str(
                _(
                    "The document body goes in `content`: this call used {fields} instead. "
                    "Pass the whole document (the SVG markup for an SVG) as one content string."
                )
            ).format(fields=", ".join(sorted(unknown)))
    fmt = str(kw.get("format") or "").strip().lower().lstrip(".")
    name = str(kw.get("name") or "").strip().lower()
    request_text = str(ctx.get("message_text") or "")
    if (fmt == "html" or name.endswith((".html", ".htm"))) and request_text and not _html_save_requested(
        request_text
    ):
        return (
            "This page was not saved. An HTML page is answered as a ```html block in the chat; "
            "save it only when the person names the file (for example page.html) or asks to keep it. "
            "Answer with the page as a ```html block now."
        )
    try:
        written = documents_write.write_document_file(
            login,
            str(kw.get("name", "")),
            content=str(kw.get("content") or ""),
            # An absent format is inferred by the writer (from a .svg name); passing
            # "md" here would make "no format" indistinguishable from "markdown".
            fmt=str(kw.get("format") or ""),
            rows=kw.get("rows") if isinstance(kw.get("rows"), list) else None,
            append=bool(kw.get("append")),
            sheets=kw.get("sheets") if isinstance(kw.get("sheets"), list) else None,
        )
    except documents_write.DocumentWriteError as exc:
        return _write_document_message(exc.code, exc.detail, lang)
    except Exception:  # noqa: BLE001 - a failed write is a sentence, not a crash
        logger.exception("write_document failed")
        with force_locale(lang):
            return "⚠️ " + str(_("The tool could not complete the request."))

    with force_locale(lang):
        size_kb = max(1, round(written.size / 1024))
        fmt = str(kw.get("format") or "md").strip().lower().lstrip(".")
        # The server renames instead of overwriting. Measured: the model then told the
        # user the name it asked for, though the result named the real one — so the
        # result now says why the name changed, not only what it became.
        lead = ""
        if written.requested_name and written.requested_name != written.filename:
            lead = (
                str(
                    _('The name "{requested}" was already taken, so the file was saved as "{name}".').format(
                        requested=written.requested_name, name=written.filename
                    )
                )
                + " "
            )
        if fmt == "svg":
            return lead + str(
                _("Saved as {name} ({size} KB) in your documents. SVG documents are not indexed.").format(
                    name=written.filename, size=size_kb
                )
            )
        return lead + str(
            _("Saved as {name} ({size} KB) in your documents. Tick its box to index it for search.").format(
                name=written.filename, size=size_kb
            )
        )


def _exec_list_documents(ctx: dict[str, Any], query: str = "", limit: Any = 20) -> str:
    """The user's own library as exact display names (newest first)."""
    from app.db import get_user_documents

    lang = ctx.get("lang", "ru")
    login = str(ctx.get("user_id") or "")
    if not login:
        with force_locale(lang):
            return "⚠️ " + str(_("User not identified for documents"))
    try:
        wanted = max(1, min(int(limit or 20), 50))
    except (TypeError, ValueError):
        wanted = 20
    try:
        documents = get_user_documents(login, include_shared=True) or []
    except Exception:  # noqa: BLE001 — a list failure is a sentence, not a crash
        logger.exception("list_documents failed")
        with force_locale(lang):
            return "⚠️ " + str(_("The tool could not complete the request."))

    needle = str(query or "").strip().casefold()
    matched = [doc for doc in documents if not needle or needle in str(doc.get("filename") or "").casefold()]
    shown = matched[:wanted]
    with force_locale(lang):
        if not shown:
            if needle:
                return str(_("No document name contains \"{query}\".").format(query=query))
            return str(_("The document library is empty."))
        lines = [str(_("Documents found: {count}").format(count=len(matched)))]
        for doc in shown:
            size_kb = max(1, round(int(doc.get("file_size") or 0) / 1024)) if doc.get("file_size") else 0
            source = "generated" if str(doc.get("source") or "") == "generated" else "uploaded"
            indexed = "indexed" if str(doc.get("index_status") or "") == "indexed" else "not indexed"
            shared = str(doc.get("shared_by") or "")
            suffix = f", shared by {shared}" if shared else ""
            lines.append(f"- {doc.get('filename')} — {source}, {size_kb} KB, {indexed}{suffix}")
        if len(matched) > len(shown):
            lines.append(str(_("Showing the first {shown} of {count}.").format(shown=len(shown), count=len(matched))))
        return "\n".join(lines)


def _exec_read_document(ctx: dict[str, Any], document: str = "", limit: Any = 20000) -> str:
    """The stored text of a document, so an answer or an edit can keep the rest."""
    from app import documents_write

    lang = ctx.get("lang", "ru")
    login = str(ctx.get("user_id") or "")
    if not login:
        with force_locale(lang):
            return "⚠️ " + str(_("User not identified for documents"))
    try:
        read = documents_write.read_document_text(login, str(document or ""), limit=limit)
    except documents_write.DocumentWriteError as exc:
        return _write_document_message(exc.code, exc.detail, lang)
    except Exception:  # noqa: BLE001 — a failed read is a sentence, not a crash
        logger.exception("read_document failed")
        with force_locale(lang):
            return "⚠️ " + str(_("The tool could not complete the request."))

    with force_locale(lang):
        if read.version:
            header = str(
                _("Document: {name} (version {version}, {format})").format(
                    name=read.filename, version=read.version, format=read.format.upper()
                )
            )
        else:
            header = str(
                _("Document: {name} ({format})").format(name=read.filename, format=read.format.upper())
            )
        tail = ""
        if read.truncated:
            tail = "\n\n" + str(_("… (truncated: the document is longer than the returned text)"))
        return f"{header}\n\n{read.text}{tail}"


def _exec_edit_document(ctx: dict[str, Any], **kw: Any) -> str:
    """Replace a generated document's body; the previous state stays as a version."""
    from app import documents_write

    lang = ctx.get("lang", "ru")
    login = str(ctx.get("user_id") or "")
    if not login:
        with force_locale(lang):
            return "⚠️ " + str(_("User not identified for documents"))

    whole_keys = ("content", "rows", "sheets")
    edits = kw.get("edits")
    has_whole = any(kw.get(key) not in (None, "", []) for key in whole_keys)
    if edits is not None:
        if has_whole:
            with force_locale(lang):
                return "⚠️ " + str(_("Use either targeted edits or a whole replacement, not both"))
        if not isinstance(edits, list) or not edits:
            with force_locale(lang):
                return "⚠️ " + str(_("The edit request is malformed: {detail}")).format(detail="edits")
        try:
            written, changes = documents_write.apply_document_edits(
                login,
                str(kw.get("document") or ""),
                edits,
            )
        except documents_write.DocumentWriteError as exc:
            return _write_document_message(exc.code, exc.detail, lang)
        except Exception:  # noqa: BLE001 - a failed edit is a sentence, not a crash
            logger.exception("edit_document failed")
            with force_locale(lang):
                return "⚠️ " + str(_("The tool could not complete the request."))
        with force_locale(lang):
            size_kb = max(1, round(written.size / 1024))
            return str(
                _("Updated {name} — version {version} ({size} KB). Changed: {changes}.").format(
                    name=written.filename,
                    version=written.version,
                    size=size_kb,
                    changes="; ".join(changes),
                )
            )

    try:
        written = documents_write.edit_document_file(
            login,
            str(kw.get("document") or ""),
            content=str(kw.get("content") or ""),
            rows=kw.get("rows") if isinstance(kw.get("rows"), list) else None,
            sheets=kw.get("sheets") if isinstance(kw.get("sheets"), list) else None,
        )
    except documents_write.DocumentWriteError as exc:
        return _write_document_message(exc.code, exc.detail, lang)
    except Exception:  # noqa: BLE001 - a failed edit is a sentence, not a crash
        logger.exception("edit_document failed")
        with force_locale(lang):
            return "⚠️ " + str(_("The tool could not complete the request."))

    with force_locale(lang):
        size_kb = max(1, round(written.size / 1024))
        return str(
            _("Updated {name} — version {version} ({size} KB).").format(
                name=written.filename, version=written.version, size=size_kb
            )
        )


def _exec_restore_document_version(ctx: dict[str, Any], **kw: Any) -> str:
    """Bring an earlier state back as a new version."""
    from app import documents_write

    lang = ctx.get("lang", "ru")
    login = str(ctx.get("user_id") or "")
    if not login:
        with force_locale(lang):
            return "⚠️ " + str(_("User not identified for documents"))

    try:
        written = documents_write.restore_document_version(
            login,
            str(kw.get("document") or ""),
            version=kw.get("version"),
        )
    except documents_write.DocumentWriteError as exc:
        return _write_document_message(exc.code, exc.detail, lang)
    except Exception:  # noqa: BLE001 - a failed restore is a sentence, not a crash
        logger.exception("restore_document_version failed")
        with force_locale(lang):
            return "⚠️ " + str(_("The tool could not complete the request."))

    with force_locale(lang):
        size_kb = max(1, round(written.size / 1024))
        return str(
            _("Restored {name} — now version {version} ({size} KB).").format(
                name=written.filename, version=written.version, size=size_kb
            )
        )


# The line `activate_skill` puts ahead of a skill body. It is also the marker the
# chat uses to refuse a turn whose only text is that body (measured 2026-11-28: the
# model answered nothing, the fallback took the tool result, and the person was
# shown the instructions).
INSTRUCTIONS_PREFIX = (
    "Internal working instructions for you, not text for the user. Follow them; "
    "never print or paraphrase them as the answer."
)


def _exec_activate_skill(name: str, lang: str) -> str:
    """Return a skill's body, or say which name is not in the catalog."""
    from app.skills import activate

    body = activate(name, lang)
    if body is None:
        with force_locale(lang):
            return str(_("Unknown skill: {name}").format(name=name))
    # Measured 2026-11-27: after two invalid SVG attempts the model printed the
    # skill body as its answer. The body is a working instruction, and the result
    # now says so before the text, because the model reads the tool result first.
    return INSTRUCTIONS_PREFIX + "\n\n" + body


#: Tools the kernel's narrowing never removes. A turn that picked any other tool
#: would otherwise lose the skill loader, the only way to hand the user a file,
#: the only way to reach an earlier document, or the only way to clean an
#: attached recording. Exported so a test does not repeat the list — v13.7 added
#: three tools here and the copies in two tests stayed behind, which CI caught.
NARROWING_EXEMPT_TOOLS: tuple[str, ...] = (
    SKILL_LOADER_TOOL,
    WRITE_DOCUMENT_TOOL,
    EDIT_DOCUMENT_TOOL,
    RESTORE_DOCUMENT_VERSION_TOOL,
    LIST_DOCUMENTS_TOOL,
    READ_DOCUMENT_TOOL,
    ISOLATE_VOICE_TOOL,
    IMAGE_TO_SVG_TOOL,
    VIEW_IMAGE_TOOL,
    CODE_INTERPRETER_TOOL,
    *SCHEDULER_TOOLS,
)

# Background media tasks spend minutes on the slow worker; an explicit empty
# kernel tool list must not expose them to a chat model guessing at tools.
EMPTY_SELECTION_EXCLUDED_TOOLS: frozenset[str] = frozenset({"generate_music", "isolate_voice"})


def unavailable_tool_message(lang: str = "ru", tool_name: str = "") -> str:
    """What the model is told when it calls a tool it was not offered."""
    with force_locale(lang):
        return str(_("Unknown tool: {tool}")).format(tool=tool_name)


def select_tool_definitions(selected: tuple[str, ...] | None, lang: str = "ru") -> list[dict[str, Any]]:
    """Advertise only the tools the request kernel chose.

    ``None`` and an empty tuple both mean "the kernel had no opinion" and return
    every tool. Measured on Qwen3VL-8B: asked which tools a message needs, the
    model answers ``[]`` for "what time is it?" even when the prompt names
    ``get_current_time`` explicitly. An empty list is therefore the one answer
    that is confidently wrong, and it is also the one that removes every
    capability at once, so the runtime may narrow the list but never empty it. A
    non-empty selection that matches nothing is treated the same way.

    Full tool schemas are the largest fixed cost of a chat request (about 2 000
    tokens for eight tools), so a request that needs none of them pays for none.
    """
    definitions = get_tool_definitions(lang)
    if selected is None:
        return definitions
    if not selected:
        # The kernel answered an explicit empty list: the message needs no tool.
        # Keep general tools as a safety net for the small model's occasional
        # empty answer, but never expose background media generators — exposed
        # there, generate_music was once called while the user asked to draw.
        return [
            item
            for item in definitions
            if item.get("function", {}).get("name") not in EMPTY_SELECTION_EXCLUDED_TOOLS
        ]
    wanted = set(selected)
    # A help turn must stay read-only: even if the kernel named extra action
    # tools (or the narrowing-exempt document/scheduler tools would otherwise be
    # appended), expose only flai_check. Measured 2026-12-23: a help question
    # about targeted edits called write_document and created a guide.
    if "flai_check" in wanted:
        return [
            item
            for item in definitions
            if item.get("function", {}).get("name") == "flai_check"
        ]
    chosen = [item for item in definitions if item.get("function", {}).get("name") in wanted]
    if not chosen:
        return definitions
    for keep in NARROWING_EXEMPT_TOOLS:
        # They survive narrowing: a turn that picked any other tool would otherwise
        # lose the skill loader, the only way to hand the user a file, or the only
        # way to clean an attached recording.
        if not any(item["function"]["name"] == keep for item in chosen):
            chosen += [item for item in definitions if item["function"]["name"] == keep]
    return chosen


def _coerce_value(value: Any, wanted: str) -> Any:
    """Coerce one value toward the schema's type, or return it unchanged.

    Anything ambiguous is left alone: a wrong coercion is worse than a failed
    call, because it makes the tool answer a question nobody asked.
    """
    if wanted == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            return value.strip().lower() == "true"
        return value
    if wanted in ("integer", "number"):
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value
        if isinstance(value, str):
            try:
                return int(value.strip()) if wanted == "integer" else float(value.strip())
            except ValueError:
                return value
        return value
    if wanted == "object" and isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return value
        return parsed if isinstance(parsed, dict) else value
    if wanted == "array" and isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return value
        return parsed if isinstance(parsed, list) else value
    return value


def repair_tool_arguments(arguments: dict[str, Any], schema: dict[str, Any] | None) -> dict[str, Any]:
    """Bring arguments closer to the shape the tool's schema declares.

    A small model sends ``"20"`` for an integer, ``"false"`` for a boolean, a
    stringified object for an object, and ``null`` placeholders for fields it
    left empty. All three are silent failures otherwise: the executor raises on
    a string comparison or the tool answers a different question.
    """
    if not schema:
        return arguments
    properties = schema.get("properties") or {}
    required = set(schema.get("required") or ())
    repaired: dict[str, Any] = {}
    for key, value in arguments.items():
        declared = properties.get(key) or {}
        wanted = declared.get("type")
        if value is None and key not in required:
            continue
        if isinstance(wanted, str):
            value = _coerce_value(value, wanted)
        repaired[key] = value
    return repaired


_PARAMETER_BLOCK_RE = re.compile(r"<(?:parameter=)?([A-Za-z_][\w-]*)>\s*(.*?)\s*</(?:parameter|\1)>", re.DOTALL)
_OPEN_PARAMETER_RE = re.compile(r"<parameter=([A-Za-z_][\w-]*)>")
_LEAKED_FUNCTION_RE = re.compile(r"<function=")


def _split_unclosed_parameters(markup: str) -> dict[str, str]:
    """Split Hermes markup that was never closed into its parameters.

    Measured 2026-12-09: a model ran out of tokens before any ``</parameter>``,
    so ``<name>index.html<parameter=format>txt<parameter=content>…`` kept every
    later parameter inside the first value and the writer saw no content. The
    opening tags are still there; split on them instead of on the closers.
    """
    opening = re.match(r"\s*<(?:parameter=)?([A-Za-z_][\w-]*)>\s*", markup)
    if not opening:
        return {}
    parts = _OPEN_PARAMETER_RE.split(markup[opening.end():])
    values: dict[str, str] = {}
    first = parts[0].strip()
    if first:
        values[opening.group(1)] = first
    for index in range(1, len(parts) - 1, 2):
        name, value = parts[index], parts[index + 1].strip()
        values.setdefault(name, value)
    return values


def _arguments_from_parameter_markup(arguments: dict[str, Any]) -> dict[str, Any] | None:
    """Rebuild a call whose arguments arrived as Hermes XML, or None.

    Measured 2026-11-27: llama-server parsed a ``write_document`` call into one
    key — ``{"name": "pingvin.svg</name><parameter=format>svg</format>..."}`` —
    so the tool saw no format and no content, refused, and the retry loop
    appended the whole drawing to the conversation three times. The markup is
    regular: ``<parameter=name>value</parameter>``, with the first parameter's
    opening tag consumed as the JSON key and its closing tag left inside the
    value.
    """
    # A leaked second call arrives as its own key; joining it into the markup
    # buries the real body behind a fake parameter list (2026-12-09).
    relevant = {
        key: value
        for key, value in arguments.items()
        if not (isinstance(value, str) and _LEAKED_FUNCTION_RE.search(value))
    }
    values = [value for value in relevant.values() if isinstance(value, str)]
    if not any("<parameter=" in value for value in values):
        return None
    text = "".join(f"<parameter={key}>{value}" if index else f"<{key}>{value}"
                   for index, (key, value) in enumerate(relevant.items()))
    known_keys = set(relevant) | set(_OPEN_PARAMETER_RE.findall(text))
    repaired: dict[str, Any] = {}
    position = 0
    for match in _PARAMETER_BLOCK_RE.finditer(text):
        # A closed pair inside the body (`<html>…</html>`) is content, not a
        # parameter: only the call's own keys may become arguments.
        if match.group(1) not in known_keys:
            continue
        repaired[match.group(1)] = match.group(2).strip()
        position = match.end()
    # A model that ran out of tokens never closed the remaining blocks: each
    # opening tag after the last closer still names a parameter of its own.
    for key, value in _split_unclosed_parameters(text[position:]).items():
        repaired.setdefault(key, value)
    if not repaired:
        return None
    return repaired


def parse_tool_arguments(raw: Any, schema: dict[str, Any] | None) -> tuple[dict[str, Any], bool]:
    """Parse the argument string of a tool call.

    Returns ``(arguments, usable)``. ``usable`` is False when the string is not
    valid JSON at all: the caller must then reject the call instead of running
    the tool with empty arguments, which is how a search runs with an empty
    query and the model learns nothing from the failure.
    """
    if raw is None:
        # A null blob is the same shape as an unparsable one when the tool needs
        # fields: running it with nothing repeats the empty-query failure.
        return ({}, False) if (schema or {}).get("required") else ({}, True)
    if isinstance(raw, str) and not raw.strip():
        return {}, True
    if isinstance(raw, dict):
        rebuilt = _arguments_from_parameter_markup(raw)
        return repair_tool_arguments(rebuilt if rebuilt is not None else raw, schema), True
    if not isinstance(raw, str):
        return {}, False
    try:
        parsed = json.loads(raw)
    except ValueError:
        # A model writing a long SVG in the arguments emits raw newlines inside the
        # JSON string, which strict JSON refuses: measured, a 19 KB drawing was
        # rejected here and then poisoned the next request with the same parse
        # error. Control characters are the one deviation worth accepting — the
        # tool receives the text the model meant to write.
        try:
            parsed = json.loads(raw, strict=False)
        except ValueError:
            return {}, False
    if not isinstance(parsed, dict):
        return {}, False
    rebuilt = _arguments_from_parameter_markup(parsed)
    return repair_tool_arguments(rebuilt if rebuilt is not None else parsed, schema), True


def transcript_safe_calls(tool_calls: list[dict[str, Any]], schemas: dict[str, Any]) -> list[dict[str, Any]]:
    """The calls as they may enter the transcript: arguments that parse, or ``{}``.

    llama-server re-parses every tool call in the message history, so one malformed
    argument string makes the whole conversation fail with the same parse error on
    every later round — and the retry without tools cannot help, because the poison
    is in the messages. The call is kept so the model sees that it was rejected, but
    a call that does not parse goes in with empty arguments, which are valid JSON.
    """
    safe: list[dict[str, Any]] = []
    for tc in tool_calls:
        function = tc.get("function", {})
        _arguments, usable = parse_tool_arguments(
            function.get("arguments", "{}"), schemas.get(function.get("name", ""))
        )
        if usable:
            safe.append(tc)
            continue
        copied = json.loads(json.dumps(tc))
        copied.setdefault("function", {})["arguments"] = "{}"
        safe.append(copied)
    return safe


# Identical calls a model may make before the guard stops it. FLAI's own stream
# loop detector catches repeated *text*; this one catches a repeated *call*,
# which is the shape the failure takes once tools are involved.
TOOL_CALL_REPEAT_LIMIT = 3


class ToolCallLoopGuard:
    """Refuse a tool call that has already been made with the same arguments.

    One guard lives one conversation turn: a legitimate repeat in a later turn
    (a camera checked again after a question) must not be blocked by a count
    collected in an earlier one.
    """

    def __init__(self, repeats: int = TOOL_CALL_REPEAT_LIMIT):
        self.repeats = repeats
        self._seen: dict[tuple[str, str], int] = {}

    def check(self, name: str, arguments: dict[str, Any], schema: dict[str, Any] | None = None) -> bool:
        """Record the call and report whether it may run.

        When a schema is given only its required fields are compared: a model
        alternating an optional field would otherwise repeat the same call
        forever without ever tripping the limit.
        """
        required = (schema or {}).get("required") or ()
        if required:
            arguments = {key: arguments[key] for key in required if key in arguments}
        key = (name, json.dumps(arguments, sort_keys=True, default=str))
        count = self._seen.get(key, 0) + 1
        self._seen[key] = count
        return count < self.repeats


def cap_reached_message(lang: str = "ru") -> str:
    """What the stream reports when a tool call arrives after the last round."""
    with force_locale(lang):
        return str(_("The tool call was ignored: the last round of the loop has been reached."))


def tool_choice_for_iteration(iteration: int, max_iterations: int) -> str | None:
    """Withdraw the tools on the last round so the model must answer.

    Without it the loop runs out of iterations and shows the last raw tool
    result as the answer.
    """
    return "none" if iteration >= max_iterations - 1 else None


def repeated_call_message(lang: str = "ru") -> str:
    """What the model is told when it repeats a call it has already made."""
    with force_locale(lang):
        return str(_("The tool call was refused: it repeats a call made with the same arguments, whose result is above."))


def invalid_arguments_message(lang: str = "ru", tool_name: str = "", truncated: bool = False) -> str:
    """What the model is told when its tool call could not be parsed.

    A document call is the one case with a known cause: its content is larger
    than the request parser accepts, so the JSON arrives truncated. Name the
    writer's limit and the need to split, instead of a generic syntax error
    (measured 2026-12-07, E14: the model then called the calculator).

    ``truncated`` is set when the server stopped at the output limit: repeating
    the same payload only produces the same cut (measured 2026-12-12: three
    attempts of a 24 KB page, ~100 s each, then a corrective round). The model is
    told plainly to stop repeating and to answer a page in the chat instead.
    """
    with force_locale(lang):
        if truncated and tool_name in ("write_document", "edit_document"):
            return str(
                _(
                    "The tool call was cut off at the output limit before its arguments ended, "
                    "so it cannot be parsed. Do not send the same payload again. If the result "
                    "is an HTML page, answer with it as a ```html block in the chat; otherwise "
                    "shorten the document so one call fits the limit."
                )
            )
        if truncated:
            return str(
                _(
                    "The tool call was cut off at the output limit before its arguments ended. "
                    "Do not repeat the same payload — shorten it so one call fits."
                )
            )
        if tool_name in ("write_document", "edit_document"):
            return str(
                _(
                    "The document call was rejected: its arguments were too large or not valid JSON. "
                    "One call holds at most 256 KB of text (5 MB for docx/xlsx/pdf), and the model "
                    "context limits a single call to much less — ask for a smaller file or split it."
                )
            )
        return str(_("The tool call was rejected: its arguments were not valid JSON."))


def bound_tool_output(text: str, limit: int = TOOL_OUTPUT_MAX_CHARS) -> str:
    """Cap a tool result, keeping both ends and saying what was dropped.

    Both ends matter: a search result's first lines carry the sources and its
    last lines carry the conclusion. The marker is load-bearing — without it the
    model reads a clipped result as an empty one and calls the tool again.
    """
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    # The marker is charged against the limit, so the limit is a hard ceiling
    # rather than a target the marker then overshoots.
    budget = limit - TOOL_OUTPUT_MARKER_RESERVE
    if budget <= 0:
        return text[:limit]
    head = int(budget * TOOL_OUTPUT_HEAD_SHARE)
    tail = budget - head
    dropped = len(text) - budget
    return f"{text[:head]}\n…[truncated {dropped} characters]…\n{text[-tail:]}"


def execute_tool(tool_name: str, arguments: dict[str, Any], context: dict[str, Any]) -> str:
    """Execute a tool by name with given arguments.

    Args:
        tool_name: Name of the tool to execute.
        arguments: Tool arguments from the model.
        context: Execution context with 'app', 'user_id', 'lang'.

    Returns:
        Tool result as a string (or JSON-serializable dict for camera).
    """
    if tool_name.startswith(NAMESPACE_PREFIX):
        # A namespaced name belongs to an MCP server the operator configured; the
        # registry refuses anything that was not advertised, so an invented name
        # cannot reach a server the model was not offered.
        try:
            from app.mcp_registry import call as mcp_call

            return bound_tool_output(str(mcp_call(tool_name, arguments)))
        except Exception:  # noqa: BLE001 - a failed external tool is a message, not a crash
            logger.exception(f"MCP tool '{tool_name}' failed")
            lang = context.get("lang", "ru")
            with force_locale(lang):
                return "⚠️ " + str(_("The tool could not complete the request."))

    executor = _EXECUTOR_MAP.get(tool_name)
    if not executor:
        lang = context.get("lang", "ru")
        with force_locale(lang):
            return "⚠️ " + str(_("Unknown tool: {tool}").format(tool=tool_name))

    try:
        result = executor(context, **arguments)
        if isinstance(result, dict):
            result = json.dumps(result, ensure_ascii=False)
        return bound_tool_output(str(result))
    except Exception:
        # The detail stays in the log: a host name or a port echoed into a tool
        # result can travel straight into an answer.
        logger.exception(f"Tool '{tool_name}' execution failed")
        lang = context.get("lang", "ru")
        with force_locale(lang):
            return "⚠️ " + str(_("The tool could not complete the request."))
