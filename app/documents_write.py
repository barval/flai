"""Write a document the assistant produced, as an ordinary document of its user.

Everything that makes an upload safe applies here, and one thing more: the caller is a
model, so its name is a display name and nothing else. Nothing in this module accepts a
path, and every check runs before the first byte reaches the disk — a refusal must leave
no half-document behind.

Errors carry a code rather than a sentence: the tool layer turns the code into the user's
language, because this module has no request context of its own.
"""

from __future__ import annotations

import contextlib
import copy
import csv
import io
import json
import logging
import os
import re
import threading
import uuid
from dataclasses import dataclass
from typing import Any

from flask import current_app

from app import db
from app.svg_safety import SvgValidationError, validate_svg

logger = logging.getLogger(__name__)

MAX_CONTENT_BYTES = 256 * 1024
# A log may grow past one call's payload, but not without end: an unbounded file inside
# the document store is a disk leak with a friendly name.
MAX_APPEND_BYTES = 2 * 1024 * 1024
TEXT_FORMATS = {
    "md": ".md",
    "csv": ".csv",
    "json": ".json",
    "txt": ".txt",
    "svg": ".svg",
    "html": ".html",
    "lrc": ".lrc",
}
# Binary containers are rendered, not encoded: the model's input is still text/rows.
BINARY_FORMATS = {"docx": ".docx", "xlsx": ".xlsx", "pdf": ".pdf", "png": ".png"}
FORMAT_EXTENSIONS = {**TEXT_FORMATS, **BINARY_FORMATS}
# A legacy ".doc" is a binary Word container this writer cannot produce; ".docx" is the
# modern format the person opens it with. Measured 2026-11-27: a request for
# "report.doc" came back as "report.md", because the suffix was unknown to the writer.
FORMAT_ALIASES = {"doc": "docx"}
# A rendered document (fonts, zip container, PDF objects) is larger than its text.
MAX_BINARY_BYTES = 5 * 1024 * 1024
MAX_NAME_STEM = 120

# Name allocation is a read-then-write: two chats can both see "note.md" free. One
# process runs the chat loop, so a lock covers it; a second worker would need a
# database constraint instead.
_write_lock = threading.RLock()


class DocumentWriteError(ValueError):
    """A write that was refused; ``code`` is the reason, ``detail`` may name a value."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class WrittenDocument:
    id: str
    filename: str
    size: int
    file_path: str
    absolute_path: str
    version: int = 0
    # What the caller asked for, before an existing file pushed it to "name (2)".
    requested_name: str = ""


def _documents_root() -> str:
    return str(current_app.config.get("DOCUMENTS_FOLDER", "data/documents"))


def _resolve_format(raw_name: str, raw_format: str) -> str:
    """The format key of a write: an explicit argument wins, the name's suffix is next.

    An explicit but unknown format is returned as is, so the caller refuses it; only a
    name-derived suffix falls back to markdown.
    """
    explicit = str(raw_format or "").strip().lower().lstrip(".")
    if explicit:
        return FORMAT_ALIASES.get(explicit, explicit)
    name = str(raw_name or "").strip()
    suffix = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    # The suffix arrives with whatever followed it in the sentence: a request written
    # as "… 27.11.2026.doc" reached the writer as "doc\"", was not recognised, and the
    # file landed as markdown (measured 2026-11-27).
    suffix = re.sub(r"[^a-z0-9]", "", suffix)
    suffix = FORMAT_ALIASES.get(suffix, suffix)
    return suffix if suffix in FORMAT_EXTENSIONS else "md"


def _display_name(name: str, extension: str) -> str:
    """A display name from whatever the model called it: no directory, no control bytes.

    A suffix the caller wrote ("report.pdf" asked for as markdown) is replaced rather
    than doubled; a name without one gets the format's.
    """
    text = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    text = re.sub(r"[\x00-\x1f\x7f]", "", text)
    # A quote inside a name is never part of it: the model wrapped its own name
    # ("process_diagram.svg\""), the suffix stopped looking like a suffix, and the
    # library got `process_diagram.svg".svg` (measured 2026-11-28).
    text = re.sub(r"[\"'\u00ab\u00bb\u201c\u201d\u201e\u2018\u2019]", "", text)
    text = re.sub(r"\s+", " ", text).strip().strip(".")
    stem, suffix = os.path.splitext(text)
    if not suffix or not re.fullmatch(r"\.[A-Za-z0-9]{1,5}", suffix):
        stem = text
    stem = stem[:MAX_NAME_STEM].strip()
    if not stem:
        raise DocumentWriteError("name")
    return f"{stem}{extension}"


def _append_target(user_id: str, name: str, extension: str):
    """The generated document an append may extend, or None when it does not exist.

    Only a document this tool created is eligible: an upload's bytes are shared through
    the content-addressed blob store, so appending to a same-named upload would edit a
    file another user also references.
    """
    wanted = _display_name(name, extension)
    docs = db.get_user_documents(user_id)
    for doc in docs:
        if doc.get("filename") != wanted:
            continue
        # `source` is the whole guard: a generated document never registers a blob, and
        # the column is not even selected for the panel's list (see docs/DOCUMENTS.md).
        if doc.get("source") != "generated":
            raise DocumentWriteError("append_target", wanted)
        return doc
    # The model writes "the journal", the file is a numbered copy: resolve the base
    # only when exactly one document matches it. Several are named back instead of
    # starting another copy (measured 2026-11-29, E12).
    key = _stem_key(wanted)
    if not key:
        return None
    matches = [doc for doc in docs if _stem_key(str(doc.get("filename") or "")) == key]
    if not matches:
        return None
    if len(matches) > 1:
        names = ", ".join(sorted(str(doc.get("filename") or "") for doc in matches)[:8])
        raise DocumentWriteError("ambiguous", names)
    only = matches[0]
    if only.get("source") != "generated":
        raise DocumentWriteError("append_target", str(only.get("filename") or wanted))
    return only


def _refuse_uploaded_name(user_id: str, filename: str) -> None:
    """An upload keeps its name: the assistant writes under a different one.

    Names are first come, first served. A generated document that collides with
    another generated one gets a suffix, but a name an upload already holds is the
    user's file, and silently writing "peoples (2)" next to it would hide the conflict
    from the model that asked for it.
    """
    for doc in db.get_user_documents(user_id):
        if doc.get("filename") == filename and doc.get("source") != "generated":
            raise DocumentWriteError("name_taken", filename)


def _free_name(user_id: str, filename: str) -> str:
    """The name the user does not already have; a generated file never overwrites."""
    taken = {doc.get("filename") for doc in db.get_user_documents(user_id)}
    if filename not in taken:
        return filename
    stem, suffix = os.path.splitext(filename)
    for index in range(2, 100):
        candidate = f"{stem} ({index}){suffix}"
        if candidate not in taken:
            return candidate
    raise DocumentWriteError("name", filename)


def _storage_full(user_id: str, size: int) -> bool:
    """Whether this many more bytes would cross the user's document quota."""
    used = db.get_user_storage_usage(user_id)
    limit = db.get_user_storage_limit(user_id)
    if limit is None:
        limit = int(current_app.config.get("MAX_DOCUMENTS_STORAGE_MB", 500)) * 1024 * 1024
    return used + size > limit


