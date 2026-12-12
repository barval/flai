"""An invented HTML file is a chat page, not a document."""

from app.tools import _exec_write_document, _html_save_requested


def test_a_plain_page_request_is_not_a_save():
    assert not _html_save_requested(
        "Создай в одном HTML-файле 3D-анимацию: кубик Рубика, внизу кнопки."
    )


def test_a_named_file_or_a_save_verb_is_a_save():
    assert _html_save_requested("Сохрани страницу как page.html")
    assert _html_save_requested("сохрани эту страницу")
    assert _html_save_requested("keep the page")


def test_an_invented_name_alone_is_not_a_save():
    assert not _html_save_requested("Создай страницу с кубиком Рубика")


def test_write_document_refuses_an_invented_html_page():
    out = _exec_write_document(
        {"user_id": "u1", "lang": "ru", "message_text": "Создай в одном HTML-файле кубик"},
        name="rubik.html",
        format="html",
        content="<html><body>cube</body></html>",
    )
    assert "not saved" in out
