"""Document cards are laid out in three rows (v14.3)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS_JS = (ROOT / "app/static/js/chat-documents.js").read_text(encoding="utf-8")
CHAT_CSS = (ROOT / "app/static/css/chat.css").read_text(encoding="utf-8")


def test_card_has_title_meta_and_footer_rows():
    for marker in (
        "document-row document-row-title document-title",
        "document-row document-row-meta",
        "document-row document-row-footer document-side",
    ):
        assert marker in DOCS_JS
    for selector in (
        ".document-row",
        ".document-row-title .document-name",
        ".document-row-meta",
        ".document-row-footer",
        ".document-size",
    ):
        assert selector in CHAT_CSS


def _render_template() -> str:
    render = DOCS_JS.split("function renderDocItem", 1)[1].split("function renderDocItems", 1)[0]
    return render.split("return `", 1)[1].split("`;", 1)[0]


def test_delete_icon_is_at_the_end_of_the_title_row():
    template = _render_template()
    title_start = template.index("document-row-title")
    meta_start = template.index("document-row-meta")
    delete_at = template.index("${deleteAction}", title_start)
    assert title_start < delete_at < meta_start
    delete_definition = DOCS_JS.split("const deleteAction =", 1)[1].split("const documentActions =", 1)[0]
    assert "delete-document-button" in delete_definition
    actions = DOCS_JS.split("const documentActions =", 1)[1].split("const indexToggle =", 1)[0]
    assert "delete-document-button" not in actions


def test_meta_row_shows_date_time_size_and_processing_time():
    template = _render_template()
    meta = template.split("document-row-meta", 1)[1].split("document-row-footer", 1)[0]
    assert "formatFullDateTime" in DOCS_JS
    assert "dateStr" in meta
    assert "fileSizeFormatted" in meta
    assert "document-size" in meta
    assert "doc-live-timer" in meta
    assert "processingTimeStr" in meta


def test_meta_row_uses_one_font_for_date_size_and_timer():
    block = CHAT_CSS.split(".document-row-meta {", 1)[1].split("}", 1)[0]
    assert "font-family: 'SFMono-Regular', Consolas, monospace;" in block
    assert "font-size: 0.75rem;" in block
    assert "color: var(--flai-meta_text);" in block


def test_footer_row_has_model_share_audience_and_actions():
    template = _render_template()
    footer = template.split("document-row-footer", 1)[1]
    for marker in ("embeddingLine", "descriptionLine", "sharedBadge", "indexToggle", "documentActions"):
        assert marker in footer
    actions = DOCS_JS.split("const documentActions =", 1)[1].split("const indexToggle =", 1)[0]
    for marker in (
        "graph-document-button",
        "share-document-button",
        "move-document-button",
        "versions-document-button",
    ):
        assert marker in actions
    assert "doc-index-toggle" in DOCS_JS