def count_quota_exceeded(user_id: str) -> bool:
    """The document COUNT limit, which the byte limit does not cover.

    Without it a model looping across turns could create thousands of tiny files and
    queue a GPU indexing job for each, all inside the byte budget.
    """
    from app.utils import check_document_quota

    # The language is explicit: without one the helper calls gettext(), whose locale
    # selector reads the request, and its own broad except would report "no quota"
    # instead of checking. Only None-vs-message matters here.
    try:
        return check_document_quota(user_id, lang="en") is not None
    except Exception:  # noqa: BLE001 - an unreadable quota is not a refusal
        return False


def _binary_payload(fmt: str, content: str, rows: list | None, sheets: list | None) -> bytes:
    from app import documents_render

    try:
        if fmt == "docx":
            return documents_render.render_docx(content)
        if fmt == "pdf":
            return documents_render.render_pdf(content)
        return documents_render.render_xlsx(rows=rows, sheets=sheets)
    except documents_render.RenderError as exc:
        raise DocumentWriteError(exc.code, exc.detail) from exc


def _payload(content: str, fmt: str, rows: list[list[str]] | None) -> str:
    if fmt == "csv":
        if not rows:
            # A model that passes content instead of rows gets told which one is needed.
            raise DocumentWriteError("csv_rows" if str(content or "").strip() else "empty")
        if not isinstance(rows, list) or any(not isinstance(row, (list, tuple)) for row in rows):
            raise DocumentWriteError("csv_rows")
        buffer = io.StringIO()
        csv.writer(buffer).writerows(rows)
        return buffer.getvalue()
    if fmt == "json":
        json.loads(content)  # a generated file that does not parse is worse than none
        return content
    if fmt == "svg":
        try:
            validate_svg(content)
        except SvgValidationError as exc:
            raise DocumentWriteError(exc.code, exc.detail) from exc
        return content
    return content


def _render(format_key: str, content: str, rows, sheets, raw_bytes: bytes | None = None) -> bytes:
    """The bytes a document of this format is made of.

    A text format stores what the caller wrote (plus a trailing newline); a container is
    drawn from the same source every time, which is what makes a re-render — and a rollback —
    possible without keeping a copy of the rendered file. A rendered PNG is the one binary
    format that arrives as bytes from the code interpreter rather than from a body.
    """
    if format_key != "csv" and format_key not in BINARY_FORMATS and not str(content or "").strip():
        # An empty body used to reach the format validator and come back as
        # "the SVG is not well-formed XML: no element found" (measured
        # 2026-11-28: the model sent title/desc instead of content). The empty
        # body is the thing to say, and it is the thing the model can fix.
        raise DocumentWriteError("empty")
    if format_key == "png":
        if not raw_bytes:
            raise DocumentWriteError("empty")
        data = bytes(raw_bytes)
        if len(data) > MAX_BINARY_BYTES:
            raise DocumentWriteError("too_large_binary", str(len(data)))
        return data
    if format_key in BINARY_FORMATS:
        data = _binary_payload(format_key, content, rows, sheets)
        if len(data) > MAX_BINARY_BYTES:
            raise DocumentWriteError("too_large_binary", str(len(data)))
        return data
    try:
        payload = _payload(content, format_key, rows)
    except json.JSONDecodeError as exc:
        raise DocumentWriteError("json", str(exc)) from exc
    if not str(payload or "").strip():
        raise DocumentWriteError("empty")
    if not payload.endswith("\n"):
        payload = f"{payload}\n"
    data = payload.encode("utf-8")
    if len(data) > MAX_CONTENT_BYTES:
        raise DocumentWriteError("too_large", str(len(data)))
    return data


