# tests/test_svg_inline_ui.py
"""A drawing in the answer is shown as a picture, not as markup.

v13.8 stopped storing a pasted ```svg block as a document. The block is rendered
inline from the same text, so the viewer must be wired into every render path and
must keep the safety properties of an <img> context.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "app" / "static" / "js" / "chat-svg.js"
MESSAGES_JS = ROOT / "app" / "static" / "js" / "chat-messages.js"
UTILS_JS = ROOT / "app" / "static" / "js" / "chat-utils.js"
CHAT_HTML = ROOT / "app" / "templates" / "chat.html"
CHAT_CSS = ROOT / "app" / "static" / "css" / "chat.css"
MODAL_CSS = ROOT / "app" / "static" / "css" / "modal.css"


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


def test_a_huge_drawing_stays_code_and_says_why():
    """A drawing above the cap is code; without the notice it reads as a bug."""
    source = JS.read_text(encoding="utf-8")

    assert "MAX_CHARS = 700000" in source
    assert "markup.length > MAX_CHARS" in source
    assert "oversizeNotice(code)" in source
    assert "svg-notice" in source
    assert "svg_too_large" in source
    assert "encodeURIComponent(markup.trim())" in source, "the markup itself is still downloadable"


def test_the_drawing_offers_download_and_replay_but_no_source_panel():
    """Measured 2026-11-30: a hidden <pre> for the markup was wrapped by the code
    copy-button pass, leaving an unexplained 📋 inside the picture."""
    source = JS.read_text(encoding="utf-8")

    assert "download_drawing" in source
    assert "replay_animation" in source
    assert "svg-figure-source" not in source
    assert "show_source" not in source


def test_the_download_goes_to_the_message_header_like_any_attachment():
    source = JS.read_text(encoding="utf-8")

    assert "message-header" in source
    assert "download-link-inline" in source
    assert "data-svg-download" in source
    assert "dataset.svgDownload" in source
    # Immediately before the speak button: ⬇️ 🗣️ 📋 (measured 2026-12-01).
    assert "insertBefore(link, actions)" in source
    assert "message-header-date" not in source


def test_a_vector_opens_larger_in_the_modal():
    utils = UTILS_JS.read_text(encoding="utf-8")
    modal_css = MODAL_CSS.read_text(encoding="utf-8")

    assert "classList.toggle('is-vector'" in utils
    assert ".image-modal-content.is-vector" in modal_css


def test_the_drawing_has_no_frame():
    css = CHAT_CSS.read_text(encoding="utf-8")
    block = css.split(".svg-figure {", 1)[1].split("}", 1)[0]

    assert "border" not in block
    assert "background" not in block
    assert "padding" not in block


def test_the_viewer_is_loaded_before_the_renderer_and_called_from_it():
    html = CHAT_HTML.read_text(encoding="utf-8")
    messages = MESSAGES_JS.read_text(encoding="utf-8")

    assert html.index("js/chat-svg.js") < html.index("js/chat-messages.js")
    assert "window.enhanceSvgBlocks(contentDiv)" in messages


def test_the_viewer_runs_after_the_message_is_attached_to_the_dom():
    """The download goes into the message header, and a detached element has no
    parent to find it from (measured 2026-11-30: the link stayed under the
    picture)."""
    messages = MESSAGES_JS.read_text(encoding="utf-8")

    assert messages.index("msgDiv.appendChild(contentDiv)") < messages.index("enhanceSvgBlocks(contentDiv)")


def test_every_path_that_renders_an_answer_calls_the_viewer():
    """The live stream finalizes its own markdown, and the task view does too:
    without the call a drawing showed as code until F5 (measured 2026-11-30)."""
    events = (ROOT / "app" / "static" / "js" / "events.js").read_text(encoding="utf-8")
    tasks = (ROOT / "app" / "static" / "js" / "chat-tasks.js").read_text(encoding="utf-8")

    assert "enhanceSvgBlocks(contentDiv)" in events
    assert "enhanceSvgBlocks(content)" in tasks


def test_the_labels_exist_in_both_catalogs():
    for language in ("en", "ru"):
        catalog = (ROOT / "translations" / language / "LC_MESSAGES" / "messages.po").read_text(encoding="utf-8")
        for msgid in ("download_drawing", "replay_animation",
                      "This drawing is too large to display (%s characters). The markup is below."):
            assert f'msgid "{msgid}"' in catalog, (language, msgid)
        assert 'msgid "show_source"' not in catalog
