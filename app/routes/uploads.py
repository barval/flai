# app/routes/uploads.py
"""Chunked upload of a clip too large for one request body.

The browser posts a header, then 8 MB pieces, then sends the chat message with
the upload id. Only the re-encoded copy is stored (see app/video_prepare.py), so
the storage quota is charged for the small file rather than for the original.
"""

from __future__ import annotations

from flask import Blueprint, current_app, jsonify, request, session
from flask_babel import gettext as _

from app import chunked_upload
from app.media_probe import is_video_container

bp = Blueprint("uploads", __name__)


def _login() -> str | None:
    return session.get("login")


@bp.route("/api/uploads/init", methods=["POST"])
def upload_init():
    user_id = _login()
    if not user_id:
        return jsonify({"error": _("Not authorized"), "session_expired": True}), 401
    body = request.get_json(silent=True) or {}
    name = str(body.get("filename") or "")
    content_type = str(body.get("type") or "video/mp4")
    try:
        declared = int(body.get("size") or 0)
    except (TypeError, ValueError):
        declared = 0
    limit_mb = int(current_app.config.get("MAX_CHUNKED_UPLOAD_MB", 2048) or 0)
    if declared <= 0 or declared > limit_mb * 1024 * 1024:
        return jsonify({"error": _("Uploaded file is too large")}), 413
    if not (content_type.startswith("video/") or is_video_container(content_type, name)):
        return jsonify({"error": _("Only a video can be uploaded in pieces")}), 400
    try:
        upload_id = chunked_upload.create_upload(
            current_app.config["UPLOAD_FOLDER"],
            user_id=user_id,
            filename=name,
            declared_size=declared,
            content_type=content_type,
        )
    except ValueError:
        return jsonify({"error": _("Not enough free space for the upload")}), 507
    return jsonify(
        {
            "upload_id": upload_id,
            "chunk_size": chunked_upload.CHUNK_SIZE,
            "expires_in": chunked_upload.STALE_AFTER_S,
        }
    )


@bp.route("/api/uploads/<upload_id>/chunk", methods=["POST"])
def upload_chunk(upload_id: str):
    user_id = _login()
    if not user_id:
        return jsonify({"error": _("Not authorized"), "session_expired": True}), 401
    try:
        index = int(request.args.get("index", ""))
    except (TypeError, ValueError):
        return jsonify({"error": _("Missing chunk index")}), 400
    piece = request.get_data(cache=False)
    try:
        received = chunked_upload.append_chunk(
            current_app.config["UPLOAD_FOLDER"],
            upload_id,
            index,
            user_id,
            piece,
            chunked_upload.CHUNK_SIZE,
        )
    except ValueError as exc:
        message = _("The upload piece was refused: {reason}").format(reason=str(exc))
        return jsonify({"error": message}), 400
    return jsonify({"received": received})


@bp.route("/api/uploads/<upload_id>", methods=["DELETE"])
def upload_cancel(upload_id: str):
    user_id = _login()
    if not user_id:
        return jsonify({"error": _("Not authorized"), "session_expired": True}), 401
    chunked_upload.discard_upload(current_app.config["UPLOAD_FOLDER"], upload_id, user_id)
    return jsonify({"status": "cancelled"})
