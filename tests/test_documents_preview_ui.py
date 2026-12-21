"""Static guards for the document preview (main window, Documents tab).

Mobile Chrome cannot render a PDF inside an iframe, so the preview renders
server-side page images there; these checks keep the route, the renderer and
the header ownership wired together.
"""

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
ROUTES = (ROOT / "app/routes/documents.py").read_text(encoding="utf-8")
JS = (ROOT / "app/static/js/chat-documents.js").read_text(encoding="utf-8")
SESSIONS_JS = (ROOT / "app/static/js/chat-sessions.js").read_text(encoding="utf-8")
HTML = (ROOT / "app/templates/chat.html").read_text(encoding="utf-8")
EVENTS = (ROOT / "app/static/js/events.js").read_text(encoding="utf-8")
CSS = (ROOT / "app/static/css/chat.css").read_text(encoding="utf-8")


def test_pdf_preview_reports_pages_and_renders_them_server_side():
    assert '@bp.route("/documents/<doc_id>/preview/pdf-page/<int:page>"' in ROUTES
    assert "PREVIEW_PDF_MAX_PAGES = 30" in ROUTES
    assert '"kind": "pdf"' in ROUTES
    assert '"page_url":' in ROUTES
    assert '"text_url":' in ROUTES
    assert '@bp.route("/documents/<doc_id>/preview/text"' in ROUTES
    assert '"pdftoppm"' in ROUTES


def test_pdf_preview_offers_a_toggle_to_the_extracted_text():
    assert "document-preview-tabs" in JS
    assert "data.text_url" in JS
    assert "document_preview_pdf" in JS
    assert "document_extracted_text" in JS
    assert "document_citation_chunk" in JS
    assert "document-citation-hit" in JS
    assert ".document-preview-tabs" in CSS
    assert ".document-citation-hit" in CSS


def test_a_preview_opened_from_a_chat_citation_can_return_to_the_chat():
    assert 'id="close-document-preview-button"' in HTML
    assert "closeDocumentPreview" in JS
    assert "closePreview.classList.remove('hidden')" in JS
    assert "closeDocumentPreview" in SESSIONS_JS
    # Clicking another (or the same) session must leave the preview.
    assert SESSIONS_JS.count("closeDocumentPreview") >= 3


def test_mobile_preview_uses_page_images_instead_of_an_iframe():
    assert "data.kind === 'pdf'" in JS
    assert "isMobileViewport()" in JS
    assert "document-preview-page" in JS
    assert "data.page_url" in JS
    assert "document_open_pdf" in JS


def test_preview_owns_the_header_while_a_document_is_open():
    assert "window.isDocumentPreviewActive = isDocumentPreviewActive" in JS
    assert EVENTS.count("if (typeof window.isDocumentPreviewActive === 'function'") == 2
    assert "document.body.classList.add('document-preview-mode')" in JS
    # The title gets every pixel up to the 💾 button on desktop and mobile.
    assert "body.document-preview-mode .chat-header h2" in CSS
    assert "flex: 1 1 auto" in CSS
