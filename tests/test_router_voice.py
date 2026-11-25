"""An isolate-voice request is ordinary chat with the isolate_voice tool.

The audio attachment path never reaches the router with the tool catalogue, so a
marker that leaves the request to `[-REASONING-]` would answer from words alone.
The category keeps the whole request and lets the chat loop pick the tool.
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from modules.base import BaseModule

ROOT = Path(__file__).resolve().parent.parent

MESSAGES = {
    "ru": "выдели голос из этой записи",
    "en": "isolate the voice in this recording",
}


@pytest.mark.unit
class TestVoiceMarker:
    def _module(self):
        module = BaseModule.__new__(BaseModule)
        module.logger = MagicMock()
        return module

    @pytest.mark.parametrize("lang", ["ru", "en"])
    def test_voice_routes_to_chat_with_tools(self, lang):
        message = MESSAGES[lang]
        result = self._module()._parse_router_response(f"[-VOICE-] {message}", message, "2026-11-25 12:00", lang)

        assert result["action"] == "none"
        assert result["needs_reasoning"] is False
        assert result["tools"] is None

    @pytest.mark.parametrize("lang", ["ru", "en"])
    def test_the_whole_request_survives(self, lang):
        message = MESSAGES[lang]
        result = self._module()._parse_router_response(f"[-VOICE-] {message}", message, "2026-11-25 12:00", lang)

        assert result["query"] == message

    @pytest.mark.parametrize("lang", ["ru", "en"])
    def test_the_router_prompt_carries_the_category(self, lang):
        text = (ROOT / "prompts" / lang / "base_text.template").read_text(encoding="utf-8")

        assert "[-VOICE-]" in text