_HTML_DOCUMENT_IN_MARKDOWN_RE = re.compile(
    r"```(?:html)?\s*\n\s*(?:<!doctype html|<html\b)", re.IGNORECASE
)
_HTML_BARE_RE = re.compile(r"^\s*(?:<!doctype html|<html\b)", re.IGNORECASE)


def _contains_html_document(content: str) -> bool:
    """Whether a markdown/text body is really an HTML page."""
    body = str(content or "")
    return bool(_HTML_DOCUMENT_IN_MARKDOWN_RE.search(body) or _HTML_BARE_RE.match(body))


def write_document_file(
    user_id: str,
    name: str,
    content: str = "",
    fmt: str = "md",
    rows: list[list[str]] | None = None,
    append: bool = False,
    sheets: list | None = None,
    overwrite: bool = False,
    raw_bytes: bytes | None = None,
) -> WrittenDocument:
    """Store one document, or extend one this tool wrote. Refuses before writing."""
    # Measured: a model mixed the XML pseudo-call into the JSON values —
    # name="scene.svg</parameter><parameter=format>svg" — and the write
    # happily produced "parameter>svg.md". That is not a document name.
    raw_name = str(name or "")
    raw_format = str(fmt or "")
    if any(marker in raw_name or marker in raw_format for marker in ("<parameter=", "</parameter>", "<function=")):
        raise DocumentWriteError("argument_markup")
    # Measured 2026-12-06 (E13): "create page.html" reached the writer as
    # format="md", and the page was stored as a markdown stub. A page is stored
    # only when the format says so; a name that claims .html with another format
    # is the same silent mismatch.
    if raw_name.strip().lower().endswith((".html", ".htm")) and str(raw_format or "").strip().lower() not in ("", "html"):
        raise DocumentWriteError("html_page")
    format_key = _resolve_format(raw_name, raw_format)
    if format_key not in FORMAT_EXTENSIONS:
        raise DocumentWriteError("format", format_key)
    extension = FORMAT_EXTENSIONS[format_key]
    binary = format_key in BINARY_FORMATS

    if append and binary:
        # Appending a PDF or a zip container means rewriting the structure, not
        # writing bytes at the end: that is an edit, not a growing log.
        raise DocumentWriteError("append_binary", format_key)
    if append and format_key == "svg":
        # One SVG is one XML document: a second root would make it unparseable.
        raise DocumentWriteError("append_svg", format_key)
    if format_key in ("md", "txt") and _contains_html_document(content):
        # The same request can arrive under a harmless name; a fenced HTML page
        # inside markdown is still a page, not a document.
        raise DocumentWriteError("html_page")

    data = _render(format_key, content, rows, sheets, raw_bytes=raw_bytes)
    # Appending writes text; a container never reaches it (refused above).
    payload = "" if binary else data.decode("utf-8")

    root = os.path.realpath(_documents_root())
    folder = os.path.join(root, user_id)

    # The lock covers the name choice and the row: two chats can otherwise both see
    # "note.md" free and both keep that name.
    with _write_lock:
        existing = _append_target(user_id, name, extension) if append else None

        if existing is not None:
            absolute = os.path.join(root, existing["file_path"])
            if not os.path.realpath(absolute).startswith(root + os.sep) or not os.path.isfile(absolute):
                raise DocumentWriteError("append_target", existing["filename"])
            grown = os.path.getsize(absolute) + len(data)
            if grown > MAX_APPEND_BYTES:
                raise DocumentWriteError("too_large", str(grown))
            if _storage_full(user_id, len(data)):
                raise DocumentWriteError("quota")
            size_before = os.path.getsize(absolute)
            try:
                with open(absolute, "a", encoding="utf-8", newline="") as handle:
                    handle.write(payload)
                size = os.path.getsize(absolute)
                db.update_document_size(existing["id"], size)
                db.update_user_storage(user_id, len(data))
                if existing.get("index_status") in (db.INDEX_STATUS_INDEXED, db.INDEX_STATUS_INDEXING):
                    db.update_document_index_status(existing["id"], db.INDEX_STATUS_STALE)
            except Exception:
                # The bytes are on disk but the row is not: undo both sides, so the file
                # and the row that describes it never disagree about its size.
                with contextlib.suppress(OSError):
                    os.truncate(absolute, size_before)
                with contextlib.suppress(Exception):
                    db.update_document_size(existing["id"], size_before)
                raise
            logger.info(f"document appended by the assistant: {existing['filename']} (+{len(data)} bytes)")
            return WrittenDocument(
                id=existing["id"],
                filename=existing["filename"],
                size=size,
                file_path=existing["file_path"],
                absolute_path=absolute,
                requested_name=existing["filename"],
            )

        if _storage_full(user_id, len(data)) or count_quota_exceeded(user_id):
            raise DocumentWriteError("quota")

        wanted = _display_name(name, extension)
        if overwrite and not append:
            # A task document step is asked to produce this exact file. When an
            # earlier attempt (or an earlier request) created a generated file
            # with this name, replace it and keep a version instead of writing
            # "name (2)", "name (3)" on every retry (measured 2026-12-07, G02:
            # six copies and no requested file). An upload keeps its name.
            target = next(
                (
                    doc
                    for doc in db.get_user_documents(user_id)
                    if doc.get("filename") == wanted and doc.get("source") == "generated"
                ),
                None,
            )
            if target is not None:
                absolute = os.path.join(root, target["file_path"])
                if not os.path.realpath(absolute).startswith(root + os.sep) or not os.path.isfile(absolute):
                    raise DocumentWriteError("name", wanted)
                old_size = os.path.getsize(absolute)
                delta = len(data) - old_size
                if delta > 0 and _storage_full(user_id, delta):
                    raise DocumentWriteError("quota")
                temp = absolute + ".tmp"
                try:
                    if binary:
                        with open(temp, "wb") as handle:
                            handle.write(data)
                    else:
                        with open(temp, "w", encoding="utf-8", newline="") as handle:
                            handle.write(payload)
                    os.replace(temp, absolute)
                    db.update_document_size(target["id"], len(data))
                    if delta:
                        db.update_user_storage(user_id, delta)
                    if target.get("index_status") in (db.INDEX_STATUS_INDEXED, db.INDEX_STATUS_INDEXING):
                        db.update_document_index_status(target["id"], db.INDEX_STATUS_STALE)
                    version = db.next_document_version(target["id"])
                    db.add_document_version(
                        target["id"],
                        version,
                        format_key,
                        content=content,
                        rows=rows,
                        sheets=sheets,
                        note="replaced by a task",
                    )
                except Exception:
                    with contextlib.suppress(OSError):
                        os.remove(temp)
                    raise
                logger.info(f"document replaced by a task: {wanted} ({len(data)} bytes) for {user_id!r}")
                return WrittenDocument(
                    id=target["id"],
                    filename=wanted,
                    size=len(data),
                    file_path=target["file_path"],
                    absolute_path=absolute,
                    version=version,
                    requested_name=wanted,
                )
        _refuse_uploaded_name(user_id, wanted)
        filename = _free_name(user_id, wanted)
        doc_id = uuid.uuid4().hex
        relative = os.path.join(user_id, f"{doc_id}{extension}")
        absolute = os.path.join(root, relative)
        if not os.path.realpath(absolute).startswith(root + os.sep):
            raise DocumentWriteError("name", filename)

        os.makedirs(folder, exist_ok=True)
        try:
            if binary:
                with open(absolute, "wb") as handle:
                    handle.write(data)
            else:
                with open(absolute, "w", encoding="utf-8", newline="") as handle:
                    handle.write(payload)
            size = os.path.getsize(absolute)
            db.save_document(user_id, doc_id, filename, size, extension, relative, source="generated")
            db.update_document_index_status(doc_id, db.INDEX_STATUS_NOT_INDEXED)
            db.update_user_storage(user_id, size)
            db.add_document_version(
                doc_id, 1, format_key, content=content, rows=rows, sheets=sheets, note="created"
            )
        except Exception:
            # Never let the cleanup replace the error that caused it, and never leave
            # a half-document behind.
            with contextlib.suppress(OSError):
                os.remove(absolute)
            raise

    logger.info(f"document written by the assistant: {filename} ({size} bytes) for {user_id!r}")
    return WrittenDocument(
        id=doc_id,
        filename=filename,
        size=size,
        file_path=relative,
        absolute_path=absolute,
        version=1,
        requested_name=wanted,
    )


