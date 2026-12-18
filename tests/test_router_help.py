"""A help question is ordinary chat with the flai-help skill and flai_check tool.

Help questions about FLAI itself (setup, features, troubleshooting, latency,
self-diagnosis) must reach the chat loop with the bundled skill and the read-only
diagnostic tool instead of search or reasoning, and the whole request must survive.
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from modules.base import BaseModule

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.unit
class TestHelpMarker:
    def _module(self):
        module = BaseModule.__new__(BaseModule)
        module.logger = MagicMock()
        return module

    def test_help_marker_routes_to_chat_with_flai_check(self):
        message = "как настроить поиск"
        result = self._module()._parse_router_response(
            f"[-HELP-] {message}", message, "2026-12-18 12:00", "ru"
        )

        assert result["action"] == "none"
        assert result["query"] == message
        assert result["needs_reasoning"] is False
        assert result["skills"] == ("flai-help",)
        assert result["tools"] == ("flai_check",)
        assert result["memory"] is None

    def test_help_marker_keeps_whole_request(self):
        message = "why did my web search stop working, and how do I set it up again?"
        result = self._module()._parse_router_response(
            "[-HELP-] why did it stop working?", message, "2026-12-18 12:00", "en"
        )

        assert result["action"] == "none"
        assert result["query"] == message
        assert result["needs_reasoning"] is False
        assert result["skills"] == ("flai-help",)
        assert result["tools"] == ("flai_check",)
        assert result["memory"] is None

    def test_other_marker_shapes_stay_unchanged(self):
        message = "measure the speed to prits.ru"
        result = self._module()._parse_router_response(
            f"[-NET-] {message}", message, "2026-12-18 12:00", "en"
        )

        assert result == {
            "action": "none",
            "query": message,
            "needs_reasoning": False,
            "tools": None,
            "memory": None,
        }

    @pytest.mark.parametrize("lang", ["ru", "en"])
    def test_both_templates_carry_category_16(self, lang):
        text = (ROOT / "prompts" / lang / "base_text.template").read_text(encoding="utf-8")

        assert "## 16." in text
        assert "[-HELP-]" in text
