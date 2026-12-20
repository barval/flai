"""Only the tools the kernel selected are advertised — but silence must not disable tools."""

from __future__ import annotations

import pytest

from app.tools import (
    EDIT_DOCUMENT_TOOL,
    NARROWING_EXEMPT_TOOLS,
    RESTORE_DOCUMENT_VERSION_TOOL,
    SKILL_LOADER_TOOL,
    WRITE_DOCUMENT_TOOL,
    get_tool_definitions,
    select_tool_definitions,
)

# Kept on purpose when the kernel narrows the list: the code's own set, so a tool
# added there cannot make these tests stale (v13.7 added three and CI caught it).
ALWAYS_KEPT = set(NARROWING_EXEMPT_TOOLS)


def _names(definitions):
    return [item["function"]["name"] for item in definitions if item["function"]["name"] not in ALWAYS_KEPT]


@pytest.mark.unit
def test_none_returns_everything():
    assert select_tool_definitions(None) == get_tool_definitions()


@pytest.mark.unit
def test_empty_tuple_hides_background_media_generators_but_keeps_general_tools():
    # The kernel prompt says an empty list means no tool is needed, but the
    # runtime still keeps general tools for the small model's occasional empty
    # answer. Background media generators are not general: exposed on an empty
    # list, the chat model once called generate_music for "can you draw me?".
    names = {item["function"]["name"] for item in select_tool_definitions(())}
    assert "generate_music" not in names
    assert "isolate_voice" not in names
    assert "calculator" in names
    assert "get_current_time" in names
    assert "generate_music" in {
        item["function"]["name"] for item in select_tool_definitions(None)
    }


@pytest.mark.unit
def test_subset_is_returned_in_catalog_order():
    selected = select_tool_definitions(("calculator",))
    assert _names(selected) == ["calculator"]
    kept = {item["function"]["name"] for item in selected}
    assert SKILL_LOADER_TOOL in kept
    assert WRITE_DOCUMENT_TOOL in kept
    assert EDIT_DOCUMENT_TOOL in kept
    assert RESTORE_DOCUMENT_VERSION_TOOL in kept


@pytest.mark.unit
def test_several_names_keep_catalog_order_not_argument_order():
    selected = select_tool_definitions(("rag_search", "calculator"))
    assert _names(selected) == ["calculator", "rag_search"]


@pytest.mark.unit
def test_unknown_names_do_not_disable_everything():
    assert select_tool_definitions(("does_not_exist",)) == get_tool_definitions()


@pytest.mark.unit
def test_mixing_a_known_and_an_unknown_name_keeps_the_known_one():
    selected = select_tool_definitions(("does_not_exist", "calculator"))
    assert _names(selected) == ["calculator"]
