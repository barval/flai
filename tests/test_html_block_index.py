# tests/test_html_block_index.py
"""Saving an HTML page stores the block the 💾 belonged to."""

import pytest

from app.routes.messages import _extract_html_code_block

pytestmark = pytest.mark.unit

TWO_PAGES = (
    "```html\n<!DOCTYPE html><html><body>first</body></html>\n```\n\n"
    "```html\n<!DOCTYPE html><html><body>second</body></html>\n```\n"
)


def test_the_clicked_block_wins_over_the_first_complete_document():
    assert "second" in _extract_html_code_block(TWO_PAGES, 1)
    assert "first" in _extract_html_code_block(TWO_PAGES, 0)


def test_without_an_index_the_first_complete_document_is_kept():
    assert "first" in _extract_html_code_block(TWO_PAGES)


def test_the_index_counts_html_fences_only():
    content = "```python\nprint(1)\n```\n\n```html\n<!DOCTYPE html><html></html>\n```"
    assert _extract_html_code_block(content, 0).startswith("<!DOCTYPE")


def test_an_out_of_range_index_falls_back_to_the_preference():
    assert "first" in _extract_html_code_block(TWO_PAGES, 9)
