# tests/test_tools.py
"""Unit tests for app/tools.py — Tool Calling registry and executors."""

import math
from unittest.mock import patch

import pendulum
import pytest

from app.tools import (
    SCHEDULER_TOOLS,
    TOOL_DEFINITIONS,
    WRITE_DOCUMENT_TOOL,
    execute_tool,
    get_tool_definitions,
    safe_eval,
)

# ── safe_eval tests ──────────────────────────────────────────────────


class TestSafeEvalBasic:
    """Basic arithmetic operations."""

    def test_addition(self):
        assert safe_eval("2 + 2") == 4

    def test_subtraction(self):
        assert safe_eval("10 - 3") == 7

    def test_multiplication(self):
        assert safe_eval("6 * 7") == 42

    def test_division(self):
        assert safe_eval("10 / 4") == 2.5

    def test_floor_division(self):
        assert safe_eval("10 // 3") == 3

    def test_modulo(self):
        assert safe_eval("10 % 3") == 1

    def test_power(self):
        assert safe_eval("2 ** 10") == 1024

    def test_unary_minus(self):
        assert safe_eval("-5") == -5

    def test_unary_plus(self):
        assert safe_eval("+5") == 5

    def test_complex_expression(self):
        assert safe_eval("15 * 37 + 128") == 683

    def test_parentheses(self):
        assert safe_eval("(2 + 3) * 4") == 20

    def test_nested_parentheses(self):
        assert safe_eval("((1 + 2) * (3 + 4))") == 21


class TestSafeEvalFunctions:
    """Math function support."""

    def test_sqrt(self):
        assert safe_eval("sqrt(144)") == 12

    def test_abs(self):
        assert safe_eval("abs(-42)") == 42

    def test_round(self):
        assert safe_eval("round(3.7)") == 4

    def test_min(self):
        assert safe_eval("min(1, 2, 3)") == 1

    def test_max(self):
        assert safe_eval("max(1, 2, 3)") == 3

    def test_sin(self):
        assert safe_eval("sin(0)") == 0

    def test_cos(self):
        assert safe_eval("cos(0)") == 1

    def test_log(self):
        assert safe_eval("log(e)") == 1

    def test_log10(self):
        assert safe_eval("log10(100)") == 2

    def test_exp(self):
        assert safe_eval("exp(0)") == 1

    def test_ceil(self):
        assert safe_eval("ceil(3.2)") == 4

    def test_floor(self):
        assert safe_eval("floor(3.8)") == 3

    def test_pow_function(self):
        assert safe_eval("pow(2, 10)") == 1024


class TestSafeEvalConstants:
    """Math constant support."""

    def test_pi(self):
        assert safe_eval("pi") == math.pi

    def test_e(self):
        assert safe_eval("e") == math.e

    def test_tau(self):
        assert safe_eval("tau") == math.tau

    def test_inf(self):
        assert safe_eval("inf") == math.inf


class TestSafeEvalRejection:
    """Security: rejected dangerous expressions."""

    def test_import_rejected(self):
        with pytest.raises(ValueError, match="Unknown function"):
            safe_eval("__import__('os')")

    def test_exec_rejected(self):
        with pytest.raises(ValueError, match="Unknown function"):
            safe_eval("exec('import os')")

    def test_eval_rejected(self):
        with pytest.raises(ValueError, match="Unknown function"):
            safe_eval("eval('1+1')")

    def test_open_rejected(self):
        with pytest.raises(ValueError, match="Unknown function"):
            safe_eval("open('/etc/passwd')")

    def test_class_access_rejected(self):
        with pytest.raises(ValueError):
            safe_eval("(1).__class__.__bases__[0].__subclasses__()")

    def test_division_by_zero(self):
        with pytest.raises(ZeroDivisionError):
            safe_eval("1 / 0")

    def test_empty_expression(self):
        with pytest.raises(ValueError, match="Empty expression"):
            safe_eval("")

    def test_too_long_expression(self):
        with pytest.raises(ValueError, match="too long"):
            safe_eval("1 + " * 100 + "1")

    def test_string_constant_rejected(self):
        with pytest.raises(ValueError, match="Unsupported constant"):
            safe_eval("'hello'")

    def test_assignment_rejected(self):
        with pytest.raises((ValueError, SyntaxError)):
            safe_eval("x = 5")


class TestSafeEvalFormat:
    """Result formatting."""

    def test_integer_result(self):
        result = safe_eval("2 + 2")
        assert isinstance(result, int)
        assert result == 4

    def test_float_result(self):
        result = safe_eval("10 / 4")
        assert isinstance(result, float)
        assert result == 2.5

    def test_large_integer(self):
        result = safe_eval("2 ** 64")
        assert isinstance(result, int)


