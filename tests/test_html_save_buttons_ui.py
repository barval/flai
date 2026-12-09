# tests/test_html_save_buttons_ui.py
"""The HTML block buttons (copy / open / save) are placed and never duplicated."""

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def test_the_save_button_is_positioned_beside_the_copy_and_open_buttons():
    css = _read("app/static/css/chat.css")
    block = css[css.index(".save-html-button {"):css.index(".save-html-button:hover {")]
    assert "position: absolute" in block
    assert "right: 104px" in block

    mobile = css[css.index("    .save-html-button {"):]
    mobile = mobile[:mobile.index("}")]
    assert "right: 88px" in mobile


def test_a_code_block_is_wrapped_once_even_when_the_message_is_visited_twice():
    """The observer, the load loop and the stream finalize each call the adder.

    The old guard tested the `<pre>` element instead of the wrapper that holds it,
    so every later call wrapped the block again and added another button — the
    copy/open buttons overlapped invisibly, while the unstyled 💾 stacked up.
    """
    js = _read("app/static/js/chat-messages.js")
    assert "if (codeBlock.closest('.code-block-wrapper')) return;" in js
    assert "parent.classList.contains('code-block-wrapper')" not in js


def test_the_save_button_sends_the_block_it_belongs_to():
    js = _read("app/static/js/chat-messages.js")
    assert "const htmlBlocks = Array.from(messageElement.querySelectorAll('pre code.language-html'));" in js
    assert "handleSaveHtmlClick(codeBlock, htmlBlocks.indexOf(codeBlock))" in js
    assert "block_index: blockIndex" in js


def test_every_html_block_button_gets_its_own_slot():
    css = _read("app/static/css/chat.css")
    for selector, right in (
        (".copy-code-button {", "right: 8px;"),
        (".open-html-button {", "right: 56px;"),
        (".save-html-button {", "right: 104px;"),
    ):
        block = css[css.index(selector):]
        block = block[:block.index("}")]
        assert right in block, selector


def test_the_documents_preview_shows_the_page_source():
    """A stored page is displayed as code; ▶ opens it, the panel never runs it."""
    js = _read("app/static/js/chat-documents.js")
    block = js[js.index("data.kind === 'html'"):js.index("data.kind === 'binary'")]
    assert "document-preview-text" in block
    assert "open-html-button" in block
    assert "copy-code-button" in block
    assert "iframe" not in block
