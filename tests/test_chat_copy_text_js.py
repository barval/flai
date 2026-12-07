"""The copy button must copy a user message's text, not its JSON envelope.

Regression (2026-12-07): a sent message is stored as
``[{"type": "text", "text": "..."}]``; ``data-raw-text`` keeps that envelope,
and the copy button fell back to it because the parts array never produced a
``data-clean-text``. The clipboard received the JSON, not the sentence.

The extractor is checked in node, like the TTS splitter: the browser code is
what runs, not a Python copy of it.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CHAT_JS = ROOT / "app" / "static" / "js" / "chat-messages.js"


def _extract(content: object) -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available; behavioural JS check skipped")
    src = CHAT_JS.read_text(encoding="utf-8")
    start = src.index("function extractCleanMessageText")
    end = src.index("function displayMessage")
    harness = f"{src[start:end]}\nprocess.stdout.write(JSON.stringify(extractCleanMessageText(process.argv[1])));"
    argument = content if isinstance(content, str) else json.dumps(content)
    proc = subprocess.run([node, "-e", harness, argument], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"node harness failed: {proc.stderr}"
    return json.loads(proc.stdout)


@pytest.mark.unit
def test_a_text_part_is_extracted_without_the_envelope():
    content = json.dumps([{"type": "text", "text": "Создай снежный шар."}])

    assert _extract(content) == "Создай снежный шар."


@pytest.mark.unit
def test_several_text_parts_are_joined():
    content = json.dumps([{"type": "text", "text": "first"}, {"type": "text", "text": "second"}])

    assert _extract(content) == "first\nsecond"


@pytest.mark.unit
def test_attachments_do_not_leak_into_the_copied_text():
    content = json.dumps(
        [
            {"type": "text", "text": "what is this?"},
            {"type": "image", "file_path": "uploads/a.png"},
        ]
    )

    assert _extract(content) == "what is this?"


@pytest.mark.unit
def test_a_plain_answer_is_left_to_the_callers_other_fields():
    assert _extract("Готово, пользователь.") == ""
    assert _extract('{"prefix": "p", "text": "t"}') == ""


@pytest.mark.unit
def test_malformed_or_non_array_json_is_ignored():
    assert _extract('[{"type": "text"') == ""
    assert _extract('{"type": "text", "text": "x"}') == ""


@pytest.mark.unit
def test_display_message_wires_the_extractor_into_clean_text():
    source = CHAT_JS.read_text(encoding="utf-8")

    assert "const partsText = extractCleanMessageText(rawContent);" in source
    assert "if (partsText) msgDiv.dataset.cleanText = partsText;" in source