def _format_of(doc: dict) -> str:
    key = str(doc.get("file_ext") or "").strip().lower().lstrip(".")
    if key not in FORMAT_EXTENSIONS:
        raise DocumentWriteError("format", key or "?")
    return key


_COPY_SUFFIX_RE = re.compile(r"\s*\(\d+\)$")


def _stem_key(filename: str) -> str:
    """A name's base for a short-name match: no extension, no " (N)" copy suffix."""
    stem = os.path.splitext(str(filename or ""))[0]
    return _COPY_SUFFIX_RE.sub("", stem).strip().casefold()


def _generated_target(user_id: str, target: str) -> dict:
    """A document this assistant wrote, by id or by display name.

    An upload is refused here rather than later: its bytes may be shared with every user the
    document was shared with, so editing it in place would change a copy someone else holds.
    """
    wanted = str(target or "").strip()
    if not wanted:
        raise DocumentWriteError("target_missing")
    doc: dict[str, Any] | None = None
    if len(wanted) == 32 and all(ch in "0123456789abcdef" for ch in wanted.lower()):
        doc = db.get_document(wanted, user_id)
    if doc is None:
        # A display name that happens to look like an id still resolves as a name.
        docs = db.get_user_documents(user_id)
        matches = [item for item in docs if str(item.get("filename") or "") == wanted]
        if not matches:
            folded = wanted.casefold()
            matches = [item for item in docs if str(item.get("filename") or "").casefold() == folded]
        if not matches:
            # A request says "the report", not a numbered copy: match the base of the
            # name. Measured 2026-11-29 (E10): the assistant asked for the file name
            # although the report was in the library. One match resolves; several
            # are named back so the model can ask which one.
            key = _stem_key(wanted)
            if key:
                matches = [item for item in docs if _stem_key(str(item.get("filename") or "")) == key]
        if matches:
            # Two uploads may share a file name (measured 2026-11-29: the same
            # register was uploaded twice), and an upload is never editable. The
            # generated document is the only candidate; if there is none, the
            # refusal says "upload" instead of listing one name twice.
            generated = [item for item in matches if str(item.get("source") or "upload") == "generated"]
            if not generated:
                raise DocumentWriteError("not_generated", str(matches[0].get("filename") or wanted))
            if len(generated) > 1:
                names = ", ".join(sorted(str(item.get("filename") or "") for item in generated)[:8])
                raise DocumentWriteError("ambiguous", names or wanted)
            doc = generated[0]
    if doc is None:
        raise DocumentWriteError("not_found", wanted)
    if str(doc.get("source") or "upload") != "generated":
        raise DocumentWriteError("not_generated", str(doc.get("filename") or wanted))
    return doc


