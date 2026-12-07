"""A chat error that was persisted is an answer, not an HTTP 500.

Measured 2026-12-06: a model that could not form a tool call was retried with
tools, then without them, and the third attempt still failed to parse. The
queue persisted a localized warning, but the API layer saw `is_error` with no
`response` and answered 500. The warning text was already right; only the
result shape was wrong.
"""

from unittest.mock import MagicMock, patch

import pytest

from app.api_bridge import ApiTaskError, _resolve_terminal

pytestmark = pytest.mark.unit


def test_a_chat_error_with_a_persisted_response_is_returned():
    inner = {
        "is_error": True,
        "error": "⚠️ The model could not form a tool call. Please try again.",
        "response": "⚠️ The model could not form a tool call. Please try again.",
        "session_id": "s",
    }
    payload = {"status": "completed", "result": inner}

    assert _resolve_terminal("task", payload) is inner


def test_a_chat_error_without_a_response_still_raises():
    payload = {"status": "completed", "result": {"is_error": True, "error": "⚠️ boom"}}

    with pytest.raises(ApiTaskError):
        _resolve_terminal("task", payload)


def test_the_error_result_carries_the_same_text_as_a_response():
    from app.queue import RedisRequestQueue

    queue = RedisRequestQueue.__new__(RedisRequestQueue)
    queue.app = MagicMock()
    with (
        patch("app.db.save_message", return_value=1),
        patch("app.tasks.store.get_task", return_value=None),
        patch("app.queue.get_current_time_in_timezone_for_db", return_value="2026-12-06"),
    ):
        result = queue._build_error_response("session", "The model could not form a tool call.", 0.1, "en")

    assert result["is_error"] is True
    assert result["error"] == "⚠️ The model could not form a tool call."
    assert result["response"] == result["error"]
