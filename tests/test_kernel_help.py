"""Kernel intent ``help``: the flai-help skill and the flai_check tool."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.kernel import (
    FLAI_CHECK_TOOL,
    FLAI_HELP_SKILL,
    INTENT_ACTIONS,
    KERNEL_INTENTS,
    KERNEL_RESPONSE_SCHEMA,
    MAX_KERNEL_TOOLS,
    build_kernel_prompt,
    decision_to_route,
    parse_kernel_decision,
)
from app.kernel_eval import load_dataset

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.unit
def test_help_intent_is_valid_and_routes_to_chat():
    decision = parse_kernel_decision(
        '{"intent": "help", "query": "как настроить поиск"}',
        known_skills={FLAI_HELP_SKILL},
    )
    assert decision is not None
    assert decision.intent == "help"
    assert decision.skills == (FLAI_HELP_SKILL,)
    assert decision.tools == (FLAI_CHECK_TOOL,)

    original = "как настроить здесь поиск"
    route = decision_to_route(decision, original)
    assert route["action"] == "none"
    assert route["query"] == original
    assert route["skills"] == (FLAI_HELP_SKILL,)
    assert route["tools"] == (FLAI_CHECK_TOOL,)
    assert route["needs_reasoning"] is False


@pytest.mark.unit
def test_help_without_installed_skill_still_narrows_to_flai_check():
    decision = parse_kernel_decision(
        '{"intent": "help", "query": "how do I make a video"}',
        known_skills=set(),
    )
    assert decision is not None
    assert decision.intent == "help"
    assert decision.skills == ()
    assert decision.tools == (FLAI_CHECK_TOOL,)

    route = decision_to_route(decision, "how do I make a video")
    assert route["action"] == "none"
    assert route["skills"] == ()
    assert route["tools"] == (FLAI_CHECK_TOOL,)


@pytest.mark.unit
def test_help_without_a_skill_catalog_still_gets_the_help_skill():
    decision = parse_kernel_decision('{"intent": "help", "query": "q"}')
    assert decision is not None
    assert decision.skills == (FLAI_HELP_SKILL,)
    assert decision.tools == (FLAI_CHECK_TOOL,)


@pytest.mark.unit
def test_help_keeps_and_caps_tools():
    decision = parse_kernel_decision(
        '{"intent": "help", "query": "q", "tools": ["web_search", "calculator"]}',
        known_skills={FLAI_HELP_SKILL},
    )
    assert decision is not None
    assert decision.tools == ("web_search", "calculator", FLAI_CHECK_TOOL)
    assert len(decision.tools) <= MAX_KERNEL_TOOLS

    many = ["tool_a", "tool_b", "tool_c", "tool_d", "tool_e", "tool_f"]
    capped = parse_kernel_decision(
        '{"intent": "help", "query": "q", "tools": ["tool_a", "tool_b", "tool_c", '
        '"tool_d", "tool_e", "tool_f"]}',
        known_skills={FLAI_HELP_SKILL},
    )
    assert capped is not None
    assert len(capped.tools) == MAX_KERNEL_TOOLS
    assert FLAI_CHECK_TOOL in capped.tools
    assert capped.tools[:-1] == tuple(many[: MAX_KERNEL_TOOLS - 1])

    already = parse_kernel_decision(
        '{"intent": "help", "query": "q", "tools": ["flai_check", "web_search"]}',
        known_skills={FLAI_HELP_SKILL},
    )
    assert already is not None
    assert already.tools == (FLAI_CHECK_TOOL, "web_search")


@pytest.mark.unit
def test_flai_help_on_a_takeover_intent_adds_flai_check():
    decision = parse_kernel_decision(
        '{"intent": "search", "query": "q", "skills": ["flai-help"]}',
        known_skills={FLAI_HELP_SKILL},
    )
    assert decision is not None
    assert FLAI_CHECK_TOOL in decision.tools

    route = decision_to_route(decision, "q")
    assert route["action"] == "none"
    assert FLAI_HELP_SKILL in route["skills"]
    assert FLAI_CHECK_TOOL in route["tools"]

    with_tool = parse_kernel_decision(
        '{"intent": "reasoning", "query": "q", "tools": ["calculator"], "skills": ["flai-help"]}',
        known_skills={FLAI_HELP_SKILL},
    )
    assert with_tool is not None
    assert with_tool.tools == ("calculator", FLAI_CHECK_TOOL)


@pytest.mark.unit
def test_the_kernel_prompt_documents_help_in_both_languages():
    prompt = build_kernel_prompt("q", "- flai_check: checks", "2026-10-30", "")
    assert "help" in KERNEL_INTENTS
    assert INTENT_ACTIONS["help"] == "none"
    assert "help" in KERNEL_RESPONSE_SCHEMA["properties"]["intent"]["enum"]
    assert "- help —" in prompt
    assert "never search and never reasoning" in prompt
    assert "is help, never camera or another action" in prompt
    assert FLAI_CHECK_TOOL in prompt

    for example in (
        "как настроить здесь поиск",
        "подскажи как тут сделать видео",
        "почему так долго отвечаешь",
        "проверь себя",
        "как посмотреть, что сейчас в кабинете",
        "how do I set up web search here",
        "how do I make a video",
        "why are you so slow",
        "run a self-diagnostic",
    ):
        assert example in prompt, example


@pytest.mark.unit
def test_eval_dataset_has_help_cases():
    cases = load_dataset(ROOT / "tests/data/kernel_eval.jsonl")
    help_cases = [case for case in cases if case.expected_intent == "help"]
    ru = [case for case in help_cases if case.lang == "ru"]
    en = [case for case in help_cases if case.lang == "en"]

    assert len(ru) >= 6
    assert len(en) >= 6

    assert any("долго" in case.message.lower() for case in ru)
    assert any("slow" in case.message.lower() for case in en)
    assert any("проверь себя" in case.message.lower() for case in ru)
    assert any("self-diagnostic" in case.message.lower() for case in en)

    ru_text = " ".join(case.message.lower() for case in ru)
    en_text = " ".join(case.message.lower() for case in en)
    for word in ("поиск", "видео", "документ", "уведомлен"):
        assert word in ru_text, word
    for word in ("search", "video", "documents", "notification"):
        assert word in en_text, word
