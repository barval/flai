# tests/test_svg_inline_ui.py
"""A drawing in the answer is shown as a picture, not as markup.

v13.8 stopped storing a pasted ```svg block as a document. The block is rendered
inline from the same text, so the viewer must be wired into the message renderer
and must keep the safety properties of an <img> context.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "app" / "static" / "js" / "chat-svg.js"
MESSAGES_JS = ROOT / "app" / "static" / "js" / "chat-messages.js"
CHAT_HTML = ROOT / "app" / "templates" / "chat.html"
CHAT_CSS = ROOT / "app" / "static" / "css" / "chat.css"


def test_the_viewer_is_a_script_that_survives_a_syntax_check():
    assert JS.exists()
    node = shutil.which("node")
    if node:
        result = subprocess.run([node, "--check", str(JS)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


def test_the_renderer_replaces_the_fenced_block_with_an_image():
    source = JS.read_text(encoding="utf-8")

    assert "window.enhanceSvgBlocks" in source
    assert "pre > code.language-svg" in source
    assert "data:image/svg+xml;charset=utf-8," in source
    assert "openImageModal" in source


def test_the_markup_is_sanitized_before_it_becomes_an_image():
    source = JS.read_text(encoding="utf-8")

    assert "DOMPurify.sanitize" in source
    assert "USE_PROFILES: { svg: true, svgFilters: true }" in source


def test_a_huge_drawing_stays_code():
    """A viewer is not worth a render stall; the cap is what keeps it honest."""
    source = JS.read_text(encoding="utf-8")

    assert "MAX_CHARS = 300000" in source
    assert "markup.length > MAX_CHARS" in source


def test_the_drawing_carries_download_replay_and_source():
    source = JS.read_text(encoding="utf-8")

    assert "download_drawing" in source
    assert "replay_animation" in source
    assert "show_source" in source
    assert "download = (title || fallback) + '.svg'" in source


def test_the_viewer_is_loaded_before_the_renderer_and_called_from_it():
    html = CHAT_HTML.read_text(encoding="utf-8")
    messages = MESSAGES_JS.read_text(encoding="utf-8")

    assert html.index("js/chat-svg.js") < html.index("js/chat-messages.js")
    assert "window.enhanceSvgBlocks(contentDiv)" in messages


def test_every_path_that_renders_an_answer_calls_the_viewer():
    """The live stream finalizes its own markdown, and the task view does too:
    without the call a drawing showed as code until F5 (measured 2026-11-30)."""
    events = (ROOT / "app" / "static" / "js" / "events.js").read_text(encoding="utf-8")
    tasks = (ROOT / "app" / "static" / "js" / "chat-tasks.js").read_text(encoding="utf-8")

    assert "enhanceSvgBlocks(contentDiv)" in events
    assert "enhanceSvgBlocks(content)" in tasks


def test_the_figure_has_styles():
    css = CHAT_CSS.read_text(encoding="utf-8")

    assert ".svg-figure" in css
    assert ".svg-figure-source" in css


def test_the_three_labels_exist_in_both_catalogs():
    for language in ("en", "ru"):
        catalog = (ROOT / "translations" / language / "LC_MESSAGES" / "messages.po").read_text(encoding="utf-8")
        for msgid in ("download_drawing", "replay_animation", "show_source"):
            assert f'msgid "{msgid}"' in catalog, (language, msgid)