# ── Tool definitions tests ───────────────────────────────────────────


class TestToolDefinitions:
    """Verify tool definitions format."""

    def test_definitions_count(self):
        assert len(TOOL_DEFINITIONS) == 11

    def test_all_have_function_type(self):
        for tool in TOOL_DEFINITIONS:
            assert tool["type"] == "function"

    def test_all_have_name(self):
        for tool in TOOL_DEFINITIONS:
            assert "name" in tool["function"]
            assert len(tool["function"]["name"]) > 0

    def test_all_have_description(self):
        for tool in TOOL_DEFINITIONS:
            assert "description" in tool["function"]
            assert len(tool["function"]["description"]) > 10

    def test_all_have_parameters(self):
        for tool in TOOL_DEFINITIONS:
            assert "parameters" in tool["function"]
            assert tool["function"]["parameters"]["type"] == "object"

    def test_known_tool_names(self):
        names = {t["function"]["name"] for t in TOOL_DEFINITIONS}
        expected = {
            "get_current_time",
            "calculator",
            "web_search",
            "read_page",
            "rag_search",
            "history_search",
            "camera_snapshot",
            "list_rooms",
            "time_calc",
            "generate_music",
            "isolate_voice",
        }
        assert names == expected

    def test_calculator_has_expression_param(self):
        calc = next(t for t in TOOL_DEFINITIONS if t["function"]["name"] == "calculator")
        props = calc["function"]["parameters"]["properties"]
        assert "expression" in props
        assert props["expression"]["type"] == "string"
        assert "expression" in calc["function"]["parameters"]["required"]

    def test_web_search_has_query_param(self):
        search = next(t for t in TOOL_DEFINITIONS if t["function"]["name"] == "web_search")
        props = search["function"]["parameters"]["properties"]
        assert "query" in props
        assert "query" in search["function"]["parameters"]["required"]

    def test_rag_search_has_query_param(self):
        rag = next(t for t in TOOL_DEFINITIONS if t["function"]["name"] == "rag_search")
        props = rag["function"]["parameters"]["properties"]
        assert "query" in props
        assert "query" in rag["function"]["parameters"]["required"]

    def test_camera_has_room_param(self):
        cam = next(t for t in TOOL_DEFINITIONS if t["function"]["name"] == "camera_snapshot")
        props = cam["function"]["parameters"]["properties"]
        assert "room" in props
        assert "room" in cam["function"]["parameters"]["required"]

    def test_get_tool_definitions_returns_data(self, app):
        # The test app has no available crawler, so read_page is filtered out;
        # the camera module IS available there, so list_rooms stays. The result is
        # always a fresh list because the skill loader and the operator-configured
        # MCP tools are appended to it.
        catalogue = {d["function"]["name"] for d in TOOL_DEFINITIONS}
        # Always appended to the base catalogue: the document writer, the scheduler tools
        # (unless the installation switches the scheduler off) and the skill loader.
        always = {WRITE_DOCUMENT_TOOL} | set(SCHEDULER_TOOLS)
        with app.app_context(), patch("app.skills.discover", return_value=[]):
            defs = get_tool_definitions()
            names = {d["function"]["name"] for d in defs}
            assert "read_page" not in names, "no crawler, no page reader"
            # The page reader needs the crawler, the room list needs the camera: neither
            # service is configured in the test app, so both are withheld on purpose.
            assert catalogue - {"read_page", "list_rooms"} <= names, "the rest of the catalogue is offered"
            assert always <= names, "the document writer and the scheduler tools are offered"
            assert defs is not TOOL_DEFINITIONS
            with patch("app.tools.get_crawler_module", return_value=object()):
                defs = get_tool_definitions()
        names = [d["function"]["name"] for d in defs]
        assert "read_page" in names, "the crawler adds the page reader"
        assert len(names) == len(set(names)), "no tool is offered twice"


# ── execute_tool tests ───────────────────────────────────────────────


