"""A drawing the model writes as text: hidden while it streams, shown afterwards.

The block is displayed inline (chat-svg.js) and stored only when `write_document`
is called, so the chat itself never writes a file.
"""

import pytest

from app.svg_answer import SvgBlockFilter, extract_svg_block, suggested_name

pytestmark = pytest.mark.unit


def test_prose_before_the_block_is_forwarded_and_the_block_is_not():
    filter_ = SvgBlockFilter()
    first = filter_.feed("Вот схема. ```svg\n<svg xmlns=")
    later = filter_.feed('http://www.w3.org/2000/svg"></svg>```')

    assert first == "Вот схема. "
    assert filter_.suppressed is True
    assert later == ""
    assert filter_.flush() == ""


def test_a_fence_split_across_chunks_is_still_caught():
    filter_ = SvgBlockFilter()
    filter_.feed("Сейчас нарисую. ``")
    assert filter_.suppressed is False

    filter_.feed("`svg\n<svg/>")

    assert filter_.suppressed is True


def test_plain_prose_passes_through_and_is_flushed():
    filter_ = SvgBlockFilter()
    text = "Готово, файл в документах."

    assert filter_.feed(text) + filter_.flush() == text
    assert filter_.suppressed is False


def test_a_fence_with_a_space_is_caught():
    filter_ = SvgBlockFilter()

    filter_.feed("``` svg\n<svg/>")

    assert filter_.suppressed is True


def test_the_block_is_extracted_with_its_markup():
    found = extract_svg_block('Держите:\n```svg\n<svg xmlns="x"><title>T</title></svg>\n```\n')

    assert found is not None
    start, end, markup = found
    assert markup.startswith("<svg")
    assert start < end


def test_the_name_comes_from_the_title():
    assert suggested_name('<svg><title>Пеликан на велосипеде</title></svg>', "Рисунок") == "Пеликан на велосипеде.svg"


def test_an_untitled_drawing_gets_the_fallback_name():
    assert suggested_name("<svg><circle/></svg>", "Рисунок") == "Рисунок.svg"


def test_a_title_cannot_carry_a_path():
    assert suggested_name('<svg><title>a/b:c</title></svg>', "x") == "a b c.svg"


def test_a_drawing_cut_off_mid_tag_is_still_extracted():
    """Measured 2026-11-27: the answer hit the token cap mid-tag, the fence never
    closed, and 7 KB of drawing shipped as chat text."""
    text = (
        "Вот пингвин:\n```svg\n<svg xmlns=\"http://www.w3.org/2000/svg\">\n"
        "  <title>Пингвин</title>\n  <circle cx=\"10\" cy=\"10\" r=\"2.5\" fill=\"#ffffff\" class=\"flake\" style=\"animation-duration"
    )

    found = extract_svg_block(text)

    assert found is not None
    _start, end, markup = found
    assert end == len(text)
    assert markup.endswith("</svg>")
    assert "<svg" in markup


def test_the_chat_no_longer_stores_the_drawing():
    """The block is displayed inline; the library gets a file only when the model
    calls `write_document` (measured 2026-11-30: a drawing made in passing became
    a library entry)."""
    from app.queue import RedisRequestQueue

    assert not hasattr(RedisRequestQueue, "_document_from_svg_answer")


def test_a_pasted_drawing_cannot_make_a_failed_write_look_saved():
    from app.queue import _file_not_saved

    assert _file_not_saved([("write_document", "⚠️ the markup is not safe")]) is True
    assert _file_not_saved([("write_document", "Saved as diagram.svg (4 KB)")]) is False
    assert _file_not_saved([]) is False
