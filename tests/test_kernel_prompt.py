"""The kernel prompt: a tool catalog plus one JSON answer."""

from __future__ import annotations

import pytest

from app.kernel import KERNEL_INTENTS, KERNEL_RESPONSE_SCHEMA, build_kernel_catalog, build_kernel_prompt
from app.utils import estimate_tokens


@pytest.mark.unit
def test_catalog_names_every_tool_without_its_schema():
    from app.tools import TOOL_DEFINITIONS

    catalog = build_kernel_catalog(TOOL_DEFINITIONS)
    for item in TOOL_DEFINITIONS:
        assert f"- {item['function']['name']}:" in catalog
    assert "parameters" not in catalog


@pytest.mark.unit
def test_catalog_is_small():
    """One line per tool, far below the full schema block it replaces.

    The ceiling is a guard against a catalogue that grows into a prompt (the
    schemas cost ~2 600 tokens), not a fixed budget: it moved from 200 to 240
    when the camera tools joined the chat catalogue, and to 280 when v13.7 added
    the document-listing, voice-isolation and music tools (measured 255).
    """
    from app.tools import TOOL_DEFINITIONS

    tokens = estimate_tokens(build_kernel_catalog(TOOL_DEFINITIONS), "multimodal", "en")
    assert tokens < 280, tokens


@pytest.mark.unit
def test_catalog_survives_a_tool_without_a_description():
    catalog = build_kernel_catalog([{"function": {"name": "mystery"}}])
    assert catalog.strip() == "- mystery:"


@pytest.mark.unit
def test_prompt_ends_with_the_user_message():
    prompt = build_kernel_prompt("покажи гостиную", "- camera_snapshot: room", "2026-10-30", "User: hi")
    assert prompt.rstrip().endswith('"покажи гостиную"')


@pytest.mark.unit
def test_prompt_puts_the_catalog_before_the_volatile_sections():
    prompt = build_kernel_prompt("q", "- camera_snapshot: room", "2026-10-30", "User: hi")
    assert prompt.index("camera_snapshot") < prompt.index("2026-10-30")
    assert prompt.index("camera_snapshot") < prompt.index("User: hi")


@pytest.mark.unit
def test_prompt_lists_every_intent():
    prompt = build_kernel_prompt("q", "- x: y", "2026-10-30", "")
    for intent in KERNEL_INTENTS:
        assert intent in prompt


@pytest.mark.unit
def test_schema_enumerates_the_intents():
    assert KERNEL_RESPONSE_SCHEMA["properties"]["intent"]["enum"] == list(KERNEL_INTENTS)


@pytest.mark.unit
def test_schema_requires_an_intent_and_caps_the_tools():
    assert "intent" in KERNEL_RESPONSE_SCHEMA["required"]
    assert KERNEL_RESPONSE_SCHEMA["properties"]["tools"]["maxItems"] == 6


@pytest.mark.unit
def test_prompt_carries_the_room_list_after_the_catalog():
    prompt = build_kernel_prompt("q", "- x: y", "2026-10-30", "", rooms="gos (living room), kab (study)")
    assert "gos (living room)" in prompt
    assert prompt.index("x: y") < prompt.index("gos (living room)")


@pytest.mark.unit
def test_prompt_without_rooms_still_renders():
    prompt = build_kernel_prompt("q", "- x: y", "2026-10-30", "")
    assert "Rooms known to this installation" in prompt


def test_the_network_rule_appears_only_when_it_is_passed():
    from app.kernel import build_kernel_prompt

    without = build_kernel_prompt("кто владелец домена x.ru?", "cat", "now", "")
    with_rule = build_kernel_prompt("кто владелец домена x.ru?", "cat", "now", "", network_rule="NETWORK-RULE")

    assert "NETWORK-RULE" not in without
    assert "NETWORK-RULE" in with_rule


def test_the_rule_is_silent_when_the_sidecar_is_absent(monkeypatch):
    """With the tools off, a network question must stay an ordinary web search."""
    from app import netdiag
    from modules.base import network_rule

    monkeypatch.setattr(netdiag, "available", lambda: False)
    assert network_rule("ru") == ""
    assert network_rule("en", for_kernel=True) == ""


def test_the_rule_speaks_the_user_language(monkeypatch):
    from app import netdiag
    from modules.base import network_rule

    monkeypatch.setattr(netdiag, "available", lambda: True)
    assert "net_*" in network_rule("ru")
    assert "WHOIS" in network_rule("en")
    assert "net_whois" in network_rule("en", for_kernel=True)


@pytest.mark.unit
def test_existence_questions_and_concept_explanations_have_their_own_rule():
    """Measured 2026-12-13: A05 routed differently in ru/en, A06 answered from memory in en."""
    prompt = build_kernel_prompt("q", "- x: y", "2026-10-30", "")
    assert "EXISTS in the real world" in prompt
    assert "EXPLAIN a concept" in prompt
