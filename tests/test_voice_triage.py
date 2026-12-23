"""Pure tests for the voice-dialog three-layer triage contract."""

import json
from pathlib import Path

import pytest

from app.voice_triage import (
    ACTION_LAYERS,
    LAYER_DIALOG,
    LAYER_EXTERNAL,
    LAYER_LOCAL,
    PRELUDE_CATEGORIES,
    PRELUDE_MIN_VARIANTS,
    PRELUDE_STYLES,
    TriageParseError,
    build_triage_messages,
    is_long_handoff,
    load_prelude_sets,
    normalize_action,
    parse_triage_json,
    pick_prelude,
    prelude_category,
    render_triage_system_prompt,
)

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "tests/data/voice_triage_eval.jsonl"


def _cases():
    with DATASET.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def test_eval_dataset_is_valid_jsonl_and_covers_all_layers():
    cases = _cases()
    assert len(cases) >= 40
    actions = {case["expected_action"] for case in cases}
    assert {"dialog", "time", "reminder", "flai_help", "search", "rag", "reasoning", "camera", "image", "video", "music"} <= actions
    assert {"ru", "en"} <= {case["lang"] for case in cases}
    for case in cases:
        assert case["expected_action"] in ACTION_LAYERS
        assert case["message"].strip()
        if case["expected_action"] in ("reminder",):
            assert case.get("expect_when") is True
            assert case.get("expect_text") is True


def test_layer_map_separates_fast_actions_from_external_work():
    assert ACTION_LAYERS["dialog"] == LAYER_DIALOG
    for action in ("time", "reminder", "flai_help"):
        assert ACTION_LAYERS[action] == LAYER_LOCAL
    for action in ("search", "rag", "reasoning", "search_reasoning", "camera", "image", "video", "music"):
        assert ACTION_LAYERS[action] == LAYER_EXTERNAL


def test_parse_triage_json_accepts_plain_fenced_and_aliases():
    plain = '{"action":"time","query":"который час","when":"","text":""}'
    decision = parse_triage_json(plain)
    assert decision.action == "time"
    assert decision.layer == LAYER_LOCAL
    assert decision.query == "который час"

    fenced = '```json\n{"action":"dialog","query":"привет","reply":"Привет! Чем помочь?"}\n```'
    decision = parse_triage_json(fenced, combined=True)
    assert decision.action == "dialog"
    assert decision.reply == "Привет! Чем помочь?"

    alias = parse_triage_json('{"action":"schedule","when":"07:00","text":"встать"}')
    assert alias.action == "reminder"
    assert alias.layer == LAYER_LOCAL
    assert alias.when == "07:00"
    assert alias.text == "встать"

    assert normalize_action("reasoning-web") == "search_reasoning"
    assert normalize_action("generate_video") == "video"
    assert normalize_action("unknown_action") is None


@pytest.mark.parametrize(
    "raw",
    [
        "no json here",
        '{"action":"invented"}',
        '{"action": "time"',
        "[]",
    ],
)
def test_parse_triage_json_rejects_bad_output(raw):
    with pytest.raises(TriageParseError):
        parse_triage_json(raw)


def test_prelude_sets_have_five_variants_for_every_style_and_category():
    for lang in ("ru", "en"):
        data = load_prelude_sets(lang)
        assert set(PRELUDE_STYLES) <= set(data)
        for style in PRELUDE_STYLES:
            assert set(PRELUDE_CATEGORIES) <= set(data[style])
            for category in PRELUDE_CATEGORIES:
                variants = data[style][category]
                assert len(variants) >= PRELUDE_MIN_VARIANTS, (lang, style, category)
                assert len(set(variants)) == len(variants)


def test_prelude_category_and_long_handoff_map_layers():
    assert prelude_category("search") == "search"
    assert prelude_category("search_reasoning") == "search"
    assert prelude_category("rag") == "documents"
    assert prelude_category("reasoning") == "reasoning"
    assert prelude_category("image") == "media"
    assert prelude_category("camera") == "camera"
    assert prelude_category("video") == "long_handoff"
    assert is_long_handoff("video") is True
    assert is_long_handoff("task") is True
    assert is_long_handoff("search") is False


def test_pick_prelude_avoids_recent_and_falls_back_to_neutral_style():
    data = load_prelude_sets("ru")
    pool = data["neutral"]["search"]
    recent = pool[:4]
    chosen = pick_prelude("ru", "neutral", "search", recent=recent)
    assert chosen == pool[4]
    assert pick_prelude("ru", "unknown-style", "search") in data["neutral"]["search"]
    assert pick_prelude("ru", "funny", "camera") in data["funny"]["camera"]


def test_build_triage_messages_puts_history_before_current_turn():
    messages = build_triage_messages(
        "system rules",
        "Что ты умеешь?",
        [{"role": "user", "content": "Привет"}, {"role": "assistant", "content": "Здравствуйте!"}],
    )
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert messages[0]["content"] == "system rules"
    assert messages[-1]["content"] == "Что ты умеешь?"


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_triage_templates_cover_all_actions_and_combined_reply(lang):
    separate = render_triage_system_prompt(lang, current_time_str="2026-12-22 10:00")
    combined = render_triage_system_prompt(
        lang,
        combined=True,
        current_time_str="2026-12-22 10:00",
        style_instruction="neutral style",
        voice_gender_instruction="male voice",
    )
    for action in ACTION_LAYERS:
        assert action in separate
        assert action in combined
    assert "reply" in combined
    assert "neutral style" in combined
    assert "male voice" in combined
    assert "2026-12-22 10:00" in separate
    assert "reply" not in separate.split("# CONTEXT")[0]
