"""The flai_check chat tool exposes the read-only help checks."""

from __future__ import annotations

import pytest

from app import help_checks
from app.skills import classify_allowed_tools
from app.tools import FLAI_CHECK_TOOL, ROLE_TOOLS, execute_tool, get_tool_definitions

pytestmark = pytest.mark.unit


def test_flai_check_is_in_the_tool_catalogue_with_topic_parameter(test_app):
    with test_app.app_context():
        definitions = get_tool_definitions("en")
    by_name = {item["function"]["name"]: item for item in definitions}
    assert FLAI_CHECK_TOOL in by_name
    schema = by_name[FLAI_CHECK_TOOL]["function"]["parameters"]
    assert "topic" in schema["properties"]
    assert schema["required"] == []


def test_execute_tool_without_topic_lists_topics(test_app):
    result = execute_tool("flai_check", {}, {"lang": "en", "user_id": "u", "app": test_app})
    assert "web_search" in result
    assert "scheduler" in result


def test_execute_tool_unknown_topic_is_a_localized_error(test_app):
    result = execute_tool(
        "flai_check",
        {"topic": "nope"},
        {"lang": "en", "user_id": "u", "app": test_app},
    )
    assert result.startswith("⚠️ ")
    assert "web_search" in result


def test_execute_tool_returns_rendered_topic(test_app, monkeypatch):
    captured: dict[str, object] = {}

    def fake_help_tool_text(topic, *, login=None, lang="en", app=None):
        captured.update(topic=topic, login=login, lang=lang, app=app)
        return "rendered help for web_search"

    monkeypatch.setattr(help_checks, "help_tool_text", fake_help_tool_text)
    result = execute_tool(
        "flai_check",
        {"topic": "web_search"},
        {"lang": "en", "user_id": "u", "app": test_app},
    )
    assert result == "rendered help for web_search"
    assert captured == {"topic": "web_search", "login": "u", "lang": "en", "app": test_app}


def test_execute_tool_rate_limits_flai_check_per_account(test_app, monkeypatch):
    from types import SimpleNamespace

    from app import help_checks, tools

    class _Redis:
        def __init__(self):
            self.values = {}

        def get(self, key):
            return self.values.get(key)

        def incr(self, key):
            self.values[key] = int(self.values.get(key) or 0) + 1
            return self.values[key]

        def expire(self, key, ttl):
            return True

    monkeypatch.setattr(tools, "FLAI_CHECK_RATE_PER_MINUTE", 1)
    monkeypatch.setattr(help_checks, "help_tool_text", lambda *a, **k: "rendered help")
    fake_app = SimpleNamespace(request_queue=SimpleNamespace(redis=_Redis()))
    with test_app.app_context():
        ctx = {"lang": "en", "user_id": "flai-check-rate-user", "app": fake_app}
        first = execute_tool("flai_check", {"topic": "web_search"}, ctx)
        second = execute_tool("flai_check", {"topic": "web_search"}, ctx)
    assert first == "rendered help"
    assert second.startswith("⚠️ ")
    assert "Too many help checks" in second


def test_flai_check_is_offered_not_unavailable_or_foreign(test_app):
    with test_app.app_context():
        offered = {item["function"]["name"] for item in get_tool_definitions("en")}
    marks = classify_allowed_tools((FLAI_CHECK_TOOL,), offered)
    assert [mark.status for mark in marks] == ["offered"]


def test_research_role_still_has_no_flai_check():
    assert FLAI_CHECK_TOOL not in ROLE_TOOLS["research"]


def test_help_turn_only_exposes_flai_check():
    from app.tools import select_tool_definitions

    for selected in (("flai_check",), ("flai_check", "write_document", "web_search")):
        names = [item["function"]["name"] for item in select_tool_definitions(selected, "ru")]
        assert names == ["flai_check"]
