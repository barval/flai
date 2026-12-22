"""Stage-1 voice dialog backend: pure prompt helpers and wiring contracts."""

from pathlib import Path

import pytest

from app.voice_dialog import (
    build_voice_messages,
    cap_voice_answer,
    normalize_voice_history,
    voice_gender_instruction,
)

ROOT = Path(__file__).resolve().parent.parent
VOICE_ROUTE = (ROOT / "app/static/../routes/voice.py").resolve()
QUEUE_SRC = (ROOT / "app/queue.py").read_text(encoding="utf-8")


def test_normalize_history_keeps_newest_user_assistant_pairs():
    messages = [
        {"id": 1, "role": "user", "content": "one"},
        {"id": 2, "role": "assistant", "content": "two"},
        {"id": 3, "role": "user", "content": "three"},
        {"id": 4, "role": "assistant", "content": "four"},
    ]
    result = normalize_voice_history(messages, limit=2, max_chars=100)
    assert result == [
        {"role": "user", "content": "three"},
        {"role": "assistant", "content": "four"},
    ]


def test_normalize_history_excludes_current_turn_and_drops_orphan_answer():
    messages = [
        {"id": 1, "role": "assistant", "content": "old answer"},
        {"id": 2, "role": "user", "content": "question"},
        {"id": 3, "role": "assistant", "content": "answer"},
        {"id": 4, "role": "user", "content": "current"},
    ]
    result = normalize_voice_history(messages, limit=3, max_chars=100, exclude_id=4)
    assert result[0]["role"] == "user"
    assert result == [
        {"role": "user", "content": "question"},
        {"role": "assistant", "content": "answer"},
    ]


def test_normalize_history_truncates_each_message():
    messages = [{"id": 1, "role": "user", "content": "x" * 500}]
    result = normalize_voice_history(messages, limit=4, max_chars=120)
    assert len(result) == 1
    assert len(result[0]["content"]) == 121
    assert result[0]["content"].endswith("…")


def test_build_voice_messages_orders_system_history_current():
    messages = build_voice_messages(
        [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}],
        "new question",
        "system rules",
    )
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert messages[0]["content"] == "system rules"
    assert messages[-1]["content"] == "new question"


def test_voice_gender_instruction_matches_tts_voice():
    ru_female = voice_gender_instruction("ru", "female")
    ru_male = voice_gender_instruction("ru", "male")
    assert "женском роде" in ru_female
    assert "я поняла" in ru_female
    assert "мужском роде" in ru_male
    assert "я понял" in ru_male
    assert "female" in voice_gender_instruction("en", "female")
    assert "male" in voice_gender_instruction("en", "male")
    # Missing/unknown falls back to the TTS default voice (male).
    assert "мужском роде" in voice_gender_instruction("ru", None)


def test_cap_voice_answer_prefers_sentence_boundary():
    text = "Первое предложение. " + "Второе очень длинное предложение. " * 20
    capped = cap_voice_answer(text, max_tokens=10)
    assert len(capped) <= 45
    assert capped.endswith(".")


def test_cap_voice_answer_hard_cut_adds_ellipsis():
    text = "a" * 200
    capped = cap_voice_answer(text, max_tokens=10)
    assert capped.endswith("…")
    assert len(capped) <= 41


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_voice_chat_template_exists_and_is_compact(lang):
    template = (ROOT / f"prompts/{lang}/voice_chat.template").read_text(encoding="utf-8")
    assert "{response_language}" in template
    assert "{current_time_str}" in template
    assert "{voice_gender_instruction}" in template
    assert "get_current_time" not in template
    assert len(template) < 1500


def test_config_exposes_voice_dialog_keys():
    source = (ROOT / "app/config.py").read_text(encoding="utf-8")
    for key in (
        "VOICE_DIALOG_ENABLED",
        "VOICE_DIALOG_HISTORY_MESSAGES",
        "VOICE_DIALOG_HISTORY_MSG_CHARS",
        "VOICE_DIALOG_MAX_TOKENS",
        "VOICE_DIALOG_MAX_SECONDS",
    ):
        assert f'app.config["{key}"]' in source


def test_voice_route_has_turn_and_owner_checked_cancel():
    source = VOICE_ROUTE.read_text(encoding="utf-8")
    assert '@bp.route("/dialog/turn", methods=["POST"])' in source
    assert '@bp.route("/dialog/cancel", methods=["POST"])' in source
    assert "audio_module.transcribe" in source
    assert "sismember" in source
    assert "VOICE_DIALOG_ENABLED" in source
    assert "session_title = db.update_session_title(session_id, transcript)" in source
    assert '"title_updated": bool(session_title)' in source
    assert 'request.form.get("voice_gender")' in source
    assert '"voice_gender": requested_gender' in source


def test_voice_blueprint_registered():
    init = (ROOT / "app/__init__.py").read_text(encoding="utf-8")
    routes_init = (ROOT / "app/routes/__init__.py").read_text(encoding="utf-8")
    assert "voice" in routes_init
    assert "app.register_blueprint(voice.bp)" in init


def test_queue_routes_voice_dialog_like_text_fast_lane():
    assert 'if req_type in ("text", "voice_dialog"):\n            return "fast"' in QUEUE_SRC
    assert 'if req_type in ("text", "voice_dialog"):\n            return "multimodal"' in QUEUE_SRC
    assert 'if task_type == "voice_dialog":' in QUEUE_SRC
    assert "def _process_voice_dialog_task(" in QUEUE_SRC


def test_voice_task_uses_combined_triage_and_three_layers():
    start = QUEUE_SRC.index("def _process_voice_dialog_task(")
    end = QUEUE_SRC.index("def _process_text_task_stream(", start)
    block = QUEUE_SRC[start:end]
    assert "render_triage_system_prompt(" in block
    assert "parse_triage_json(" in block
    assert '"chat.template"' not in block
    assert '"chat_simple.template"' not in block
    assert "process_message(" not in block
    assert "normalize_voice_history" in block
    assert "voice_gender_instruction(" in block
    assert 'request_data.get("voice_gender")' in block
    assert 'if decision.action == "dialog":' in block
    assert 'if decision.action == "time":' in block
    assert 'if decision.action == "reminder":' in block
    assert 'if decision.action == "flai_help":' in block
    assert "_exec_schedule_reminder" in block
    assert "voice_help_answer" in block
    assert "help_tool_text(" not in block
    assert "pick_prelude(" in block
    assert "voice_prelude" in block
    assert "self.add_request(" in block
    assert "voice_handoff" in block
