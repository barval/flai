#!/usr/bin/env python3
"""Every user-facing feature must be wired into every place a person meets it.

The release gate checks each surface on its own: docs claims, dead paths, compose
profiles, deploy keys, the capability list. None of those answers the question that
actually went wrong in v13.6 — a feature was implemented and documented but nobody
had wired it into the router, so "compose a song" was answered as a video request,
and the README's full-stack example never named the profile.

This gate is deliberately a table, not a heuristic: a new feature adds one entry
naming every file and the exact string that must be there. Adding the entry is the
step that forces the author to walk the surfaces.

Exit codes:
    0  every feature is wired everywhere it claims
    1  at least one missing marker
    2  a file the table needs is missing
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]

# feature -> list of (file, marker)
FEATURES: dict[str, list[tuple[str, str]]] = {
    "kernel_eval_set": [
        ("tests/data/kernel_eval.jsonl", '"expected_intent"'),
        ("app/kernel_eval.py", "def _action("),
        ("app/cli.py", "--matrix"),
        ("docs/DEVELOPMENT.md", "kernel-eval --dataset"),
        ("docs/DEVELOPMENT-ru.md", "kernel-eval --dataset"),
    ],
    "image_to_svg": [
        ("modules/svg_trace.py", "def trace("),
        ("app/tools.py", "image_to_svg"),
        ("app/config.py", "SVG_TRACE_URL"),
        ("docker-compose.gpu.base.yml", "svg-trace"),
        ("docker-compose.cpu.yml", "svg-trace"),
        ("deploy.sh", "with-svg-trace"),
        ("deploy-ru.sh", "with-svg-trace"),
        ("README.md", "with-svg-trace"),
        ("README-ru.md", "with-svg-trace"),
        ("docs/SVG_TRACE.md", "SVG_TRACE_URL"),
        ("docs/SVG_TRACE-ru.md", "SVG_TRACE_URL"),
        ("prompts/en/skills.txt", "trace an attached picture"),
        ("prompts/ru/skills.txt", "перевожу приложенное изображение"),
        (".opencode/skills/deploying-flai/SKILL.md", "with-svg-trace"),
    ],
    "stem_separation": [
        ("services/stem-separator/app.py", "def separate("),
        ("modules/stems.py", "def separate("),
        ("app/tools.py", "separate_stems"),
        ("app/queue.py", "stem_separate"),
        ("app/config.py", "STEM_SEPARATION_URL"),
        ("docker-compose.gpu.base.yml", "stem-separator"),
        ("deploy.sh", "with-stems"),
        ("deploy-ru.sh", "with-stems"),
        ("README.md", "with-stems"),
        ("README-ru.md", "with-stems"),
        ("docs/VOICE.md", "STEM_SEPARATION_URL"),
        ("docs/VOICE-ru.md", "STEM_SEPARATION_URL"),
    ],
    "svg_allowlist": [
        ("app/svg_safety.py", "ALLOWED_ELEMENTS"),
        ("app/svg_safety.py", "ALLOWED_CSS_PROPERTIES"),
        ("docs/DOCUMENTS.md", "allowlist"),
        ("docs/DOCUMENTS-ru.md", "allowlist"),
    ],
    "music_takes": [
        ("app/music_takes.py", "def lyric_recall("),
        ("app/queue.py", "_music_take_recall"),
        ("app/settings_registry.py", "MUSIC_TAKES"),
        ("docs/MUSIC.md", "MUSIC_TAKES=2"),
        ("docs/MUSIC-ru.md", "MUSIC_TAKES=2"),
    ],
    "gpu_budget": [
        ("app/gpu_budget.py", "def check("),
        ("app/queue.py", "_gpu_budget_refusal"),
        ("app/settings_registry.py", "GPU_BUDGET_MINUTES_PER_DAY"),
        ("docs/VRAM_MANAGEMENT.md", "GPU_BUDGET_MINUTES_PER_DAY"),
        ("docs/VRAM_MANAGEMENT-ru.md", "GPU_BUDGET_MINUTES_PER_DAY"),
    ],
    "scheduler_webhook": [
        ("app/scheduler_webhook.py", "def notify("),
        ("app/scheduler.py", "scheduler_webhook"),
        ("app/settings_registry.py", "SCHEDULER_WEBHOOK_URL"),
        ("docs/SCHEDULER.md", "X-FLAI-Signature"),
        ("docs/SCHEDULER-ru.md", "X-FLAI-Signature"),
    ],
    "document_versions": [
        ("app/routes/documents.py", "/versions"),
        ("app/documents_diff.py", "def text_diff"),
        ("app/static/js/chat-documents.js", "openDocumentVersions"),
        ("docs/DOCUMENTS.md", "🕘"),
        ("docs/DOCUMENTS-ru.md", "🕘"),
    ],
    "music_seed": [
        ("modules/music.py", "def generation_body("),
        ("app/tools.py", '"seed"'),
        ("docs/MUSIC.md", "Reproducing a take"),
        ("docs/MUSIC-ru.md", "Воспроизведение дубля"),
    ],
    "voice_isolation_allowance": [
        ("app/tools.py", "voice_isolation_allowance"),
        ("app/settings_registry.py", "VOICE_ISOLATION_DAILY_MINUTES"),
        ("docs/VOICE.md", "Daily allowance"),
        ("docs/VOICE-ru.md", "Дневной лимит"),
    ],
    "voice_isolation": [
        # the tool exists, the model is told to call it, routing keeps the request in chat
        ("app/tools.py", '"isolate_voice"'),
        ("prompts/en/chat.template", "isolate_voice"),
        ("prompts/ru/chat.template", "isolate_voice"),
        ("prompts/en/kernel.template", "isolate_voice"),
        ("prompts/en/base_text.template", "[-VOICE-]"),
        ("prompts/ru/base_text.template", "[-VOICE-]"),
        # queue and configuration
        ("app/queue.py", '"voice_isolate"'),
        ("app/config.py", "VOICE_ISOLATION_URL"),
        ("docs/CONFIGURATION.md", "VOICE_ISOLATION_URL"),
        ("docs/CONFIGURATION-ru.md", "VOICE_ISOLATION_URL"),
        # deploy: no flag of its own, the voice profiles start it
        ("deploy.sh", "VOICE_ISOLATION_URL"),
        ("deploy-ru.sh", "VOICE_ISOLATION_URL"),
        (".opencode/skills/deploying-flai/SKILL.md", "VOICE_ISOLATION_URL"),
        ("docker-compose.gpu.base.yml", "voice-isolator"),
        ("docker-compose.cpu.yml", "voice-isolator"),
        # documentation: owner page, README row, architecture and FAQ, both languages
        ("docs/VOICE.md", "voice-isolator"),
        ("docs/VOICE-ru.md", "voice-isolator"),
        ("README.md", "[-VOICE-]"),
        ("README-ru.md", "[-VOICE-]"),
        ("docs/ARCHITECTURE.md", "voice-isolator"),
        ("docs/ARCHITECTURE-ru.md", "voice-isolator"),
        ("docs/FAQ.md", "voice-isolator"),
        ("docs/FAQ-ru.md", "voice-isolator"),
        ("prompts/en/skills.txt", "isolate a voice"),
        ("prompts/ru/skills.txt", "выделяю голос"),
    ],
    "music": [
        # the tool exists and the model is told to call it
        ("app/tools.py", '"generate_music"'),
        ("prompts/en/chat.template", "generate_music"),
        ("prompts/ru/chat.template", "generate_music"),
        # routing knows it is not video/image
        ("prompts/en/base_text.template", "generate_music"),
        ("prompts/ru/base_text.template", "generate_music"),
        ("prompts/en/base_text.template", "[-MUSIC-]"),
        ("prompts/ru/base_text.template", "[-MUSIC-]"),
        ("prompts/en/kernel.template", "generate_music"),
        # queue and configuration
        ("app/queue.py", '"music_gen"'),
        ("app/config.py", "MUSIC_URL"),
        ("docs/CONFIGURATION.md", "MUSIC_URL"),
        ("docs/CONFIGURATION-ru.md", "MUSIC_URL"),
        # deploy: script, profiles, agent skill
        ("deploy.sh", "--with-music"),
        ("deploy-ru.sh", "--with-music"),
        (".opencode/skills/deploying-flai/SKILL.md", "--with-music"),
        ("docker-compose.gpu.base.yml", "with-music"),
        ("docker-compose.cpu.yml", "with-music"),
        # README: what's new, requirements, quick start, full stack
        ("README.md", "with-music"),
        ("README.md", "--with-music"),
        ("README.md", "--profile with-music"),
        ("README-ru.md", "with-music"),
        ("README-ru.md", "--with-music"),
        ("README-ru.md", "--profile with-music"),
        ("README.md", "**Music and songs**"),
        ("README-ru.md", "**Музыка и песни**"),
        # its own documentation, both languages
        ("docs/MUSIC.md", "with-music"),
        ("docs/MUSIC-ru.md", "with-music"),
        # architecture and FAQ enumerate the profiles; the capability list names the tool
        ("docs/ARCHITECTURE.md", "with-music"),
        ("docs/ARCHITECTURE-ru.md", "with-music"),
        ("docs/FAQ.md", "with-music"),
        ("docs/FAQ-ru.md", "with-music"),
        ("prompts/en/skills.txt", "compose music"),
        ("prompts/ru/skills.txt", "сочиняю музыку"),
    ],
    "video_soundtrack": [
        # the queue owns the mux route, and the request decides which one applies
        ("app/queue.py", "def _process_media_mux_task"),
        ("app/queue.py", "_requeue_media_mux_task"),
        ("app/queue.py", "def _text_asks_for_media"),
        ("app/media_probe.py", "def has_video_stream"),
        # limits are settings, not constants
        ("app/config.py", "MAX_SOUNDTRACK_SIZE_MB"),
        ("app/config.py", "MEDIA_STILL_MAX_SECONDS"),
        ("app/settings_registry.py", "MEDIA_MUX_TIMEOUT_S"),
        (".env.example", "MAX_SOUNDTRACK_SIZE_MB"),
        ("docs/CONFIGURATION.md", "MAX_SOUNDTRACK_SIZE_MB"),
        ("docs/CONFIGURATION-ru.md", "MAX_SOUNDTRACK_SIZE_MB"),
        # its own documentation, both languages
        ("docs/VIDEO.md", "An attached audio file"),
        ("docs/VIDEO-ru.md", "Приложенный аудио-файл"),
    ],
    "deploy_down": [
        ("deploy.sh", "--remove-orphans"),
        ("deploy-ru.sh", "--remove-orphans"),
        ("tests/test_deploy_down.py", "def test_"),
        (".opencode/skills/deploying-flai/SKILL.md", "--down"),
        ("README.md", "./deploy.sh --down"),
        ("README-ru.md", "./deploy-ru.sh --down"),
    ],
    "memory_postgres": [
        ("app/memory_store.py", "class MemoryRepository"),
        ("app/memory_embed.py", "class MemoryEmbedder"),
        ("app/config.py", "MEMORY_EMBED_URL"),
        ("app/database.py", "CREATE TABLE IF NOT EXISTS memory_entries"),
        ("modules/slm.py", "MemoryRepository"),
        ("docker-compose.gpu.base.yml", "memory-embed"),
        ("docker-compose.cpu.yml", "memory-embed"),
        ("deploy.sh", "--with-slm"),
        ("deploy-ru.sh", "--with-slm"),
        ("README.md", "Long-term memory"),
        ("README-ru.md", "Долговременная память"),
        ("docs/MEMORY.md", "SLM_ADAPTIVE_FLOOR"),
        ("docs/MEMORY-ru.md", "SLM_ADAPTIVE_FLOOR"),
        ("docs/ARCHITECTURE.md", "memory_entries"),
        ("docs/ARCHITECTURE-ru.md", "memory_entries"),
        (".opencode/skills/deploying-flai/SKILL.md", "memory_embed"),
        ("tests/test_memory_store.py", "adaptive_cutoff"),
        ("tests/test_slm_module.py", "SlmModule"),
    ],
    "svg_answer_inline": [
        ("app/queue.py", "SvgBlockFilter"),
        ("app/static/js/chat-svg.js", "function svgDataUri"),
        ("app/templates/chat.html", "chat-svg.js"),
        ("docs/DOCUMENTS.md", "shows it as a picture"),
        ("docs/DOCUMENTS-ru.md", "показывает его картинкой"),
        ("docs/SKILLS.md", "svg-graphics"),
    ],
    "read_upload": [
        ("app/documents_write.py", "def _uploaded_text"),
        ("app/tools.py", "def _exec_read_document"),
        ("docs/DOCUMENTS.md", "of an upload from its indexed chunks"),
        ("docs/DOCUMENTS-ru.md", "у загрузки — из проиндексированных фрагментов"),
        ("prompts/en/skills.txt", "read its text so only the requested part changes"),
        ("prompts/ru/skills.txt", "читаю его текст, чтобы изменить только нужную часть"),
    ],
    "rag_citations": [
        ("app/utils.py", "def format_rag_context"),
        ("app/queue.py", "format_rag_context("),
        ("prompts/en/rag.template", "Citations:"),
        ("prompts/ru/rag.template", "Ссылки на источники:"),
        ("app/static/js/chat-messages.js", "searchParams.has('chunk')"),
        ("docs/DOCUMENTS.md", "RAG answers cite their sources"),
        ("docs/DOCUMENTS-ru.md", "Ответы RAG цитируют источники"),
        ("README.md", "RAG answers cite their sources"),
        ("README-ru.md", "Ответы RAG цитируют источники"),
        ("tests/test_rag_citations.py", "def test_"),
    ],
    "session_search_groups": [
        ("app/database.py", "CREATE TABLE IF NOT EXISTS session_groups"),
        ("app/db.py", "def set_session_pinned"),
        ("app/routes/sessions.py", "/session-groups"),
        ("app/templates/chat.html", "session-search-input"),
        ("app/static/js/chat-sessions.js", "runSessionSearch"),
        ("docs/DOCUMENTS.md", "Instant session search"),
        ("docs/DOCUMENTS-ru.md", "Мгновенный поиск по сессиям"),
        ("docs/ARCHITECTURE.md", "Sessions panel"),
        ("docs/ARCHITECTURE-ru.md", "Панель сессий"),
        ("tests/test_session_search.py", "def test_"),
    ],
    "pwa_notifications": [
        ("app/static/manifest.webmanifest", "standalone"),
        ("app/static/sw.js", "showNotification"),
        ("app/static/js/pwa.js", "navigator.serviceWorker.register"),
        ("app/__init__.py", '"/manifest.webmanifest"'),
        ("app/templates/base.html", "enable-notifications-button"),
        ("docs/ARCHITECTURE.md", "Installable PWA and notifications"),
        ("docs/ARCHITECTURE-ru.md", "Устанавливаемое PWA и уведомления"),
        ("README.md", "Installable PWA and notifications"),
        ("README-ru.md", "Устанавливаемое PWA и уведомления"),
        ("tests/test_pwa.py", "def test_"),
    ],
    "observability_pack": [
        ("monitoring/grafana/flai-dashboard.json", "flai_queue_length"),
        ("monitoring/prometheus/flai-alerts.yml", "FlaiFileDescriptorsHigh"),
        ("docs/MONITORING.md", "monitoring/grafana/flai-dashboard.json"),
        ("docs/MONITORING-ru.md", "monitoring/grafana/flai-dashboard.json"),
        ("tests/test_monitoring_pack.py", "def test_"),
    ],
    "update_check_rollback": [
        ("app/update_check.py", "def check_for_update"),
        ("app/routes/admin.py", "/api/update-check"),
        ("app/templates/admin.html", "check-updates-button"),
        ("app/static/js/admin-update.js", "/admin/api/update-check"),
        ("deploy.sh", "--rollback)"),
        ("deploy-ru.sh", "--rollback)"),
        ("docs/ARCHITECTURE.md", "Admin update check"),
        ("docs/ARCHITECTURE-ru.md", "Проверка обновлений в админке"),
        ("README.md", "--rollback"),
        ("README-ru.md", "--rollback"),
        (".opencode/skills/deploying-flai/SKILL.md", "--rollback"),
        ("tests/test_admin_update_check.py", "def test_"),
        ("tests/test_deploy_rollback.py", "def test_"),
    ],
    "message_branching": [
        ("app/database.py", "ADD COLUMN parent_id INTEGER"),
        ("app/db.py", "def resolve_branch_leaf"),
        ("app/db.py", "def _plan_branch_switch"),
        ("app/routes/messages.py", "/messages/<int:message_id>/regenerate"),
        ("app/routes/messages.py", "message_has_children"),
        ("app/routes/sessions.py", "/branch"),
        ("app/static/js/chat-branches.js", "function regenerateMessage"),
        ("app/templates/chat.html", "chat-branches.js"),
        ("docs/ARCHITECTURE.md", "re-parented"),
        ("docs/ARCHITECTURE-ru.md", "переносится под"),
        ("README.md", "later messages stay visible"),
        ("README-ru.md", "не теряя следующие сообщения"),
        ("tests/test_message_branching.py", "def test_"),
    ],
    "answer_text_hygiene": [
        ("app/text_hygiene.py", "def sanitize_foreign_script_insertions"),
        ("app/queue.py", "sanitize_foreign_script_insertions"),
        ("prompts/en/chat.template", "Never insert words or characters from another language"),
        ("prompts/ru/chat.template", "Никогда не вставляй в ответ слова или символы другого языка"),
        ("docs/ARCHITECTURE.md", "Answer text hygiene"),
        ("docs/ARCHITECTURE-ru.md", "Языковая гигиена ответов"),
        ("README.md", "Answer language hygiene"),
        ("README-ru.md", "Языковая гигиена ответов"),
        ("tests/test_text_hygiene.py", "def test_"),
    ],
    "memory_context_gate": [
        ("modules/base.py", "if not skip_slm"),
        ("prompts/en/chat.template", "Personal facts about the user in the context are background"),
        ("prompts/ru/chat.template", "Личные факты о пользователе в контексте"),
        ("docs/ARCHITECTURE.md", "`skip_slm` is false"),
        ("docs/ARCHITECTURE-ru.md", "`skip_slm` равен false"),
        ("tests/test_context_assembly.py", "skip_slm"),
    ],
    "help_message_controls": [
        ("skills/flai-help/SKILL.md", "chat_interface"),
        ("skills/flai-help/SKILL.ru.md", "chat_interface"),
        ("prompts/en/help_topics.md", "create groups with ➕"),
        ("prompts/ru/help_topics.md", "группы кнопкой ➕"),
        ("docs/HELP.md", "message actions"),
        ("docs/HELP-ru.md", "действия с сообщениями"),
        ("tests/test_help_topics.py", "test_chat_interface_reference_explains_message_buttons"),
    ],
    "session_group_button": [
        ("app/templates/chat.html", 'id="new-session-group-button"'),
        ("app/templates/chat.html", 'aria-label="{{ _(\'New group\') }}"'),
        ("app/templates/chat.html", ">➕</button>"),
        ("docs/ARCHITECTURE.md", "session_groups"),
        ("docs/ARCHITECTURE-ru.md", "session_groups"),
        ("README.md", "groups and pinning"),
        ("README-ru.md", "группы и закрепление"),
        ("tests/test_session_search.py", "test_new_group_button_moved_to_the_end_of_the_group_filter"),
    ],
    "web_push": [
        ("app/web_push.py", "def send_push("),
        ("app/database.py", "CREATE TABLE IF NOT EXISTS push_subscriptions"),
        ("app/routes/api_keys.py", "/push/subscribe"),
        ("app/scheduler.py", "web_push.notify("),
        ("app/tasks/events.py", "def _notify_task_finished"),
        ("app/static/sw.js", "clients.matchAll"),
        ("app/static/js/pwa.js", "pushManager.subscribe"),
        ("app/templates/base.html", "enable-push-button"),
        ("docs/ARCHITECTURE.md", "Optional background Web Push"),
        ("docs/ARCHITECTURE-ru.md", "фоновый Web Push"),
        ("README.md", "optional background Web Push"),
        ("README-ru.md", "необязательный фоновый Web Push"),
        ("tests/test_web_push.py", "def test_"),
    ],
    "metrics_detail": [
        ("app/metrics_store.py", "def render_prometheus"),
        ("app/queue.py", "metrics_store.stage_transition"),
        ("app/__init__.py", "metrics_store.render_prometheus()"),
        ("monitoring/grafana/flai-dashboard.json", "flai_stage_duration_seconds_bucket"),
        ("monitoring/prometheus/flai-alerts.yml", "FlaiGpuLockWaitHigh"),
        ("docs/MONITORING.md", "flai_stage_duration_seconds"),
        ("docs/MONITORING-ru.md", "flai_stage_duration_seconds"),
        ("tests/test_metrics_detail.py", "def test_"),
    ],
    "targeted_document_edits": [
        ("app/documents_write.py", "def apply_targeted_edits"),
        ("app/tools.py", '"edits": {'),
        ("docs/DOCUMENTS.md", "targeted `edits`"),
        ("docs/DOCUMENTS-ru.md", "точечный список `edits`"),
        ("README.md", "Targeted edits inside a document"),
        ("README-ru.md", "Точечные правки внутри документа"),
        ("prompts/en/skills.txt", "targeted edits of one section"),
        ("prompts/ru/skills.txt", "точечную правку одного раздела"),
        ("tests/test_document_targeted_edits.py", "def test_"),
        ("prompts/en/help_topics.md", "targeted edits"),
        ("prompts/ru/help_topics.md", "точечная правка"),
        ("docs/HELP.md", "`file_writing`"),
        ("docs/HELP-ru.md", "`file_writing`"),
        (".opencode/skills/mega-test/cases.md", "N07"),
    ],
    "docling_extraction": [
        ("services/docling/app.py", "def convert_bytes("),
        ("app/docling_client.py", "def convert_document("),
        ("app/utils.py", "from app.docling_client import convert_document"),
        ("app/config.py", "DOCLING_URL"),
        ("docker-compose.gpu.base.yml", "flai-docling"),
        ("docker-compose.cpu.yml", "flai-docling"),
        ("deploy.sh", "--with-docling"),
        ("deploy-ru.sh", "--with-docling"),
        (".opencode/skills/deploying-flai/SKILL.md", "--with-docling"),
        ("README.md", "--with-docling"),
        ("README-ru.md", "--with-docling"),
        ("docs/DOCUMENTS.md", "Docling"),
        ("docs/DOCUMENTS-ru.md", "Docling"),
        ("docs/CONFIGURATION.md", "DOCLING_URL"),
        ("docs/CONFIGURATION-ru.md", "DOCLING_URL"),
        ("docs/ARCHITECTURE.md", "services/docling"),
        ("docs/ARCHITECTURE-ru.md", "services/docling"),
        ("docs/FAQ.md", "with-docling"),
        ("docs/FAQ-ru.md", "with-docling"),
        ("docs/DEVELOPMENT.md", "test_docling_client.py"),
        ("docs/DEVELOPMENT-ru.md", "test_docling_client.py"),
        ("tests/test_docling_client.py", "def test_"),
        ("app/help_topics.py", 'id="docling"'),
        ("app/help_checks.py", "def check_docling"),
        ("prompts/en/help_topics.md", "## docling"),
        ("prompts/ru/help_topics.md", "## docling"),
        ("docs/HELP.md", "`docling`"),
        ("docs/HELP-ru.md", "`docling`"),
        (".opencode/skills/mega-test/cases.md", "N12"),
    ],
    "code_interpreter_chat": [
        ("services/code-interpreter/app.py", "def execute("),
        ("app/code_interpreter.py", "def run("),
        ("app/tools.py", "CODE_INTERPRETER_TOOL"),
        ("app/config.py", "CODE_INTERPRETER_URL"),
        ("app/settings_registry.py", "CODE_INTERPRETER_ENABLED"),
        (".env.example", "CODE_INTERPRETER_MEMORY_MB"),
        ("docker-compose.gpu.base.yml", "flai-code-interpreter"),
        ("docker-compose.cpu.yml", "flai-code-interpreter"),
        ("deploy.sh", "--with-code-interpreter"),
        ("deploy-ru.sh", "--with-code-interpreter"),
        (".opencode/skills/deploying-flai/SKILL.md", "--with-code-interpreter"),
        ("README.md", "--with-code-interpreter"),
        ("README-ru.md", "--with-code-interpreter"),
        ("docs/CODE_INTERPRETER.md", "with-code-interpreter"),
        ("docs/CODE_INTERPRETER-ru.md", "with-code-interpreter"),
        ("docs/CONFIGURATION.md", "CODE_INTERPRETER_URL"),
        ("docs/CONFIGURATION-ru.md", "CODE_INTERPRETER_URL"),
        ("docs/ARCHITECTURE.md", "services/code-interpreter"),
        ("docs/ARCHITECTURE-ru.md", "services/code-interpreter"),
        ("docs/FAQ.md", "with-code-interpreter"),
        ("docs/FAQ-ru.md", "with-code-interpreter"),
        ("docs/DEVELOPMENT.md", "test_code_interpreter.py"),
        ("docs/DEVELOPMENT-ru.md", "test_code_interpreter.py"),
        ("tests/test_code_interpreter.py", "def test_"),
        ("prompts/en/skills.txt", "I run Python"),
        ("prompts/ru/skills.txt", "Выполняю код на Python"),
        ("app/help_topics.py", 'id="code_interpreter"'),
        ("app/help_checks.py", "def check_code_interpreter"),
        ("prompts/en/help_topics.md", "## code_interpreter"),
        ("prompts/ru/help_topics.md", "## code_interpreter"),
        ("docs/HELP.md", "`code_interpreter`"),
        ("docs/HELP-ru.md", "`code_interpreter`"),
        (".opencode/skills/mega-test/cases.md", "N11"),
    ],
    "voice_dialog": [
        ("app/routes/voice.py", "/dialog/turn"),
        ("app/queue.py", "_process_voice_dialog_task"),
        ("app/voice_triage.py", "voice_triage_combined"),
        ("app/voice_help.py", "def voice_help_answer"),
        ("prompts/en/voice_triage_combined.template", "flai_help"),
        ("prompts/ru/voice_triage_combined.template", "flai_help"),
        ("prompts/en/voice_preludes_by_style.json", "long_handoff"),
        ("prompts/ru/voice_preludes_by_style.json", "long_handoff"),
        ("app/static/js/chat-voice-dialog.js", "startVadListening"),
        ("app/templates/chat.html", "voice-dialog-panel"),
        ("app/config.py", "VOICE_DIALOG_ENABLED"),
        (".env.example", "VOICE_DIALOG_ENABLED"),
        ("docs/CONFIGURATION.md", "VOICE_DIALOG_MAX_SECONDS"),
        ("docs/CONFIGURATION-ru.md", "VOICE_DIALOG_MAX_SECONDS"),
        ("docs/VOICE.md", "voice_triage_combined.template"),
        ("docs/VOICE-ru.md", "voice_triage_combined.template"),
        ("docs/ARCHITECTURE.md", "Voice dialog (v14.3)"),
        ("docs/ARCHITECTURE-ru.md", "Голосовой диалог (v14.3)"),
        ("README.md", "Voice dialog"),
        ("README-ru.md", "Голосовой диалог"),
        ("docs/DEVELOPMENT.md", "test_voice_dialog.py"),
        ("docs/DEVELOPMENT-ru.md", "test_voice_dialog.py"),
        ("tests/test_voice_dialog.py", "def test_"),
        ("bench/voice_triage.py", "def "),
        ("app/help_topics.py", 'id="voice_dialog"'),
        ("app/help_checks.py", "def check_voice_dialog"),
        ("prompts/en/help_topics.md", "## voice_dialog"),
        ("prompts/ru/help_topics.md", "## voice_dialog"),
        ("docs/HELP.md", "`voice_dialog`"),
        ("docs/HELP-ru.md", "`voice_dialog`"),
        (".opencode/skills/mega-test/cases.md", "N08"),
    ],
    "session_images": [
        ("app/session_images.py", "def list_session_images"),
        ("app/tools.py", '"view_image"'),
        ("prompts/en/view_image.template", "{user_query}"),
        ("prompts/ru/view_image.template", "{user_query}"),
        ("docs/ARCHITECTURE.md", "list_session_images"),
        ("docs/ARCHITECTURE-ru.md", "list_session_images"),
        ("README.md", "Follow-up questions about images"),
        ("README-ru.md", "Вопросы об изображениях из разговора"),
        ("docs/DEVELOPMENT.md", "test_session_images.py"),
        ("docs/DEVELOPMENT-ru.md", "test_session_images.py"),
        ("tests/test_session_images.py", "def test_"),
        ("prompts/en/help_topics.md", "follow-up questions"),
        ("prompts/ru/help_topics.md", "уточняющие вопросы"),
        (".opencode/skills/mega-test/cases.md", "follow-up"),
    ],
    "citation_link_ui": [
        ("app/static/js/chat-utils.js", "makeCitationLinksClickable"),
        ("app/static/js/chat-utils.js", "makeLinksOpenInNewTab"),
        ("app/static/js/chat-export.js", "unwrapUnreachableLinks"),
        ("app/templates/chat.html", "rag_source_link"),
        ("docs/DOCUMENTS.md", "Source N"),
        ("docs/DOCUMENTS-ru.md", "Источник N"),
        ("README.md", "Citation fragment links"),
        ("README-ru.md", "Ссылки на цитаты"),
        ("tests/test_links_new_tab_ui.py", "def test_"),
        ("prompts/en/help_topics.md", "source n"),
        ("prompts/ru/help_topics.md", "источник n"),
        (".opencode/skills/mega-test/cases.md", "N10"),
    ],
}

#: Features that are internal guards/evaluation/engineering helpers and have no
#: user-facing help topic of their own. Every other feature must appear in
#: HELP_COVERAGE, and every new entry must either add a marker pair or be listed
#: here with a reason -- the gate fails with HELP UNCLASSIFIED otherwise.
INTERNAL_FEATURES: frozenset[str] = frozenset({
    "kernel_eval_set",       # evaluation dataset and CLI, not a chat feature
    "svg_allowlist",         # SVG safety guard
    "music_takes",           # take-recall internal measurement
    "deploy_down",           # deployment script option, covered by deploying-flai
    "observability_pack",    # monitoring files for the operator
    "update_check_rollback", # admin update check / rollback procedure
    "answer_text_hygiene",   # internal guard on saved answers
    "metrics_detail",        # metrics histograms for monitoring
    "music_seed",            # reproducibility metadata for generated songs
})

#: feature -> (English marker in prompts/en/help_topics.md,
#:             Russian marker in prompts/ru/help_topics.md)
HELP_COVERAGE: dict[str, tuple[str, str]] = {
    "image_to_svg": ("SVG", "SVG"),
    "stem_separation": ("stem separation", "разделение стемов"),
    "gpu_budget": ("GPU", "GPU"),
    "scheduler_webhook": ("webhook", "webhook"),
    "document_versions": ("versions", "верси"),
    "voice_isolation_allowance": ("daily", "дневн"),
    "voice_isolation": ("isolat", "изоляц"),
    "music": ("music", "музык"),
    "video_soundtrack": ("video", "видео"),
    "memory_postgres": ("memory", "памят"),
    "svg_answer_inline": ("SVG", "SVG"),
    "read_upload": ("read", "читать"),
    "rag_citations": ("cite", "цитир"),
    "session_search_groups": ("sessions", "сеанс"),
    "pwa_notifications": ("notification", "уведомлен"),
    "message_branching": ("variant", "вариант"),
    "memory_context_gate": ("recall", "вспомин"),
    "help_message_controls": ("message header", "шапка сообщения"),
    "session_group_button": ("group", "групп"),
    "web_push": ("push", "push"),
    "targeted_document_edits": ("targeted edits", "точечная правка"),
    "docling_extraction": ("docling", "docling"),
    "code_interpreter_chat": ("run_python", "run_python"),
    "voice_dialog": ("voice dialog", "голосовой диалог"),
    "session_images": ("follow-up questions", "уточняющие вопросы"),
    "citation_link_ui": ("source n", "источник n"),
}


def main() -> int:
    findings: list[str] = []
    for feature, checks in FEATURES.items():
        for rel, marker in checks:
            path = ROOT / rel
            if not path.exists():
                findings.append(f"MISSING FILE  {feature}: {rel}")
                continue
            if marker.lower() not in path.read_text(encoding="utf-8").lower():
                findings.append(f"NOT WIRED     {feature}: {rel} has no {marker!r}")

    # Help coverage: every new feature must be either mapped to a bilingual help
    # marker or explicitly declared internal. This is what makes updating the
    # assistant automatic for new features instead of a reminder in a document.
    en_help = ROOT / "prompts" / "en" / "help_topics.md"
    ru_help = ROOT / "prompts" / "ru" / "help_topics.md"
    en_text = en_help.read_text(encoding="utf-8").lower() if en_help.exists() else ""
    ru_text = ru_help.read_text(encoding="utf-8").lower() if ru_help.exists() else ""
    for feature in FEATURES:
        if feature in INTERNAL_FEATURES:
            continue
        markers = HELP_COVERAGE.get(feature)
        if markers is None:
            findings.append(
                f"HELP UNCLASSIFIED {feature}: add it to HELP_COVERAGE in check_feature_wiring.py "
                "with bilingual help markers, or declare it in INTERNAL_FEATURES with a reason"
            )
            continue
        en_marker, ru_marker = markers
        if en_marker.lower() not in en_text:
            findings.append(
                f"HELP NOT WIRED    {feature}: prompts/en/help_topics.md has no {en_marker!r}"
            )
        if ru_marker.lower() not in ru_text:
            findings.append(
                f"HELP NOT WIRED    {feature}: prompts/ru/help_topics.md has no {ru_marker!r}"
            )
    for extra in sorted(set(HELP_COVERAGE) - set(FEATURES)):
        findings.append(f"HELP STALE        {extra}: HELP_COVERAGE names a feature no longer in FEATURES")
    for extra in sorted(INTERNAL_FEATURES - set(FEATURES)):
        findings.append(f"HELP STALE        {extra}: INTERNAL_FEATURES names a feature no longer in FEATURES")

    for finding in findings:
        print(finding)
    print(f"\n{len(findings)} finding(s); {len(FEATURES)} feature(s) wired; {len(HELP_COVERAGE)} feature(s) with help coverage")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
