"""A bare HTML document after a sentence must be fenced before markdown.

Measured 2026-12-12: an answer began "Документ: rubik (2).html" and then the whole
page. The old wrapper only looked at the start, so the page's <style> applied to
the chat and its fixed #ui covered the interface.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "app" / "static" / "js" / "chat-messages.js"


def _wrap(text: str) -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available; behavioural JS check skipped")
    src = JS.read_text(encoding="utf-8")
    start = src.index("function wrapBareHtmlDocument")
    end = src.index("function extractCleanMessageText")
    harness = src[start:end] + "\nprocess.stdout.write(JSON.stringify(wrapBareHtmlDocument(process.argv[1])));"
    proc = subprocess.run([node, "-e", harness, text], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"node harness failed: {proc.stderr}"
    return json.loads(proc.stdout)


def test_a_page_after_a_sentence_is_fenced():
    text = "Документ: rubik (2).html  <!DOCTYPE html><html><style>#ui{position:fixed}</style></html>"
    out = _wrap(text)
    assert out.startswith("Документ: rubik (2).html")
    assert "```html" in out


def test_an_already_fenced_page_is_left_alone():
    text = "```html\n<!DOCTYPE html><html></html>\n```"
    assert _wrap(text) == text


def test_plain_text_is_unchanged():
    assert _wrap("просто ответ") == "просто ответ"
