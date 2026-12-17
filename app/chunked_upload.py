# app/chunked_upload.py
"""Receive a large clip in pieces, then hand the assembled file to the converter.

A phone clip of a few minutes can be gigabytes, while a request body is capped at
`MAX_CONTENT_LENGTH_MB`. The browser therefore sends 8 MB pieces into a
directory of its own and a final message references the upload id; the assembled
file is re-encoded by :mod:`app.video_prepare` (768 px, cut at the ceiling) and
only the small result is stored — the quota is charged for that, not for the
original.

The pieces live under ``<UPLOAD_FOLDER>/.chunks/<uuid>/`` and are ours, not the
person's library: a stale directory is removed by age on the next init, and a
finished one is removed by the caller after the clip has been prepared.
"""

from __future__ import annotations

import json
import shutil
import time
import uuid
from pathlib import Path

CHUNK_SIZE = 8 * 1024 * 1024
STALE_AFTER_S = 6 * 3600
META = "meta.json"
DATA = "data.part"


def _root(upload_folder: str) -> Path:
    return Path(upload_folder) / ".chunks"


def _owned_dir(upload_folder: str, upload_id: str) -> Path | None:
    """The directory of ``upload_id`` when it is a real id inside the chunk root."""
    try:
        uuid.UUID(str(upload_id), version=4)
    except (ValueError, TypeError):
        return None
    root = _root(upload_folder).resolve()
    folder = (root / str(upload_id)).resolve()
    if root not in folder.parents:
        return None
    return folder if folder.is_dir() else None


def _write_meta(folder: Path, meta: dict) -> None:
    (folder / META).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def cleanup_stale(upload_folder: str, now: float | None = None) -> int:
    """Remove chunk directories older than ``STALE_AFTER_S``; returns the count."""
    root = _root(upload_folder)
    if not root.is_dir():
        return 0
    moment = now if now is not None else time.time()
    removed = 0
    for folder in root.iterdir():
        if not folder.is_dir():
            continue
        try:
            age = moment - folder.stat().st_mtime
        except OSError:
            continue
        if age > STALE_AFTER_S:
            shutil.rmtree(folder, ignore_errors=True)
            removed += 1
    return removed


def create_upload(
    upload_folder: str,
    *,
    user_id: str,
    filename: str,
    declared_size: int,
    content_type: str = "video/mp4",
) -> str:
    """Start an upload; returns its id. Raises ValueError on an impossible one."""
    if declared_size <= 0:
        raise ValueError("empty upload")
    root = _root(upload_folder)
    root.mkdir(parents=True, exist_ok=True)
    cleanup_stale(upload_folder)
    free = shutil.disk_usage(str(root)).free
    if free < declared_size + 1024 * 1024 * 1024:
        raise ValueError("not enough disk space")
    upload_id = str(uuid.uuid4())
    folder = root / upload_id
    folder.mkdir()
    _write_meta(
        folder,
        {
            "user_id": user_id,
            "filename": str(filename or "clip.mp4")[:200],
            "content_type": content_type or "video/mp4",
            "declared": int(declared_size),
            "received": 0,
            "chunks": 0,
            "created": time.time(),
        },
    )
    (folder / DATA).touch()
    return upload_id


def _meta(folder: Path) -> dict | None:
    try:
        return dict(json.loads((folder / META).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def append_chunk(
    upload_folder: str, upload_id: str, index: int, user_id: str, piece: bytes, max_bytes: int
) -> int:
    """Append one piece; returns the bytes received so far. Raises ValueError."""
    folder = _owned_dir(upload_folder, upload_id)
    if folder is None:
        raise ValueError("unknown upload")
    meta = _meta(folder)
    if meta is None or meta.get("user_id") != user_id:
        raise ValueError("unknown upload")
    if len(piece) > max_bytes:
        raise ValueError("chunk too large")
    if index != int(meta.get("chunks", 0)):
        raise ValueError("out of order chunk")
    received = int(meta.get("received", 0)) + len(piece)
    if received > int(meta.get("declared", 0)):
        raise ValueError("upload is larger than declared")
    with open(folder / DATA, "ab") as handle:
        handle.write(piece)
    meta["received"] = received
    meta["chunks"] = int(meta.get("chunks", 0)) + 1
    _write_meta(folder, meta)
    return received


def finish_upload(upload_folder: str, upload_id: str, user_id: str) -> tuple[Path, str, str] | None:
    """The assembled file (path, filename, content type) when every byte arrived."""
    folder = _owned_dir(upload_folder, upload_id)
    if folder is None:
        return None
    meta = _meta(folder)
    data = folder / DATA
    if meta is None or meta.get("user_id") != user_id or not data.is_file():
        return None
    if int(meta.get("received", 0)) != int(meta.get("declared", 0)):
        return None
    return data, str(meta.get("filename") or "clip.mp4"), str(meta.get("content_type") or "video/mp4")


def discard_upload(upload_folder: str, upload_id: str, user_id: str) -> None:
    """Remove an upload the caller owns, finished or not."""
    folder = _owned_dir(upload_folder, upload_id)
    if folder is None:
        return
    meta = _meta(folder)
    if meta is not None and meta.get("user_id") != user_id:
        return
    shutil.rmtree(folder, ignore_errors=True)


def assemble_dir(upload_folder: str, upload_id: str, user_id: str) -> Path | None:
    """Where the pieces of a finished upload live, for in-place preparation."""
    finished = finish_upload(upload_folder, upload_id, user_id)
    return finished[0] if finished else None


def free_space_mb(upload_folder: str) -> int:
    try:
        return int(shutil.disk_usage(upload_folder).free / (1024 * 1024))
    except OSError:
        return 0


__all__ = [
    "CHUNK_SIZE",
    "append_chunk",
    "assemble_dir",
    "cleanup_stale",
    "create_upload",
    "discard_upload",
    "finish_upload",
    "free_space_mb",
]
