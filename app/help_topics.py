"""Static registry of the smart-help topics and their bilingual reference text.

The registry is deliberately plain data: one :class:`HelpTopic` per topic, in the
order the reference files use. The check implementations live in
``app.help_checks`` and are referenced by function name (``check_<id>``) so this
module stays importable without Flask, modules or a database.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from app.utils import N_

PROMPTS_ROOT = Path(__file__).resolve().parents[1] / "prompts"
REFERENCE_FILENAME = "help_topics.md"

_SECTION_RE = re.compile(r"^##\s+([A-Za-z0-9_]+)\s*$")


@dataclass(frozen=True)
class HelpTopic:
    id: str
    group: str
    title: str
    check: str
    task_types: tuple[str, ...] = ()


HELP_TOPICS: tuple[HelpTopic, ...] = (
    HelpTopic(
        id="web_search",
        group="search",
        title=N_("Web search"),
        check="check_web_search",
        task_types=("search", "no_search"),
    ),
    HelpTopic(
        id="page_reading",
        group="search",
        title=N_("Page reading and site crawling"),
        check="check_page_reading",
        task_types=("crawl_task",),
    ),
    HelpTopic(
        id="net_tools",
        group="search",
        title=N_("Network diagnostics"),
        check="check_net_tools",
    ),
    HelpTopic(
        id="documents_upload",
        group="documents",
        title=N_("Uploading documents"),
        check="check_documents_upload",
        task_types=(
            "index_document",
            "describe_document_image",
            "describe_document_pdf",
            "reindex_all_embeddings",
            "vision_task",
            "doc_chat",
        ),
    ),
    HelpTopic(
        id="document_search",
        group="documents",
        title=N_("Document search"),
        check="check_document_search",
        task_types=("rag", "api_embedding"),
    ),
    HelpTopic(
        id="document_ocr",
        group="documents",
        title=N_("Scanned PDF recognition"),
        check="check_document_ocr",
    ),
    HelpTopic(
        id="document_management",
        group="documents",
        title=N_("Document folders, sharing and versions"),
        check="check_document_management",
    ),
    HelpTopic(
        id="file_writing",
        group="documents",
        title=N_("Creating and editing documents"),
        check="check_file_writing",
        task_types=("write_document",),
    ),
    HelpTopic(
        id="deep_analysis",
        group="documents",
        title=N_("Deep analysis"),
        check="check_deep_analysis",
        task_types=("rlm_analysis",),
    ),
    HelpTopic(
        id="knowledge_graph",
        group="documents",
        title=N_("Knowledge graph"),
        check="check_knowledge_graph",
        task_types=("graph_extract_task",),
    ),
    HelpTopic(
        id="memory",
        group="documents",
        title=N_("Long-term memory"),
        check="check_memory",
        task_types=("fact_extraction_task", "fact_merge_task", "memory_extract_task"),
    ),
    HelpTopic(
        id="images",
        group="media",
        title=N_("Image generation and editing"),
        check="check_images",
        task_types=("image_gen", "image_edit", "api_image_edit"),
    ),
    HelpTopic(
        id="svg_trace",
        group="media",
        title=N_("Image to SVG"),
        check="check_svg_trace",
        task_types=("image_to_svg",),
    ),
    HelpTopic(
        id="video",
        group="media",
        title=N_("Video generation"),
        check="check_video",
        task_types=("video", "media_mux"),
    ),
    HelpTopic(
        id="video_understanding",
        group="media",
        title=N_("Understanding video clips"),
        check="check_video_understanding",
        task_types=("video_understand", "video_frames"),
    ),
    HelpTopic(
        id="music",
        group="media",
        title=N_("Music generation"),
        check="check_music",
        task_types=("music_gen",),
    ),
    HelpTopic(
        id="voice",
        group="media",
        title=N_("Voice: transcription, speech and isolation"),
        check="check_voice",
        task_types=("transcribe_audio", "tts", "voice_isolate", "stem_separate", "api_transcribe"),
    ),
    HelpTopic(
        id="camera",
        group="behaviour",
        title=N_("Cameras"),
        check="check_camera",
        task_types=("camera_task",),
    ),
    HelpTopic(
        id="tasks",
        group="behaviour",
        title=N_("Background tasks"),
        check="check_tasks",
        task_types=("service_run",),
    ),
    HelpTopic(
        id="scheduler",
        group="behaviour",
        title=N_("Reminders and scheduled actions"),
        check="check_scheduler",
        task_types=("scheduler_run",),
    ),
    HelpTopic(
        id="chat_interface",
        group="behaviour",
        title=N_("Chat interface and attachments"),
        check="check_chat_interface",
        task_types=("session_summary_task",),
    ),
    HelpTopic(
        id="api",
        group="integrations",
        title=N_("API access"),
        check="check_api",
    ),
    HelpTopic(
        id="skills",
        group="integrations",
        title=N_("Skills"),
        check="check_skills",
    ),
    HelpTopic(
        id="mcp",
        group="integrations",
        title=N_("MCP servers"),
        check="check_mcp",
    ),
    HelpTopic(
        id="models",
        group="administration",
        title=N_("AI models"),
        check="check_models",
        task_types=("reasoning_task", "reasoning"),
    ),
    HelpTopic(
        id="model_hub",
        group="administration",
        title=N_("Model Hub"),
        check="check_model_hub",
    ),
    HelpTopic(
        id="settings_monitoring",
        group="administration",
        title=N_("Settings and health monitoring"),
        check="check_settings_monitoring",
    ),
    HelpTopic(
        id="users_limits",
        group="administration",
        title=N_("User limits and permissions"),
        check="check_users_limits",
    ),
    HelpTopic(
        id="branding_backups",
        group="administration",
        title=N_("Branding and backups"),
        check="check_branding_backups",
    ),
    HelpTopic(
        id="installation",
        group="administration",
        title=N_("Installation and hardware"),
        check="check_installation",
    ),
    HelpTopic(
        id="performance",
        group="behaviour",
        title=N_("Why answers may be slow"),
        check="check_performance",
    ),
    HelpTopic(
        id="voice_dialog",
        group="media",
        title=N_("Voice dialog"),
        check="check_voice_dialog",
        task_types=("voice_dialog",),
    ),
    HelpTopic(
        id="code_interpreter",
        group="documents",
        title=N_("Code interpreter"),
        check="check_code_interpreter",
    ),
    HelpTopic(
        id="docling",
        group="documents",
        title=N_("Docling document parsing"),
        check="check_docling",
    ),
)

TOPIC_GROUP_TITLES: dict[str, str] = {
    "search": N_("Search"),
    "documents": N_("Documents"),
    "media": N_("Media"),
    "behaviour": N_("Behaviour"),
    "integrations": N_("Integrations"),
    "administration": N_("Administration"),
}

TASK_TYPE_TOPICS: dict[str, str] = {
    task_type: topic.id for topic in HELP_TOPICS for task_type in topic.task_types
}

_TOPICS_BY_ID: dict[str, HelpTopic] = {topic.id: topic for topic in HELP_TOPICS}


def get_topic(topic_id: str) -> HelpTopic | None:
    return _TOPICS_BY_ID.get(topic_id)


def topic_ids() -> tuple[str, ...]:
    return tuple(topic.id for topic in HELP_TOPICS)


def topic_for_task_type(task_type: str) -> str | None:
    return TASK_TYPE_TOPICS.get(task_type)


def parse_reference_file(path: Path) -> dict[str, str]:
    """Return ``{topic_id: body}`` for every ``## <id>`` heading in a file.

    Any other heading ends the current section without becoming one, so group
    headings and the document title stay structural. A missing or unreadable
    file yields an empty mapping; the order of the file is preserved.
    """
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return {}
    sections: dict[str, str] = {}
    current: str | None = None
    lines: list[str] = []

    def flush() -> None:
        nonlocal current, lines
        if current is not None:
            sections[current] = "\n".join(lines).strip()
        current = None
        lines = []

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            match = _SECTION_RE.match(stripped)
            flush()
            if match:
                current = match.group(1)
            continue
        if current is not None:
            lines.append(line)
    flush()
    return sections


def _lang_candidates(lang: str) -> Iterable[str]:
    requested = (lang or "en").strip() or "en"
    if requested == "en":
        yield "en"
        return
    yield requested
    yield "en"


def load_reference(topic_id: str, lang: str = "en", root: Path | None = None) -> str:
    """Load one topic's reference section, falling back to English.

    Returns an empty string for an unknown language or topic, an unreadable
    file or any other read problem — never raises.
    """
    if not topic_id or not isinstance(topic_id, str):
        return ""
    base = Path(root) if root is not None else PROMPTS_ROOT
    for candidate in _lang_candidates(lang):
        path = base / candidate / REFERENCE_FILENAME
        sections = parse_reference_file(path)
        if topic_id in sections:
            return sections[topic_id]
    return ""
