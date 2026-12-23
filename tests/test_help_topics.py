"""The smart-help topic registry and its bilingual reference files stay in sync."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.help_topics import (
    HELP_TOPICS,
    TASK_TYPE_TOPICS,
    TOPIC_GROUP_TITLES,
    get_topic,
    load_reference,
    parse_reference_file,
    topic_for_task_type,
    topic_ids,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parent.parent
REFERENCE_PATHS = {
    "en": ROOT / "prompts" / "en" / "help_topics.md",
    "ru": ROOT / "prompts" / "ru" / "help_topics.md",
}

EXPECTED_TOPICS = [
    ("web_search", "search"),
    ("page_reading", "search"),
    ("net_tools", "search"),
    ("documents_upload", "documents"),
    ("document_search", "documents"),
    ("document_ocr", "documents"),
    ("document_management", "documents"),
    ("file_writing", "documents"),
    ("deep_analysis", "documents"),
    ("knowledge_graph", "documents"),
    ("memory", "documents"),
    ("images", "media"),
    ("svg_trace", "media"),
    ("video", "media"),
    ("video_understanding", "media"),
    ("music", "media"),
    ("voice", "media"),
    ("camera", "behaviour"),
    ("tasks", "behaviour"),
    ("scheduler", "behaviour"),
    ("chat_interface", "behaviour"),
    ("api", "integrations"),
    ("skills", "integrations"),
    ("mcp", "integrations"),
    ("models", "administration"),
    ("model_hub", "administration"),
    ("settings_monitoring", "administration"),
    ("users_limits", "administration"),
    ("branding_backups", "administration"),
    ("installation", "administration"),
    ("performance", "behaviour"),
    ("voice_dialog", "media"),
    ("code_interpreter", "documents"),
    ("docling", "documents"),
]

REQUIRED_TASK_TYPE_TOPICS = {
    "search": "web_search",
    "no_search": "web_search",
    "crawl_task": "page_reading",
    "index_document": "documents_upload",
    "describe_document_image": "documents_upload",
    "describe_document_pdf": "documents_upload",
    "reindex_all_embeddings": "documents_upload",
    "rag": "document_search",
    "rlm_analysis": "deep_analysis",
    "image_gen": "images",
    "api_image_edit": "images",
    "image_to_svg": "svg_trace",
    "video": "video",
    "video_understand": "video_understanding",
    "video_frames": "video_understanding",
    "music_gen": "music",
    "transcribe_audio": "voice",
    "tts": "voice",
    "voice_isolate": "voice",
    "stem_separate": "voice",
    "camera_task": "camera",
    "reasoning_task": "models",
    "write_document": "file_writing",
    "scheduler_run": "scheduler",
    "service_run": "tasks",
    "voice_dialog": "voice_dialog",
}

ADMIN_TOPIC_IDS = [
    "models",
    "model_hub",
    "settings_monitoring",
    "users_limits",
    "branding_backups",
    "installation",
]

TOOL_TOPICS = {
    # Chat tools from app.tools.
    "get_current_time": "chat_interface",
    "calculator": "chat_interface",
    "time_calc": "chat_interface",
    "history_search": "chat_interface",
    "activate_skill": "skills",
    "isolate_voice": "voice",
    "separate_stems": "voice",
    "generate_music": "music",
    "web_search": "web_search",
    "read_page": "page_reading",
    "rag_search": "document_search",
    "camera_snapshot": "camera",
    "list_rooms": "camera",
    "schedule_reminder": "scheduler",
    "schedule_action": "scheduler",
    "start_task": "tasks",
    "write_document": "file_writing",
    "edit_document": "file_writing",
    "restore_document_version": "file_writing",
    "list_documents": "document_management",
    "read_document": "document_management",
    "image_to_svg": "svg_trace",
    "view_image": "images",
    "run_python": "code_interpreter",
    "flai_check": "chat_interface",
    "net_dns": "net_tools",
    "net_whois": "net_tools",
    "net_ping": "net_tools",
    "net_trace": "net_tools",
    "net_ports": "net_tools",
    "net_http": "net_tools",
    "net_speed": "net_tools",
    # Background-task capabilities from app.tool_registry.
    "llm": "models",
    "search": "web_search",
    "document": "file_writing",
    "chat_tool": "tasks",
    "research": "web_search",
    "rag": "document_search",
    "history": "chat_interface",
    "vision": "documents_upload",
    "camera": "camera",
    "crawl": "page_reading",
    "calculate": "chat_interface",
    "rlm": "deep_analysis",
    "continuity": "images",
    "image_gen": "images",
    "image_edit": "images",
    "video_gen": "video",
}


def test_registry_has_the_thirty_four_topics_in_spec_order():
    assert len(HELP_TOPICS) == 34
    assert [(topic.id, topic.group) for topic in HELP_TOPICS] == EXPECTED_TOPICS
    assert topic_ids() == tuple(topic_id for topic_id, _ in EXPECTED_TOPICS)
    assert set(TOPIC_GROUP_TITLES) == {
        "search",
        "documents",
        "media",
        "behaviour",
        "integrations",
        "administration",
    }
    for topic in HELP_TOPICS:
        assert topic.title
        assert topic.check == f"check_{topic.id}"
        assert topic.group in TOPIC_GROUP_TITLES
        assert get_topic(topic.id) is topic
    assert get_topic("no_such_topic") is None
    for task_type, topic_id in REQUIRED_TASK_TYPE_TOPICS.items():
        assert TASK_TYPE_TOPICS[task_type] == topic_id
        assert topic_for_task_type(task_type) == topic_id
    assert topic_for_task_type("no_such_task") is None


def test_both_languages_have_the_same_sections_in_same_order():
    expected = list(topic_ids())
    for lang, path in REFERENCE_PATHS.items():
        sections = parse_reference_file(path)
        assert list(sections) == expected, lang
        assert len(sections) == 34, lang


def test_chat_interface_reference_explains_message_buttons():
    sections = {lang: parse_reference_file(path) for lang, path in REFERENCE_PATHS.items()}
    for lang, controls in (
        ("en", ("🗣️", "📋", "🔄", "💾")),
        ("ru", ("🗣️", "📋", "🔄", "💾")),
    ):
        body = sections[lang]["chat_interface"]
        for control in controls:
            assert control in body, (lang, control)
    assert "✏️" not in sections["en"]["chat_interface"]
    assert "✏️" not in sections["ru"]["chat_interface"]
    assert "regenerate" in sections["en"]["chat_interface"].lower()
    assert "заново" in sections["ru"]["chat_interface"]
    for lang in ("en", "ru"):
        body = sections[lang]["chat_interface"]
        assert "➕" in body, lang
        assert "📁" not in body, lang
    assert "group" in sections["en"]["chat_interface"].lower()
    assert "групп" in sections["ru"]["chat_interface"].lower()


def test_every_section_is_non_empty_and_within_the_cap():
    for lang, path in REFERENCE_PATHS.items():
        sections = parse_reference_file(path)
        for topic_id in topic_ids():
            body = sections[topic_id].strip()
            assert body, f"{lang}/{topic_id} is empty"
            assert len(body) <= 1500, f"{lang}/{topic_id} is {len(body)} characters"


def test_admin_topics_never_name_admin_panel_paths():
    assert list(topic_ids()[24:30]) == ADMIN_TOPIC_IDS
    forbidden = ("Admin \u2192", "\u0410\u0434\u043c\u0438\u043d-\u043f\u0430\u043d\u0435\u043b\u044c \u2192")
    for lang, path in REFERENCE_PATHS.items():
        sections = parse_reference_file(path)
        for topic_id in ADMIN_TOPIC_IDS:
            body = sections[topic_id]
            for phrase in forbidden:
                assert phrase not in body, f"{lang}/{topic_id} names {phrase!r}"


def test_load_reference_falls_back_to_english_and_tolerates_missing_files(tmp_path):
    assert load_reference("web_search", "xx") == load_reference("web_search", "en")
    assert load_reference("web_search", "ru") == parse_reference_file(REFERENCE_PATHS["ru"])["web_search"]
    assert load_reference("does_not_exist", "en") == ""
    assert load_reference("", "en") == ""
    assert load_reference("web_search", "en", root=tmp_path) == ""

    english = tmp_path / "en"
    english.mkdir()
    (english / "help_topics.md").write_text(
        "# Reference\n\n### Group\n\n## web_search\nEnglish body.\n",
        encoding="utf-8",
    )
    assert load_reference("web_search", "ru", root=tmp_path) == "English body."
    assert load_reference("web_search", "zz", root=tmp_path) == "English body."
    assert load_reference("missing", "ru", root=tmp_path) == ""


def test_invalid_utf8_reference_file_yields_empty_string(tmp_path):
    broken = tmp_path / "en"
    broken.mkdir()
    (broken / "help_topics.md").write_bytes(b"\xff\xfe\x00\x00broken")
    assert parse_reference_file(broken / "help_topics.md") == {}
    assert load_reference("web_search", "en", root=tmp_path) == ""
    assert load_reference("web_search", "ru", root=tmp_path) == ""


def test_every_chat_tool_and_task_capability_is_covered(test_app):
    from app.tool_registry import TOOL_SPECS
    from app.tools import get_tool_definitions

    with test_app.app_context():
        tool_names = {
            item["function"]["name"]
            for item in get_tool_definitions("en")
            if not item["function"]["name"].startswith("mcp__")
        }
    capability_ids = {spec.id for spec in TOOL_SPECS}
    valid_topic_ids = set(topic_ids())

    assert tool_names <= set(TOOL_TOPICS), f"unmapped chat tools: {sorted(tool_names - set(TOOL_TOPICS))}"
    assert capability_ids <= set(TOOL_TOPICS), (
        f"unmapped task capabilities: {sorted(capability_ids - set(TOOL_TOPICS))}"
    )
    for name, topic_id in TOOL_TOPICS.items():
        assert topic_id in valid_topic_ids, f"{name} maps to unknown topic {topic_id}"


def test_chat_tools_and_task_capabilities_are_all_mapped_to_help_topics():
    from app.tool_registry import TOOL_SPECS
    from app.tools import _EXECUTOR_MAP

    missing_tools = sorted(set(_EXECUTOR_MAP) - set(TOOL_TOPICS))
    missing_capabilities = sorted({spec.id for spec in TOOL_SPECS} - set(TOOL_TOPICS))
    assert missing_tools == []
    assert missing_capabilities == []


def test_new_v143_help_topics_cover_their_user_visible_features():
    sections = {lang: parse_reference_file(path) for lang, path in REFERENCE_PATHS.items()}
    checks = {
        "en": {
            "file_writing": ("targeted edits", "Markdown heading", "row or cell"),
            "chat_interface": ("match bar", "voice dialog", "filter by group"),
            "document_search": ("Extracted text", "Source N", "new tab"),
            "voice_dialog": ("listen-on-pause", "Stop / Interrupt", "prelude"),
            "code_interpreter": ("run_python", "pandas", "audit"),
            "docling": ("Docling", "PDF", "DOCX"),
        },
        "ru": {
            "file_writing": ("точечная правка", "раздел Markdown", "строку/ячейку"),
            "chat_interface": ("панель перехода", "голосовой диалог", "фильтруйте по группам"),
            "document_search": ("Извлечённый текст", "Источник N", "новой вкладке"),
            "voice_dialog": ("слушать по паузе", "Остановить / Перебить", "прелюдию"),
            "code_interpreter": ("run_python", "pandas", "аудита"),
            "docling": ("Docling", "PDF", "DOCX"),
        },
    }
    for lang, expected in checks.items():
        for topic_id, phrases in expected.items():
            body = sections[lang][topic_id]
            for phrase in phrases:
                assert phrase.lower() in body.lower(), (lang, topic_id, phrase)