@dataclass(frozen=True)
class ReadDocument:
    """The stored text of a document, bounded, with its version."""

    filename: str
    format: str
    version: int
    text: str
    truncated: bool


def _readable_target(user_id: str, target: str) -> dict:
    """A document the caller may read: their own, or one shared with them.

    Reading is not editing. An upload's bytes may be shared with every viewer and
    are never modified here, so ``_generated_target()`` (which guards every write)
    keeps refusing uploads while this resolver accepts them.
    """
    wanted = str(target or "").strip()
    if not wanted:
        raise DocumentWriteError("target_missing")
    doc: dict[str, Any] | None = None
    if len(wanted) == 32 and all(ch in "0123456789abcdef" for ch in wanted.lower()):
        doc = db.get_readable_document(wanted, user_id)
    if doc is None:
        # A display name that happens to look like an id still resolves as a name.
        # Own documents are searched first; shared ones are appended only when the
        # name is not found there, so a shared copy never shadows the caller's own
        # document of the same name.
        def _matches(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
            found = [item for item in documents if str(item.get("filename") or "") == wanted]
            if not found:
                folded = wanted.casefold()
                found = [item for item in documents if str(item.get("filename") or "").casefold() == folded]
            if not found:
                # The same short-name rule the writer uses: one match resolves,
                # several are named back instead of one being read for another.
                key = _stem_key(wanted)
                if key:
                    found = [item for item in documents if _stem_key(str(item.get("filename") or "")) == key]
            return found

        matches = _matches(db.get_user_documents(user_id))
        if not matches:
            matches = _matches(db.get_user_documents(user_id, include_shared=True))
        if len(matches) > 1:
            names = ", ".join(sorted(str(item.get("filename") or "") for item in matches)[:8])
            raise DocumentWriteError("ambiguous", names or wanted)
        if matches:
            doc = matches[0]
    if doc is None:
        raise DocumentWriteError("not_found", wanted)
    return doc


def resolve_readable_document(user_id: str, target: str) -> dict:
    """Public wrapper for resolving a document the caller may read."""
    return _readable_target(user_id, target)


def _generated_text(doc: dict, wanted: int) -> tuple[str, int]:
    """The newest stored version of a generated document, or its file body."""
    version = 0
    text = ""
    versions = db.get_document_versions(doc["id"])
    row = db.get_document_version(doc["id"], int(versions[0]["version"])) if versions else None
    if row is not None:
        version = int(row.get("version") or 0)
        text = str(row.get("content") or "")
        if not text.strip():
            rows = row.get("rows") or []
            sheets = row.get("sheets") or []
            if rows:
                text = json.dumps(rows, ensure_ascii=False, indent=2)
            elif sheets:
                text = json.dumps(sheets, ensure_ascii=False, indent=2)
    if text.strip():
        return text, version
    # A document written before version history existed: only a text file
    # can be read back; a rendered container has no plain-text body.
    if _format_of(doc) in BINARY_FORMATS:
        raise DocumentWriteError("read_unavailable", str(doc.get("filename") or ""))
    return _text_from_stored_file(doc, wanted), version


def _text_from_stored_file(doc: dict, wanted: int) -> str:
    """Plain text of a document file, contained under the documents root."""
    name = str(doc.get("filename") or "")
    relative = str(doc.get("file_path") or "")
    if not relative:
        raise DocumentWriteError("read_unavailable", name)
    root = os.path.realpath(_documents_root())
    absolute = os.path.join(root, relative)
    if not os.path.realpath(absolute).startswith(root + os.sep):
        raise DocumentWriteError("read_unavailable", name)
    try:
        with open(absolute, encoding="utf-8", errors="replace") as handle:
            return handle.read(wanted + 1)
    except OSError as exc:
        raise DocumentWriteError("read_unavailable", name) from exc


def _uploaded_text(doc: dict, viewer: str) -> str:
    """Text of an uploaded document: indexed chunks first, extraction second.

    Chunks are what retrieval already built and cost one query. A document that
    was never indexed (or whose index is stale) is extracted on demand through the
    same converter the upload path uses. No OCR: a scanned PDF has no text layer,
    and starting a page-render job inside a tool call is not this tool's job.
    """
    name = str(doc.get("filename") or "")
    doc_id = str(doc.get("id") or "")
    owner = str(doc.get("shared_by") or viewer)
    if doc_id:
        try:
            count = db.count_rag_chunks(owner, doc_id)
        except Exception:  # noqa: BLE001 — a missing index is not a failed read
            count = 0
        if count:
            rows = db.get_rag_chunks(owner, [(doc_id, index) for index in range(count)])
            text = "\n\n".join(
                str(rows[(doc_id, index)][0] or "")
                for index in range(count)
                if (doc_id, index) in rows
            )
            if text.strip():
                return text
    relative = str(doc.get("file_path") or "")
    if not relative:
        raise DocumentWriteError("read_unavailable", name)
    root = os.path.realpath(_documents_root())
    absolute = os.path.join(root, relative)
    if not os.path.realpath(absolute).startswith(root + os.sep) or not os.path.isfile(absolute):
        raise DocumentWriteError("read_unavailable", name)
    from app.utils import extract_text_from_file

    try:
        text = extract_text_from_file(absolute) or ""
    except Exception as exc:  # noqa: BLE001 — a broken file is a sentence, not a crash
        raise DocumentWriteError("read_unavailable", name) from exc
    if not text.strip():
        # A scanned PDF has no text layer and never will: reading it means OCR,
        # which runs at indexing time, so the refusal points there instead of
        # ending the turn on "no text" (measured 2026-12-09).
        if absolute.lower().endswith(".pdf"):
            pages = _pdf_page_count(absolute)
            if pages:
                raise DocumentWriteError("scan_no_text", str(pages))
            raise DocumentWriteError("scan_no_text_unknown")
        raise DocumentWriteError("read_unavailable", name)
    return text


def _pdf_page_count(absolute: str) -> int:
    """Pages of a PDF, or 0 when pdfinfo cannot tell."""
    import subprocess

    try:
        result = subprocess.run(["pdfinfo", absolute], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return 0
    match = re.search(r"^Pages:\s+(\d+)", result.stdout, re.MULTILINE)
    return int(match.group(1)) if match else 0


def read_document_text(user_id: str, target: str, limit: int = 20000) -> ReadDocument:
    """The text a document holds, so it can be answered from or edited.

    ``edit_document`` replaces the whole body, so the model has to know what is
    there. Measured 2026-11-29 (E10): with only the file name the assistant
    refused to edit because it could not see the body.

    A generated document is read from its newest version. An upload — the caller's
    own or one shared with them — is read from the text retrieval already indexed,
    or extracted on demand; its bytes are never modified (that stays refused).
    """
    doc = _readable_target(user_id, target)
    if str(doc.get("source") or "upload") == "generated":
        fmt = _format_of(doc)
    else:
        fmt = str(doc.get("file_ext") or "").strip().lower().lstrip(".") or "file"
    try:
        wanted = max(1000, min(int(limit or 20000), 50000))
    except (TypeError, ValueError):
        wanted = 20000
    if str(doc.get("source") or "upload") == "generated":
        text, version = _generated_text(doc, wanted)
    else:
        text, version = _uploaded_text(doc, user_id), 0
    if not text.strip():
        raise DocumentWriteError("read_empty", str(doc.get("filename") or target))
    truncated = len(text) > wanted
    return ReadDocument(
        filename=str(doc.get("filename") or ""),
        format=fmt,
        version=version,
        text=text[:wanted],
        truncated=truncated,
    )


def _replace_document(user_id: str, doc: dict, data: bytes, fmt: str, content, rows, sheets, note: str) -> WrittenDocument:
    """Rewrite a generated document's bytes and record the new state. Caller holds the lock."""
    root = os.path.realpath(_documents_root())
    relative = str(doc.get("file_path") or "")
    absolute = os.path.join(root, relative)
    if not relative or not os.path.realpath(absolute).startswith(root + os.sep) or not os.path.isfile(absolute):
        raise DocumentWriteError("target_missing", str(doc.get("filename") or ""))

    old_size = int(doc.get("file_size") or 0)
    grown = max(0, len(data) - old_size)
    if grown and _storage_full(user_id, grown):
        raise DocumentWriteError("quota")

    temporary = f"{absolute}.tmp-{uuid.uuid4().hex}"
    try:
        with open(temporary, "wb") as handle:
            handle.write(data)
        os.replace(temporary, absolute)
        size = os.path.getsize(absolute)
        db.update_document_size(doc["id"], size)
        db.update_user_storage(user_id, size - old_size)
        if doc.get("index_status") in (db.INDEX_STATUS_INDEXED, db.INDEX_STATUS_INDEXING):
            # The indexed body is the old one; search must not serve it as current.
            db.update_document_index_status(doc["id"], db.INDEX_STATUS_STALE)
        version = db.next_document_version(doc["id"])
        db.add_document_version(
            doc["id"], version, fmt, content=content or "", rows=rows, sheets=sheets, note=note
        )
    finally:
        with contextlib.suppress(OSError):
            os.remove(temporary)

    logger.info(f"document edited by the assistant: {doc.get('filename')} v{version} ({size} bytes)")
    return WrittenDocument(
        id=str(doc["id"]),
        filename=str(doc.get("filename") or ""),
        size=size,
        file_path=relative,
        absolute_path=absolute,
        version=version,
    )


_MARKDOWN_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
_CELL_RE = re.compile(r"^([A-Za-z]+)([1-9][0-9]*)$")
_EDIT_KINDS = ("replace", "heading", "row", "cell")


def _edit_text_value(value: Any, field: str) -> str:
    if isinstance(value, (list, dict)) or value is None:
        raise DocumentWriteError("edit_bad", field)
    return str(value)


def _apply_replace_edit(content: str, op: dict[str, Any]) -> tuple[str, str]:
    find = op.get("find")
    replacement = op.get("replace")
    if not isinstance(find, str) or not find or not isinstance(replacement, str):
        raise DocumentWriteError("edit_bad", "replace")
    count = content.count(find)
    snippet = find.strip().replace("\n", " ")[:60]
    if count == 0:
        raise DocumentWriteError("edit_no_match", snippet)
    if count > 1:
        raise DocumentWriteError("edit_ambiguous", f'{count}: "{snippet}"')
    return content.replace(find, replacement, 1), f'replace "{snippet}"'


def _apply_heading_edit(fmt: str, content: str, op: dict[str, Any]) -> tuple[str, str]:
    if fmt != "md":
        raise DocumentWriteError("edit_kind", f"heading only for md, not {fmt}")
    heading = op.get("heading")
    body = op.get("content", "")
    if not isinstance(heading, str) or not heading.strip() or not isinstance(body, str):
        raise DocumentWriteError("edit_bad", "heading")
    lines = content.splitlines()
    wanted = heading.strip().casefold()
    matches: list[tuple[int, int]] = []
    for index, line in enumerate(lines):
        match = _MARKDOWN_HEADING_RE.match(line)
        if match and match.group(2).strip().casefold() == wanted:
            matches.append((index, len(match.group(1))))
    if not matches:
        raise DocumentWriteError("edit_no_heading", heading.strip()[:80])
    if len(matches) > 1:
        raise DocumentWriteError("edit_ambiguous", f'{len(matches)}: heading "{heading.strip()[:60]}"')
    start, level = matches[0]
    end = len(lines)
    for index in range(start + 1, len(lines)):
        match = _MARKDOWN_HEADING_RE.match(lines[index])
        if match and len(match.group(1)) <= level:
            end = index
            break
    new_lines = lines[: start + 1]
    if body.strip():
        new_lines.extend(body.splitlines())
    if end < len(lines):
        if new_lines and new_lines[-1].strip():
            new_lines.append("")
        new_lines.extend(lines[end:])
    result = "\n".join(new_lines)
    if content.endswith("\n") and not result.endswith("\n"):
        result += "\n"
    return result, f'heading "{heading.strip()[:60]}"'


def _table_sheets_view(fmt: str, rows: Any, sheets: Any, content: str) -> tuple[list[dict[str, Any]], bool]:
    """Working sheet list plus whether the version stored ``sheets`` explicitly."""
    if fmt == "csv":
        if isinstance(rows, list) and rows:
            return [{"name": "Sheet1", "rows": copy.deepcopy(rows)}], False
        if str(content or "").strip():
            parsed = list(csv.reader(io.StringIO(content)))
            if parsed:
                return [{"name": "Sheet1", "rows": parsed}], False
        raise DocumentWriteError("edit_kind", "csv has no rows to edit")
    if isinstance(sheets, list) and sheets:
        work = []
        for index, sheet in enumerate(sheets, 1):
            if not isinstance(sheet, dict) or not isinstance(sheet.get("rows"), list):
                raise DocumentWriteError("bad_sheets")
            work.append({"name": str(sheet.get("name") or f"Sheet{index}"), "rows": copy.deepcopy(sheet["rows"])})
        return work, True
    if isinstance(rows, list) and rows:
        return [{"name": "Sheet1", "rows": copy.deepcopy(rows)}], False
    raise DocumentWriteError("edit_kind", f"{fmt} has no rows to edit")


def _pick_sheet(work: list[dict[str, Any]], op: dict[str, Any], fmt: str) -> dict[str, Any]:
    requested = op.get("sheet")
    if requested is not None and not isinstance(requested, str):
        raise DocumentWriteError("edit_bad", "sheet")
    if fmt == "csv" and requested:
        raise DocumentWriteError("edit_bad", "sheet only for xlsx")
    wanted = str(requested or "").strip()
    if not wanted:
        return work[0]
    for sheet in work:
        if sheet["name"] == wanted:
            return sheet
    folded = wanted.casefold()
    matches = [sheet for sheet in work if sheet["name"].casefold() == folded]
    if len(matches) == 1:
        return matches[0]
    raise DocumentWriteError("edit_no_sheet", wanted[:80])


def _sheet_label(sheet: dict[str, Any], fmt: str, use_sheets: bool) -> str:
    if fmt == "xlsx" and (use_sheets or sheet["name"] != "Sheet1"):
        return f'sheet "{sheet["name"]}", '
    return ""


def _apply_row_edit(
    fmt: str,
    work: list[dict[str, Any]],
    use_sheets: bool,
    op: dict[str, Any],
) -> str:
    sheet = _pick_sheet(work, op, fmt)
    row_number = op.get("row")
    values = op.get("values")
    if isinstance(row_number, bool) or not isinstance(row_number, int):
        raise DocumentWriteError("edit_bad", "row")
    if not isinstance(values, list) or any(isinstance(v, (list, dict)) for v in values):
        raise DocumentWriteError("edit_bad", "row values")
    rows = sheet["rows"]
    if row_number < 1 or row_number > len(rows):
        raise DocumentWriteError("edit_row_range", f"{row_number} (1..{len(rows)})")
    rows[row_number - 1] = [_edit_text_value(v, "row values") for v in values]
    return f"{_sheet_label(sheet, fmt, use_sheets)}row {row_number}"


def _apply_cell_edit(
    fmt: str,
    work: list[dict[str, Any]],
    use_sheets: bool,
    op: dict[str, Any],
) -> str:
    sheet = _pick_sheet(work, op, fmt)
    cell = op.get("cell")
    if not isinstance(cell, str):
        raise DocumentWriteError("edit_bad", "cell")
    match = _CELL_RE.match(cell.strip())
    if not match:
        raise DocumentWriteError("edit_bad", "cell")
    letters, row_text = match.group(1).upper(), match.group(2)
    column = 0
    for char in letters:
        column = column * 26 + (ord(char) - ord("A") + 1)
    row_number = int(row_text)
    rows = sheet["rows"]
    if row_number < 1 or row_number > len(rows):
        raise DocumentWriteError("edit_row_range", f"{row_number} (1..{len(rows)})")
    value = _edit_text_value(op.get("value"), "value")
    target = rows[row_number - 1]
    if not isinstance(target, list):
        target = [target]
        rows[row_number - 1] = target
    if column > len(target):
        target.extend([""] * (column - len(target)))
    target[column - 1] = value
    return f"{_sheet_label(sheet, fmt, use_sheets)}cell {letters}{row_number}"


def apply_targeted_edits(
    fmt: str,
    content: str,
    rows: list | None,
    sheets: list | None,
    edits: list,
) -> tuple[str, list | None, list | None, list[str]]:
    """Apply locator edits to a document state; pure apart from format validation.

    Returns the new content/rows/sheets plus a short description per edit. Raises
    :class:`DocumentWriteError` when a locator is missing, ambiguous or wrong for the format.
    """
    if not isinstance(edits, list) or not edits:
        raise DocumentWriteError("edit_bad", "edits")
    content_text = str(content or "")
    work_rows = rows
    work_sheets = sheets
    table_loaded = False
    table_view: list[dict[str, Any]] = []
    use_sheets = False
    targeted_table = fmt in ("csv", "xlsx")
    descriptors: list[str] = []

    for op in edits:
        if not isinstance(op, dict):
            raise DocumentWriteError("edit_bad", "edit must be an object")
        kind = op.get("kind")
        if kind not in _EDIT_KINDS:
            raise DocumentWriteError("edit_bad", f"unknown kind {kind!r}")
        if kind == "replace":
            if targeted_table:
                raise DocumentWriteError("edit_kind", f"replace not for {fmt}; use row or cell")
            content_text, label = _apply_replace_edit(content_text, op)
            descriptors.append(label)
        elif kind == "heading":
            content_text, label = _apply_heading_edit(fmt, content_text, op)
            descriptors.append(label)
        elif kind in ("row", "cell"):
            if not targeted_table:
                raise DocumentWriteError("edit_kind", f"{kind} only for csv or xlsx, not {fmt}")
            if not table_loaded:
                table_view, use_sheets = _table_sheets_view(fmt, work_rows, work_sheets, content_text)
                table_loaded = True
            if kind == "row":
                descriptors.append(_apply_row_edit(fmt, table_view, use_sheets, op))
            else:
                descriptors.append(_apply_cell_edit(fmt, table_view, use_sheets, op))
        else:  # pragma: no cover — guarded by _EDIT_KINDS
            raise DocumentWriteError("edit_bad", str(kind))

    if targeted_table and table_loaded:
        content_text = ""
        if fmt == "csv":
            work_rows = table_view[0]["rows"]
            work_sheets = None
        elif use_sheets:
            work_rows = None
            work_sheets = table_view
        else:
            work_rows = table_view[0]["rows"]
            work_sheets = None
    return content_text, work_rows, work_sheets, descriptors


def _latest_generated_state(doc: dict) -> tuple[str, list | None, list | None]:
    versions = db.get_document_versions(doc["id"])
    if versions:
        row = db.get_document_version(doc["id"], int(versions[0]["version"]))
        if row is not None:
            return str(row.get("content") or ""), row.get("rows"), row.get("sheets")
    if _format_of(doc) in BINARY_FORMATS:
        raise DocumentWriteError("read_unavailable", str(doc.get("filename") or ""))
    return _text_from_stored_file(doc, MAX_CONTENT_BYTES), None, None


def apply_document_edits(
    user_id: str,
    target: str,
    edits: list,
) -> tuple[WrittenDocument, list[str]]:
    """Apply targeted locator edits to a generated document and keep the old state as a version."""
    with _write_lock:
        doc = _generated_target(user_id, target)
        fmt = _format_of(doc)
        if fmt == "png":
            raise DocumentWriteError("edit_kind", "png")
        content, rows, sheets = _latest_generated_state(doc)
        new_content, new_rows, new_sheets, descriptors = apply_targeted_edits(
            fmt, content, rows, sheets, edits
        )
        data = _render(fmt, new_content, new_rows, new_sheets)
        note = "edited: " + "; ".join(descriptors)
        written = _replace_document(user_id, doc, data, fmt, new_content, new_rows, new_sheets, note)
        return written, descriptors


def edit_document_file(
    user_id: str,
    target: str,
    content: str = "",
    rows: list[list[str]] | None = None,
    sheets: list | None = None,
    note: str = "",
) -> WrittenDocument:
    """Replace the body of a document this assistant wrote; the format never changes."""
    with _write_lock:
        doc = _generated_target(user_id, target)
        fmt = _format_of(doc)
        if fmt == "png":
            raise DocumentWriteError("edit_kind", "png")
        data = _render(fmt, content, rows, sheets)
        return _replace_document(user_id, doc, data, fmt, content, rows, sheets, note or "edited")


def restore_document_version(
    user_id: str, target: str, version: int | None = None
) -> WrittenDocument:
    """Bring back an earlier state as a new version.

    History stays append-only: a rollback writes version N+1 with the old body, so undoing a
    rollback is another rollback rather than a lost row.
    """
    with _write_lock:
        doc = _generated_target(user_id, target)
        fmt = _format_of(doc)
        if fmt == "png":
            raise DocumentWriteError("edit_kind", "png")
        history = db.get_document_versions(doc["id"])
        if version is None:
            if len(history) < 2:
                raise DocumentWriteError("no_versions", str(doc.get("filename") or ""))
            version = int(history[1]["version"])
        try:
            chosen = int(version)
        except (TypeError, ValueError) as exc:
            raise DocumentWriteError("version_not_found", str(version)) from exc
        row = db.get_document_version(doc["id"], chosen)
        if row is None:
            raise DocumentWriteError("version_not_found", str(version))
        row_format = str(row.get("format") or fmt)
        if row_format != fmt:
            raise DocumentWriteError("format", row_format)
        data = _render(fmt, row.get("content") or "", row.get("rows"), row.get("sheets"))
        return _replace_document(
            user_id,
            doc,
            data,
            fmt,
            row.get("content") or "",
            row.get("rows"),
            row.get("sheets"),
            f"restored from v{chosen}",
        )
