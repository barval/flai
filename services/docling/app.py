"""The Docling sidecar: complex PDF/DOCX to structured Markdown.

The container converts one uploaded file per request with Docling and returns
Markdown that preserves heading hierarchy, tables and formulas. It is optional:
when it is not running the application keeps its existing extraction path.
"""

from __future__ import annotations

import hmac
import os
import tempfile
import threading

from flask import Flask, jsonify, request

APP_TOKEN = os.getenv("DOCLING_API_TOKEN", "")
MAX_FILE_BYTES = int(os.getenv("DOCLING_MAX_FILE_MB", "100")) * 1024 * 1024
ALLOWED_EXTENSIONS = (".pdf", ".docx")

_converter = None
_converter_lock = threading.Lock()


class ConversionError(ValueError):
    """A request this container will not convert."""


def _converter_instance():
    """Create the Docling converter lazily: models load on the first request.

    Docling's OCR stage is disabled: scanned PDFs keep the application's own
    VLM page-OCR path, and the RapidOCR stage writes into its installed package
    directory (read-only in this container). Text PDFs still get layout, tables
    and formulas from Docling.
    """
    global _converter
    if _converter is None:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        pdf_options = PdfPipelineOptions()
        pdf_options.do_ocr = False
        _converter = DocumentConverter(
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=pdf_options)}
        )
    return _converter


def convert_bytes(filename: str, data: bytes) -> str:
    """Convert one PDF or DOCX payload to Markdown."""
    name = str(filename or "").strip()
    extension = os.path.splitext(name)[1].lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise ConversionError("only .pdf and .docx files are supported")
    if not data:
        raise ConversionError("the file is empty")
    if len(data) > MAX_FILE_BYTES:
        raise ConversionError("the file is too large")
    with tempfile.TemporaryDirectory(prefix="docling-") as folder:
        path = os.path.join(folder, f"input{extension}")
        with open(path, "wb") as handle:
            handle.write(data)
        with _converter_lock:
            result = _converter_instance().convert(path)
        document = getattr(result, "document", None)
        if document is None:
            raise ConversionError("the converter returned no document")
        markdown = document.export_to_markdown()
    text = str(markdown or "").strip()
    if not text:
        raise ConversionError("the document has no extractable text")
    return text


app = Flask(__name__)


@app.before_request
def _require_token():
    if not APP_TOKEN:
        return jsonify({"ok": False, "error": "token is not configured"}), 503
    header = request.headers.get("Authorization", "")
    if not hmac.compare_digest(header, f"Bearer {APP_TOKEN}"):
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    return None


@app.get("/health")
def health():
    return jsonify({"ok": True, "formats": sorted(ext.lstrip(".") for ext in ALLOWED_EXTENSIONS)})


@app.post("/convert")
def convert():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return jsonify({"ok": False, "error": "no file uploaded"}), 400
    data = upload.read(MAX_FILE_BYTES + 1)
    try:
        markdown = convert_bytes(upload.filename, data)
    except ConversionError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001 - a converter failure is a sentence, not a crash
        app.logger.exception("Docling conversion failed")
        return jsonify({"ok": False, "error": str(exc) or "conversion failed"}), 500
    return jsonify({"ok": True, "markdown": markdown, "chars": len(markdown)})