class TestExecuteTool:
    """Test tool execution dispatch."""

    def test_unknown_tool(self):
        result = execute_tool("nonexistent_tool", {}, {"lang": "ru"})
        assert "nonexistent" in result.lower() or "неизвестный" in result.lower()

    def test_get_current_time(self):
        result = execute_tool("get_current_time", {}, {"lang": "ru"})
        assert isinstance(result, str)
        assert len(result) > 0

    def test_calculator_basic(self):
        result = execute_tool("calculator", {"expression": "2 + 2"}, {"lang": "ru"})
        assert result == "4"

    def test_calculator_complex(self):
        result = execute_tool("calculator", {"expression": "sqrt(144) + 3**2"}, {"lang": "ru"})
        assert result == "21"

    def test_calculator_division_by_zero(self):
        result = execute_tool("calculator", {"expression": "1/0"}, {"lang": "ru"})
        assert "деление на ноль" in result.lower() or "division by zero" in result.lower()

    def test_calculator_invalid_expression(self):
        result = execute_tool("calculator", {"expression": "invalid!!!"}, {"lang": "ru"})
        assert "ошибка" in result.lower() or "error" in result.lower()

    def test_time_calc_days_until_weekday(self):
        """Test days_until_weekday operation."""
        result = execute_tool(
            "time_calc",
            {
                "operation": "days_until_weekday",
                "weekday": "понедельник",
                "date": "2026-06-11",
            },
            {"lang": "ru"},
        )
        assert result == "4"

    def test_time_calc_days_between(self):
        """Test days_between operation."""
        result = execute_tool(
            "time_calc",
            {
                "operation": "days_between",
                "from_date": "2026-06-11",
                "to_date": "2026-06-15",
            },
            {"lang": "ru"},
        )
        assert result == "4"

    def test_time_calc_add_days(self):
        """Test add_days operation."""
        result = execute_tool(
            "time_calc",
            {
                "operation": "add_days",
                "date": "2026-06-11",
                "days": 3,
            },
            {"lang": "ru"},
        )
        assert result is not None

    def test_time_calc_day_of_week(self):
        """Test day_of_week operation."""
        result = execute_tool(
            "time_calc",
            {
                "operation": "day_of_week",
                "date": "2026-06-11",
            },
            {"lang": "ru"},
        )
        assert result.lower() in ("четверг", "thursday")

    def test_time_calc_days_until(self):
        """Test days_until_weekday for Monday from Friday."""
        result = execute_tool(
            "time_calc",
            {
                "operation": "days_until_weekday",
                "weekday": "понедельник",
                "date": "2026-06-12",
            },
            {"lang": "ru"},
        )
        assert result == "3"

    def test_time_calc_format_date(self):
        """Test format_date operation."""
        result = execute_tool(
            "time_calc",
            {
                "operation": "format_date",
                "date": "2026-06-11",
                "format": "iso",
            },
            {"lang": "ru"},
        )
        assert result == "2026-06-11"

    def test_time_calc_days_until_date(self):
        """Test days_until_date with fixed dates."""
        result = execute_tool(
            "time_calc",
            {
                "operation": "days_between",
                "from_date": "2026-06-12",
                "to_date": "2026-06-30",
            },
            {"lang": "ru"},
        )
        assert result == "18"

    def test_time_calc_days_until_end_of_year(self):
        """Test days_until_end_of for year period with a fixed 'now'."""
        with patch("app.tools.pendulum.now", return_value=pendulum.datetime(2026, 4, 15, 12, 0, tz="Europe/Moscow")):
            result = execute_tool(
                "time_calc",
                {
                    "operation": "days_until_end_of",
                    "period": "year",
                },
                {"lang": "ru"},
            )
        assert result == "260"

    def test_time_calc_days_until_end_of_quarter(self):
        """Test days_until_end_of for quarter period with a fixed 'now'."""
        with patch("app.tools.pendulum.now", return_value=pendulum.datetime(2026, 4, 15, 12, 0, tz="Europe/Moscow")):
            result = execute_tool(
                "time_calc",
                {
                    "operation": "days_until_end_of",
                    "period": "quarter",
                },
                {"lang": "ru"},
            )
        assert result == "76"

    def test_time_calc_days_until_end_of_spring(self):
        """Test days_until_end_of for spring period with a fixed 'now'."""
        with patch("app.tools.pendulum.now", return_value=pendulum.datetime(2026, 4, 15, 12, 0, tz="Europe/Moscow")):
            result = execute_tool(
                "time_calc",
                {
                    "operation": "days_until_end_of",
                    "period": "spring",
                },
                {"lang": "ru"},
            )
        assert result == "46"

    def test_time_calc_days_until_end_of_summer(self):
        """Test days_until_end_of for summer period (meteorological: ends Aug 31) with a fixed 'now'."""
        with patch("app.tools.pendulum.now", return_value=pendulum.datetime(2026, 4, 15, 12, 0, tz="Europe/Moscow")):
            result = execute_tool(
                "time_calc",
                {
                    "operation": "days_until_end_of",
                    "period": "summer",
                },
                {"lang": "ru"},
            )
        assert result == "138"

    def test_time_calc_unknown_period(self):
        """Test days_until_end_of with unknown period returns error."""
        result = execute_tool(
            "time_calc",
            {
                "operation": "days_until_end_of",
                "period": "nonexistent",
            },
            {"lang": "ru"},
        )
        assert "error" in result.lower() or "ошибка" in result.lower()

    def test_time_calc_unknown_operation(self):
        """Test unknown operation returns error."""
        result = execute_tool(
            "time_calc",
            {
                "operation": "nonexistent",
            },
            {"lang": "ru"},
        )
        assert "unknown" in result.lower() or "неизвестн" in result.lower()

    def test_time_calc_web_search_unavailable(self, app):
        """Web search without available module returns error."""
        with app.app_context():
            result = execute_tool("web_search", {"query": "test"}, {"app": app, "lang": "ru"})
            assert isinstance(result, str)

    def test_rag_search_unavailable(self, app):
        """RAG search without available module returns error."""
        with app.app_context():
            result = execute_tool("rag_search", {"query": "test"}, {"app": app, "lang": "ru"})
            assert isinstance(result, str)

    def test_history_search_definition_present(self):
        tool = next(t for t in TOOL_DEFINITIONS if t["function"]["name"] == "history_search")
        assert "query" in tool["function"]["parameters"]["properties"]
        assert "query" in tool["function"]["parameters"]["required"]
        assert tool["function"]["parameters"]["properties"]["limit"]["default"] == 5

    def test_history_search_no_user(self, app):
        """History search without a user id returns an error message."""
        with app.app_context():
            result = execute_tool("history_search", {"query": "ремонт"}, {"app": app, "lang": "ru"})
            assert isinstance(result, str)
            assert result.strip() != ""

    def test_history_search_fragments(self, app):
        """History search returns formatted fragments from modules.history."""
        with (
            app.app_context(),
            patch(
                "modules.history.search_history",
                return_value=[
                    {"session_title": "Ремонт", "role": "user", "text": "обсуждали ламинат", "timestamp": None},
                ],
            ),
            patch("modules.history.format_history_context", return_value="[1. Ремонт] обсуждали ламинат"),
        ):
            result = execute_tool(
                "history_search",
                {"query": "ламинат"},
                {"app": app, "user_id": "alice", "lang": "ru"},
            )
        assert "ламинат" in result

    def test_history_search_excludes_current_message(self, app):
        with (
            app.app_context(),
            patch("modules.history.search_history", return_value=[]) as search,
        ):
            execute_tool(
                "history_search",
                {"query": "Python"},
                {
                    "app": app,
                    "user_id": "alice",
                    "lang": "en",
                    "current_message_id": 42,
                    "current_session_id": "active",
                },
            )
        search.assert_called_once_with(
            "alice",
            "Python",
            limit=5,
            exclude_message_id=42,
            exclude_session_id="active",
            max_message_chars=app.config.get("HISTORY_MAX_MESSAGE_CHARS", 20000),
        )

    def test_history_search_empty(self, app):
        """History search with no matches returns a 'no results' message."""
        with app.app_context(), patch("modules.history.search_history", return_value=[]):
            result = execute_tool(
                "history_search",
                {"query": "несуществующееслово"},
                {"app": app, "user_id": "alice", "lang": "ru"},
            )
        assert "No" in result or "не" in result.lower()

    def test_camera_snapshot_unavailable(self, app):
        """Camera without available module returns error."""
        with app.app_context():
            result = execute_tool("camera_snapshot", {"room": "gos"}, {"app": app, "lang": "ru"})
            # Result is JSON string
            import json

            data = json.loads(result)
            assert data.get("success") is False

    def test_execution_error_handling(self):
        """Tool execution errors are caught and returned as strings."""
        # Pass invalid argument type to calculator
        result = execute_tool("calculator", {"expression": None}, {"lang": "ru"})
        assert isinstance(result, str)


class TestCatalogueBudget:
    """The four largest definitions were trimmed on a measurement, not on taste.

    Measured 2026-12-04: 22 102 characters before, 19 990 after, with the same
    routing (``flask kernel-eval``: intent 1.000, tool exact 1.000 on 47 cases)
    and five live date questions plus three document and scheduler questions that
    still produced the right call. These ceilings are a ratchet: prose grows back
    one sentence at a time, and each of these four was read once already.
    """

    # Characters of the JSON form of one definition, ceiling with a small slack.
    CEILINGS = {
        "time_calc": 2_300,
        "write_document": 2_300,
        "schedule_action": 1_850,
        "schedule_reminder": 1_750,
    }

    def test_the_largest_definitions_keep_their_budget(self):
        import json

        definitions = {
            item["function"]["name"]: len(json.dumps(item, ensure_ascii=False))
            for item in get_tool_definitions("ru")
        }
        for name, ceiling in self.CEILINGS.items():
            assert definitions[name] <= ceiling, f"{name} grew to {definitions[name]} characters"

    def test_the_whole_catalogue_stays_under_six_thousand_tokens(self):
        import json

        total = len(json.dumps(get_tool_definitions("ru"), ensure_ascii=False))
        assert total <= 21_000, f"the catalogue grew to {total} characters"
