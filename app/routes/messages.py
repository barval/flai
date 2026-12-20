# app/routes/messages.py
import base64
import json
import mimetypes
import os
import re

from flask import Blueprint, current_app, jsonify, request, session
from flask_babel import force_locale
from flask_babel import gettext as _

from app import db, limiter
from app.database import get_db
from app.utils import (
    resize_image_if_needed,
    save_uploaded_file,
    validate_session_ownership,
)

bp = Blueprint("messages", __name__, url_prefix="/api")




# Extensions a person's video file carries. A browser voice recording is webm/
# ogg, or an audio-only mp4 (Safari); a real .mp4/.mov/.mkv is a video even when
# the OS labelled it audio/mp4. Measured 2026-12-14: a 19 MB cartoon sent from a
# phone was stored as audio and only transcribed, because the probe returned no
# answer and the fallback trusted the audio MIME.
VIDEO_FIRST_EXTENSIONS = frozenset(
    {".mp4", ".m4v", ".mov", ".mkv", ".avi", ".mpg", ".mpeg", ".3gp", ".ts", ".flv", ".wmv"}
)


def _is_video_attachment(file_type: str, file_name: str, data: bytes) -> bool:
    """Is this part a clip rather than an audio file?

    A browser may label an `.mp4` as `audio/mp4`, and Whisper can read the sound
    of any container, so the MIME type is not enough. The probe decides; when it
    cannot (no ffprobe, unreadable file) the MIME type is the fallback.
    """
    from app.media_probe import has_video_stream, is_video_container

    if not is_video_container(file_type, file_name):
        return False
    probed = has_video_stream(data, file_name)
    if probed is None:
        ext = os.path.splitext(file_name or "")[1].lower()
        return file_type.startswith("video/") or ext in VIDEO_FIRST_EXTENSIONS
    return probed


def _part_bytes(value: str | bytes | None) -> bytes:
    """The bytes of a stored part: the chat and the API send base64 text."""
    if isinstance(value, bytes):
        return value
    text = str(value or "")
    if text.startswith("data:") and "," in text:
        text = text.split(",", 1)[1]
    try:
        return base64.b64decode(text)
    except (ValueError, TypeError):
        return b""


def _lone_clip_stays_video(video_part: dict[str, str | None]) -> bool:
    """A lone video file is analysed, not demoted to a voice note.

    Only a browser recording (webm/ogg, or an audio-only container) is a voice
    message when it arrives alone. Measured 2026-12-14: a 19 MB .mp4 cartoon was
    demoted to audio and only transcribed, so the frames were never looked at.
    """
    from app.media_probe import has_video_stream

    ext = os.path.splitext(str(video_part.get("name") or ""))[1].lower()
    if ext not in VIDEO_FIRST_EXTENSIONS:
        return False
    return has_video_stream(_part_bytes(video_part.get("data")), str(video_part.get("name") or "")) is not False


def _corpus_doc_ids(raw, user_id: str) -> list[str]:
    """The Documents-panel snapshot sent with a chat message.

    The client sends the ticked document ids (a JSON string in multipart, a
    list in JSON). Only the user's own documents survive: a forged id must not
    widen or redirect the search scope.
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except (TypeError, ValueError):
            return []
    if not isinstance(raw, list):
        return []
    wanted = [str(value) for value in raw if value]
    if not wanted:
        return []
    from app.db import get_user_documents

    owned = {str(doc["id"]) for doc in (get_user_documents(user_id, include_shared=True) or []) if doc.get("id")}
    return [doc_id for doc_id in wanted if doc_id in owned]


@bp.route("/sessions/<session_id>/messages", methods=["GET"])
def api_get_messages(session_id):
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401

    # Security: Verify session belongs to user
    if not validate_session_ownership(session_id, session["login"]):
        current_app.logger.warning(f"User {session['login']} attempted to access messages in session {session_id}")
        return jsonify({"error": _("Session not found")}), 404

    # Get pagination parameters
    since = request.args.get("since")
    try:
        limit = int(request.args.get("limit", 100))
        offset = int(request.args.get("offset", 0))
    except (ValueError, TypeError):
        limit = 100
        offset = 0

    # Enforce reasonable limits
    limit = min(limit, 200)  # Max 200 messages at once
    offset = max(offset, 0)  # No negative offset

    since = request.args.get("since")
    view = db.get_session_branch_view(session_id, since=since, limit=limit, offset=offset)
    return jsonify(
        {
            "messages": view["messages"],
            "active_leaf_id": view.get("active_leaf_id"),
            "limit": limit,
            "offset": offset,
            "has_more": len(view["messages"]) >= limit,
        }
    )


@bp.route("/session", methods=["GET"])
def session_state():
    """Is this browser still signed in?

    The chat polls this while the page is open, so an expiry is discovered the
    moment it happens instead of when the user presses Send: the typed message
    is then saved and the browser leaves for the login page. The answer matches
    every other /api route — 401 with ``session_expired`` — so one handler works
    for the poll and for a send that loses the race.
    """
    if "login" not in session:
        return jsonify({"error": _("Not authorized"), "session_expired": True}), 401
    return jsonify({"login": session["login"], "session_expired": False})


def _web_send_rate_limit() -> str:
    return str(current_app.config.get("WEB_SEND_RATE_LIMIT", "30 per minute;600 per hour"))


@bp.route("/send_message", methods=["POST"])
@limiter.limit(_web_send_rate_limit, key_func=lambda: session.get("login") or request.remote_addr)  # type: ignore[arg-type, return-value]
def send_message():
    current_app.logger.info("=" * 50)
    current_app.logger.info("send_message: START PROCESSING")

    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401

    user_id = session["login"]
    user_class = session.get("service_class", 2)
    session_id = session.get("current_session")

    # Read session_id from request body (sent by client for multi-tab safety)
    body_session_id = None
    if request.is_json:
        body_session_id = request.json.get("session_id")
    elif request.content_type and "multipart/form-data" in request.content_type:
        body_session_id = request.form.get("session_id")

    # Validate body_session_id: must be a valid UUID owned by this user
    if body_session_id:
        try:
            import uuid

            uuid.UUID(body_session_id, version=4)
            with db.get_db() as conn:
                c = conn.cursor()
                c.execute(
                    "SELECT id FROM chat_sessions WHERE id = %s AND user_id = %s",
                    (body_session_id, user_id),
                )
                if c.fetchone():
                    session_id = body_session_id
                    session["current_session"] = session_id
        except (ValueError, Exception):
            pass  # Invalid UUID or DB error — fall back to Flask session

    # Verify session exists — fall back to latest if current was deleted (multi-tab race)
    if session_id:
        with db.get_db() as conn:
            c = conn.cursor()
            c.execute(
                "SELECT id FROM chat_sessions WHERE id = %s AND user_id = %s",
                (session_id, user_id),
            )
            if not c.fetchone():
                c.execute(
                    "SELECT id FROM chat_sessions WHERE user_id = %s ORDER BY updated_at DESC LIMIT 1",
                    (user_id,),
                )
                latest = c.fetchone()
                if latest:
                    session_id = latest["id"]
                    session["current_session"] = session_id

    if not session_id:
        session_id = db.create_session(user_id, lang=session.get("language", "ru"))
        session["current_session"] = session_id

    message_text = ""
    file_data = None
    file_type = None
    file_name = None
    voice_record = False
    voice_file_data = None
    voice_file_type = None
    voice_file_name = None
    # Multi-attachment: every "file" part in order (frontend sends the legacy
    # single slot first, then the multi-queue).
    extra_images: list[dict[str, str | None]] = []
    audio_parts: list[dict[str, str | int]] = []
    doc_part: dict[str, str | None] | None = None
    video_part: dict[str, str | None] | None = None
    prepared_clip = None

    if request.content_type and "multipart/form-data" in request.content_type:
        message_text = request.form.get("message", "")
        uploads = [f for f in request.files.getlist("file") if f and f.filename]
        max_chat_images = current_app.config.get("MAX_CHAT_IMAGES", 4)
        for upload in uploads:
            file_bytes = upload.read()
            part_size = len(file_bytes)
            part_data = base64.b64encode(file_bytes).decode("utf-8")
            part_type = upload.content_type or mimetypes.guess_type(upload.filename)[0] or "application/octet-stream"
            part_name = upload.filename

            from app.utils import check_upload_quota

            quota_error = check_upload_quota(user_id, part_size)
            if quota_error:
                return jsonify({"error": quota_error}), 413

            if part_type.startswith("image/"):
                if len(extra_images) >= max_chat_images:
                    lang_hdr = session.get("language", "ru")
                    with force_locale(lang_hdr):
                        error_text = _("max_images_reached").format(max=max_chat_images)
                    return jsonify({"error": error_text}), 400
                extra_images.append({"data": part_data, "type": part_type, "name": part_name, "size": part_size})
            elif _is_video_attachment(part_type, part_name, file_bytes):
                # A clip is not an audio file, even though Whisper can read its
                # sound and a browser may call an .mp4 `audio/mp4`. Measured
                # 2026-12-02: a clip attached with a song was transcribed as
                # audio, so the request became a generation instead of a mux.
                limit_mb = current_app.config["MAX_DOCUMENT_SIZE_MB"]
                if part_size > limit_mb * 1024 * 1024:
                    return jsonify({"error": _("Maximum file size {max_size} MB").format(max_size=limit_mb)}), 400
                if video_part is not None:
                    lang_hdr = session.get("language", "ru")
                    with force_locale(lang_hdr):
                        error_text = _("Multiple documents are not supported in one message")
                    return jsonify({"error": error_text}), 400
                # Keep the bytes, not their base64: a clip is re-encoded below
                # before anything is stored, and a 128 MB base64 string is a
                # second copy of the file in memory for nothing.
                video_part = {"raw": file_bytes, "type": part_type, "name": part_name, "size": part_size}
            elif current_app.modules["audio"].is_audio_file(part_type, part_name):
                # Per-part size check: an oversized audio file must not slip
                # through because another attachment of the message is small.
                limit_mb = current_app.config["MAX_SOUNDTRACK_SIZE_MB"]
                if part_size > limit_mb * 1024 * 1024:
                    return jsonify({"error": _("Maximum file size {max_size} MB").format(max_size=limit_mb)}), 400
                if part_type.startswith("video/") and current_app.modules["audio"].is_audio_file(part_type, part_name):
                    part_type = "audio/" + part_type.split("/", 1)[1]
                audio_parts.append({"data": part_data, "type": part_type, "name": part_name, "size": part_size, "role": "file"})
                # The first audio keeps the legacy single-slot semantics
                if file_data is None:
                    file_data = part_data
                    file_type = part_type
                    file_name = part_name
            elif part_type.startswith("video/"):
                # A video MIME the probe could not decide about: nothing indexes
                # it, so it is kept as the message's clip, never as a document.
                limit_mb = current_app.config["MAX_DOCUMENT_SIZE_MB"]
                if part_size > limit_mb * 1024 * 1024:
                    return jsonify({"error": _("Maximum file size {max_size} MB").format(max_size=limit_mb)}), 400
                if video_part is not None:
                    lang_hdr = session.get("language", "ru")
                    with force_locale(lang_hdr):
                        error_text = _("Multiple documents are not supported in one message")
                    return jsonify({"error": error_text}), 400
                video_part = {"raw": file_bytes, "type": part_type, "name": part_name, "size": part_size}
            else:
                # document (PDF/DOCX/...) — one per message
                if doc_part is not None:
                    lang_hdr = session.get("language", "ru")
                    with force_locale(lang_hdr):
                        error_text = _("Multiple documents are not supported in one message")
                    return jsonify({"error": error_text}), 400
                doc_part = {"data": part_data, "type": part_type, "name": part_name, "size": part_size}

        # Legacy single slot: first image becomes file_data (keeps display,
        # download and the combined voice+image path working), the rest of the
        # images travel in extra_images.
        if extra_images and file_data is None:
            first = extra_images.pop(0)
            file_data = first["data"]
            file_type = first["type"]
            file_name = first["name"]

        voice_record = request.form.get("voice_record") == "true"

        # Read voice file when both image + voice are sent together
        voice_file_data = None
        voice_file_type = None
        voice_file_name = None
        if "voice" in request.files:
            vfile = request.files["voice"]
            if vfile and vfile.filename:
                vbytes = vfile.read()
                limit_mb = current_app.config["MAX_VOICE_SIZE_MB"]
                if len(vbytes) > limit_mb * 1024 * 1024:
                    return jsonify({"error": _("Maximum file size {max_size} MB").format(max_size=limit_mb)}), 400
                voice_file_data = base64.b64encode(vbytes).decode("utf-8")
                voice_file_type = vfile.content_type or mimetypes.guess_type(vfile.filename)[0] or "audio/webm"
                # A microphone recording arrives as video/webm (MediaRecorder's
                # default container) although it carries no video track; stored
                # as-is, the chat drew a narrow <video> instead of the player.
                if voice_file_type.startswith("video/") and current_app.modules["audio"].is_audio_file(
                    voice_file_type, vfile.filename
                ):
                    voice_file_type = "audio/" + voice_file_type.split("/", 1)[1]
                voice_file_name = vfile.filename

        # A clip is stored at a usable size, not at the size the phone recorded:
        # the stored copy is what the stills and the transcript come from, and
        # it is what the quota is charged for. The original bytes are only held
        # in memory here and are not kept.
        if video_part is not None:
            from app.video_prepare import prepare_bytes

            raw_clip = video_part.pop("raw", b"")
            prepared_clip = prepare_bytes(
                raw_clip,
                suffix=os.path.splitext(str(video_part.get("name") or "clip.mp4"))[1] or ".mp4",
                target_mb=int(current_app.config.get("VIDEO_UPLOAD_TARGET_MB", 25) or 25),
                max_width=int(current_app.config.get("VIDEO_UPLOAD_MAX_WIDTH", 768) or 768),
                max_seconds=int(current_app.config.get("VIDEO_UPLOAD_MAX_SECONDS", 1800) or 0),
            )
            if prepared_clip is not None:
                video_part["data"] = base64.b64encode(prepared_clip.data).decode("utf-8")
                if prepared_clip.compressed:
                    # The stored copy is an mp4 now; an untouched clip keeps the
                    # container the browser sent.
                    video_part["type"] = prepared_clip.file_type
                    video_part["name"] = os.path.splitext(str(video_part["name"]))[0] + ".mp4"
                video_part["size"] = prepared_clip.size
            else:
                # The re-encode failed: store what arrived rather than lose it.
                video_part["data"] = base64.b64encode(raw_clip).decode("utf-8")

        # A clip that comes alone is a recording: its sound is what the message
        # asks about ("what does the person say?"). Only a clip that accompanies
        # an audio file is the visual half of a mux, so a lone one keeps the
        # historical transcription route. The MIME type cannot decide this: a
        # generated clip is an `.mp4` with no soundtrack at all (measured
        # 2026-12-11), so the demotion asks the file, and a soundless clip stays
        # a clip for the stills path.
        lone_clip = video_part is not None and not audio_parts and not voice_file_data
        if lone_clip and current_app.modules["audio"].is_audio_file(video_part["type"], video_part["name"]):
            from app.media_probe import has_audio_stream

            if _lone_clip_stays_video(video_part):
                # Keep the picture: the stills path transcribes the sound too.
                if str(video_part["type"]).startswith("audio/"):
                    video_part["type"] = "video/" + str(video_part["type"]).split("/", 1)[1]
            else:
                soundless = has_audio_stream(_part_bytes(video_part["data"]), str(video_part["name"])) is False
                if not soundless:
                    demoted = dict(video_part)
                    demoted["role"] = "file"
                    if str(demoted["type"]).startswith("video/"):
                        demoted["type"] = "audio/" + str(demoted["type"]).split("/", 1)[1]
                    audio_parts.append(demoted)
                    if file_data is None:
                        file_data = demoted["data"]
                        file_type = demoted["type"]
                        file_name = demoted["name"]
                    video_part = None

        # One voice message plus audio files, this many audio items in total:
        # beyond the cap the message is refused instead of silently dropping a
        # file, and every transcript would be attributed to the wrong audio.
        max_chat_audio = current_app.config.get("MAX_CHAT_AUDIO", 4)
        if len(audio_parts) + (1 if voice_file_data else 0) > max_chat_audio:
            lang_hdr = session.get("language", "ru")
            with force_locale(lang_hdr):
                error_text = _("max_audio_reached").format(max=max_chat_audio)
            return jsonify({"error": error_text}), 400
    else:
        try:
            data = request.get_json()
            if data:
                message_text = data.get("message", "")
                upload_id = str(data.get("upload_id") or "").strip()
                if upload_id:
                    # A clip too large for one body arrived in 8 MB pieces. Only
                    # its prepared (768 px, cut) copy is stored and charged.
                    from app.chunked_upload import discard_upload, finish_upload
                    from app.utils import check_upload_quota
                    from app.video_prepare import prepare_clip

                    upload_folder = current_app.config["UPLOAD_FOLDER"]
                    finished = finish_upload(upload_folder, upload_id, user_id)
                    if finished is None:
                        return jsonify(
                            {"error": _("The upload has expired; attach the clip again.")}
                        ), 400
                    assembled, clip_name, clip_type = finished
                    prepared_clip = prepare_clip(
                        str(assembled),
                        target_mb=int(current_app.config.get("VIDEO_UPLOAD_TARGET_MB", 25) or 25),
                        max_width=int(current_app.config.get("VIDEO_UPLOAD_MAX_WIDTH", 768) or 768),
                        max_seconds=int(current_app.config.get("VIDEO_UPLOAD_MAX_SECONDS", 1800) or 0),
                    )
                    discard_upload(upload_folder, upload_id, user_id)
                    if prepared_clip is None:
                        return jsonify({"error": _("The attached video could not be read.")}), 400
                    quota_error = check_upload_quota(user_id, prepared_clip.size)
                    if quota_error:
                        return jsonify({"error": quota_error}), 413
                    video_part = {
                        "data": base64.b64encode(prepared_clip.data).decode("utf-8"),
                        "type": prepared_clip.file_type if prepared_clip.compressed else clip_type,
                        "name": (
                            os.path.splitext(clip_name)[0] + ".mp4" if prepared_clip.compressed else clip_name
                        ),
                        "size": prepared_clip.size,
                    }
        except (json.JSONDecodeError, TypeError):
            # Fallback to form data if JSON parsing fails
            message_text = request.form.get("message", "")

    if not message_text and not file_data and doc_part is None and video_part is None:
        return jsonify({"error": "⚠️ " + _("Empty message")}), 400

    response_style = session.get("response_style", "neutral")

    # Optional search scope for the RAG step: folder and upload dates. It is
    # resolved to document ids here, so queued and re-queued tasks carry a plain
    # list and never depend on folders changing later.
    form_payload = request.form if request.form else (request.get_json(silent=True) or {})
    scope: dict = {}
    if "filter_folder" in form_payload:
        scope["folder"] = form_payload.get("filter_folder")
    if form_payload.get("filter_from"):
        scope["from"] = form_payload.get("filter_from")
    if form_payload.get("filter_to"):
        scope["to"] = form_payload.get("filter_to")
    scope_docs = None
    if scope:
        from app.rag_filters import resolve_scope

        scope_docs = resolve_scope(user_id, scope)

    # The ticked Documents-panel snapshot. It is not a filter: the chat RAG
    # searches exactly these documents (plus any attachment of this message).
    corpus_ids = _corpus_doc_ids(form_payload.get("doc_ids"), user_id)

    request_type = "text"
    # A microphone recording is always transcribed. An attached audio file is a
    # soundtrack when the message is a video request (a clip or a still image with
    # no text of its own); with typed text the router decides, so the file is
    # transcribed and its path travels along for a video intent.
    from app.media_route import choose_audio_route

    audio_route = choose_audio_route(
        has_voice=bool(voice_file_data),
        audio_files=len(audio_parts),
        has_image=bool(extra_images) or bool(file_data and file_type and file_type.startswith("image/")),
        has_video=video_part is not None,
        text=message_text,
    )
    if audio_route == "media_mux":
        request_type = "media_mux"
    elif audio_parts or voice_file_data:
        # Audio first: every audio item is transcribed in order and the
        # transcripts become the question. A document or an image attached to
        # the same message is carried along and answered in the same chain.
        request_type = "audio"
        limit_seconds = int(current_app.config.get("MAX_AUDIO_DURATION_SECONDS", 1800) or 0)
        if limit_seconds > 0:
            from app.media_probe import media_duration_seconds

            candidates = []
            if voice_file_data:
                candidates.append((voice_file_data, voice_file_name))
            candidates.extend((part["data"], part["name"]) for part in audio_parts)
            for candidate_data, candidate_name in candidates:
                duration = media_duration_seconds(_part_bytes(candidate_data), str(candidate_name or ""))
                if duration is not None and duration > limit_seconds:
                    lang_hdr = session.get("language", "ru")
                    with force_locale(lang_hdr):
                        error_text = _(
                            "The recording is {seconds} seconds long; the limit is {limit} seconds."
                        ).format(seconds=round(duration), limit=limit_seconds)
                    return jsonify({"error": error_text}), 400
    elif doc_part is not None:
        # Document attached in chat: index it into RAG first, then answer the
        # question over it (images, if any, provide the visual context).
        request_type = "doc_chat"
    elif video_part is not None:
        # A clip is the subject of the message. WeMM reads it when the card holds
        # both models; otherwise the stills-and-transcript path does, and only a
        # host without ffmpeg keeps the old text turn (app/video_mode.py).
        from app.video_mode import mode_for_request

        video_mode = mode_for_request()
        if video_mode == "wemm":
            request_type = "video_understand"
        elif video_mode == "hybrid":
            request_type = "video_frames"
        else:
            request_type = "text"
    elif file_data and file_type and file_type.startswith("image/"):
        request_type = "image"

    resize_notice = None
    resize_notice_id = None
    # A "reduced" notice is written AFTER the user's own message: a row saved
    # first is ordered above it in the chat and in every reloaded history
    # (measured 2026-12-14: the notice stood before the message it described).
    pending_notice = None
    file_path = None

    # A primary attachment image when the legacy single slot holds image bytes
    # (image-only and voice+image both land here); audio and documents keep
    # their own save logic below.
    is_image = bool(file_data and file_type and file_type.startswith("image/"))
    if is_image:
        max_size = current_app.config.get("MAX_IMAGE_SIZE", 2048)
        if len(extra_images) > 0:
            # several images: keep the context budget, downscale harder
            max_size = current_app.config.get("MAX_IMAGE_SIZE_MULTI", 1024)
        new_file_data, new_file_type, new_file_name, resized, orig_dims, new_dims = resize_image_if_needed(
            file_data, file_type, file_name, max_size
        )
        if resized:
            lang = session.get("language", "ru")
            with force_locale(lang):
                resolution_msg = _("Maximum resolution {max_size}px on the longest side").format(max_size=max_size)
                reduced_msg = _("The image has been reduced.")
                pending_notice = f"{resolution_msg}. {reduced_msg}"
            file_data = new_file_data
            file_type = new_file_type
            file_name = new_file_name

    # Downscale every extra image with the same cap.
    resized_extra: list[dict[str, str | None]] = []
    max_size = current_app.config.get("MAX_IMAGE_SIZE", 2048)
    if len(extra_images) > 0:
        max_size = current_app.config.get("MAX_IMAGE_SIZE_MULTI", 1024)
    for part in extra_images:
        n_data, n_type, n_name, _r, _od, _nd = resize_image_if_needed(
            part["data"], part["type"], part["name"], max_size
        )
        resized_extra.append({"data": n_data, "type": n_type, "name": n_name})
    extra_images = resized_extra

    if is_image:
        file_path = save_uploaded_file(
            file_data=file_data,
            filename=file_name,
            session_id=session_id,
            upload_folder=current_app.config["UPLOAD_FOLDER"],
            user_id=user_id,
        )

    # Persist EVERY extra image to disk too. Without this, images 2..N
    # existed only as base64 inside the content JSON, and the history
    # loader strips file_data for messages that have a file_path — so the
    # extra thumbnails were unrenderable after a page reload.
    for part in extra_images:
        part["path"] = save_uploaded_file(
            file_data=part["data"],
            filename=part["name"],
            session_id=session_id,
            upload_folder=current_app.config["UPLOAD_FOLDER"],
            user_id=user_id,
        )

    # Every further audio part is saved the same way: with only the first one on
    # disk, audio 2..N existed in no history at all.
    for part in audio_parts[1:]:
        part["path"] = save_uploaded_file(
            file_data=part["data"],
            filename=part["name"],
            session_id=session_id,
            upload_folder=current_app.config["UPLOAD_FOLDER"],
            user_id=user_id,
        )

    # An uploaded audio file is saved like an image so a session with audio
    # attachments opens without shipping its base64 payload; the saved file
    # becomes the row-level primary attachment.
    if file_data and file_type and current_app.modules["audio"].is_audio_file(file_type, file_name):
        file_path = save_uploaded_file(
            file_data=file_data,
            filename=file_name,
            session_id=session_id,
            upload_folder=current_app.config["UPLOAD_FOLDER"],
            user_id=user_id,
        )

    # A video is saved like an audio file: the voice action reads it from disk
    # by the message id, and nothing indexes it.
    if video_part is not None:
        video_part["path"] = save_uploaded_file(
            file_data=video_part["data"],
            filename=video_part["name"],
            session_id=session_id,
            upload_folder=current_app.config["UPLOAD_FOLDER"],
            user_id=user_id,
        )
        if not file_path:
            file_path = video_part["path"]
            if not file_type:
                # The chat draws its primary attachment from the row columns. A
                # path without a type fell through to a nameless "file" chip
                # (measured 2026-12-14: a clip was shown as "file").
                file_type, file_name = video_part["type"], video_part["name"]
        if prepared_clip is not None and prepared_clip.compressed:
            # The stored file is not what arrived: say so, the way a resized
            # image already does, and tell the person how far a long clip was cut.
            lang = session.get("language", "ru")
            with force_locale(lang):
                notice_text = _("The video has been reduced to {width}×{height} to save space.").format(
                    width=prepared_clip.width or "?", height=prepared_clip.height or "?"
                )
                if prepared_clip.trimmed:
                    limit_minutes = max(1, int(prepared_clip.seconds) // 60)
                    notice_text += " " + _("It has been cut to the first {minutes} minutes.").format(
                        minutes=limit_minutes
                    )
            pending_notice = f"{pending_notice} {notice_text}" if pending_notice else notice_text

    # The chat-attached document is fully indexed into RAG by the doc_chat
    # worker; the saved copy gives history a plain file_path too. A
    # document-only message makes the document the row-level attachment;
    # with a primary image the document lives only in the content JSON.
    if doc_part is not None:
        if request_type == "doc_chat":
            from app.index_budget import document_quota_allowed

            allowed_index, _used_docs, _limit_docs = document_quota_allowed(current_app, user_id)
            if not allowed_index:
                lang_hdr = session.get("language", "ru")
                with force_locale(lang_hdr):
                    error_text = _("Daily document indexing limit reached; it resets tomorrow.")
                return jsonify({"error": error_text}), 429
        doc_part["path"] = save_uploaded_file(
            file_data=doc_part["data"],
            filename=doc_part["name"],
            session_id=session_id,
            upload_folder=current_app.config["UPLOAD_FOLDER"],
            user_id=user_id,
        )
        if not file_path:
            file_path = doc_part["path"]

    user_content = []
    if message_text:
        user_content.append({"type": "text", "text": message_text})
    if file_data:
        if file_type and file_type.startswith("image/"):
            content_type = "image"
        elif file_type and current_app.modules["audio"].is_audio_file(file_type, file_name):
            content_type = "audio"
        else:
            content_type = "file"
        # The first attachment part carries file_path too (its file was saved
        # above) so the history loader can strip its base64 payload.
        user_content.append(
            {
                "type": content_type,
                "file_type": file_type,
                "file_name": file_name,
                "file_path": file_path if content_type in ("image", "audio") else None,
            }
        )
    for part in extra_images:
        user_content.append(
            {
                "type": "image",
                "file_type": part["type"],
                "file_name": part["name"],
                "file_path": part["path"],
            }
        )
    for part in audio_parts[1:]:
        user_content.append(
            {
                "type": "audio",
                "file_type": part["type"],
                "file_name": part["name"],
                "file_path": part["path"],
            }
        )
    if video_part is not None:
        user_content.append(
            {
                "type": "video",
                "file_type": video_part["type"],
                "file_name": video_part["name"],
                "file_path": video_part.get("path"),
            }
        )
    if doc_part is not None:
        user_content.append(
            {
                "type": "file",
                "file_type": doc_part["type"],
                "file_name": doc_part["name"],
                "file_path": doc_part.get("path"),
            }
        )

    user_content_json = json.dumps(user_content, ensure_ascii=False)
    user_message_id = db.save_message(
        session_id, "user", user_content_json, file_data, file_type, file_name, file_path, activate=True
    )

    if pending_notice:
        # After the message, so the chat reads "you -> reduced notice -> answer".
        resize_notice_id = db.save_message(
            session_id, "assistant", pending_notice, model_name="system", response_time="0"
        )
        resize_notice = pending_notice
    answer_parent_id = resize_notice_id or user_message_id

    # Mark session as visited when user sends a message (prevents "unread" bug)
    db.update_session_visit(user_id, session_id)

    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT COUNT(*) as cnt FROM messages WHERE session_id = %s", (session_id,))
        message_count = c.fetchone()["cnt"]
        is_first_message = message_count == 1
        if is_first_message:
            db.update_session_title(session_id, message_text, file_name)

    # Audio files are processed asynchronously: queue transcription task. A
    # soundtrack mux shares this block because it needs the same parsed parts.
    if request_type in ("audio", "media_mux"):
        current_app.logger.info("send_message: audio detected, queueing transcription task")

        # Every audio item, the voice recording first (it is the spoken
        # question), then the audio files in attachment order. The legacy flat
        # fields carry the first item so an older payload shape keeps working.
        audios: list[dict[str, str]] = []
        if voice_file_data:
            audios.append({"data": voice_file_data, "type": voice_file_type, "name": voice_file_name, "role": "voice"})
        audios.extend(
            {"data": p["data"], "type": p["type"], "name": p["name"], "role": "file"} for p in audio_parts
        )
        first_audio = audios[0] if audios else {}

        # An image attached to a spoken question is its visual context. The
        # primary one is the legacy-slot image when that slot holds an image,
        # else the first queued image — audio bytes are never mistaken for an
        # image (a voice recording next to an audio file used to do that).
        img_data = None
        img_type = None
        img_name = None
        extra_img_parts: list[dict[str, str | None]] = []
        if file_data and file_type and file_type.startswith("image/"):
            img_data = file_data
            img_type = file_type
            img_name = file_name
            extra_img_parts = list(extra_images)
        elif extra_images:
            first_img = extra_images[0]
            img_data = first_img["data"]
            img_type = first_img["type"]
            img_name = first_img["name"]
            extra_img_parts = extra_images[1:]

        # An audio file that is a soundtrack, not speech: mux it under the clip
        # (or under a still image) without touching the transcription lane.
        media_request_data: dict | None = None
        if request_type == "media_mux":
            visual_count = (1 if (file_data and file_type and file_type.startswith("image/")) else 0) + len(
                extra_images
            )
            if video_part is None and visual_count > 1:
                # One picture per soundtrack: four pictures + audio used to
                # produce a mux of the first one (measured 2026-12-07, F46).
                return jsonify({"status": "error", "error": "⚠️ " + _("One picture per video with sound")}), 400
            # The audio file is already saved as the row attachment; reuse it
            # instead of charging the quota twice.
            soundtrack_path = file_path
            if video_part is not None:
                kind = "video"
                visual_path = video_part["path"]
            else:
                kind = "still"
                if file_data and file_type and file_type.startswith("image/"):
                    image_b64, image_name = file_data, file_name
                else:
                    image_b64, image_name = extra_images[0]["data"], extra_images[0]["name"]
                visual_path = save_uploaded_file(
                    file_data=image_b64,
                    filename=str(image_name or "image.png"),
                    session_id=session_id,
                    upload_folder=current_app.config["UPLOAD_FOLDER"],
                    user_id=user_id,
                )
            media_request_data = {
                "type": "media_mux",
                "kind": kind,
                "visual_path": visual_path,
                "soundtrack_path": soundtrack_path,
                "text": "",
                "preview": _("Video with the attached audio"),
                "stream": True,
            }

        request_data = {
            "type": "transcribe_audio",
            # The chat task that answers the transcript must know which message
            # carried the audio: the isolate tool reads the attachment by id.
            "current_message_id": user_message_id,
            "answer_parent_id": answer_parent_id,
            "audios": audios,
            "text": message_text,
            "file_data": first_audio.get("data"),
            "file_type": first_audio.get("type"),
            "file_name": first_audio.get("name"),
            # A clip attached next to the audio file is the visual half of a
            # mux: the requeued text task takes it when the router names video.
            "video_path": (video_part or {}).get("path"),
            "voice_record": voice_record,
            "preview": (message_text[:50] + "...") if message_text else (first_audio.get("name") or _("Voice request")),
            "response_style": response_style,
        }
        if doc_part is not None:
            # A document attached next to audio is indexed by the doc_chat
            # worker once the transcripts are in.
            request_data["doc_file_data"] = doc_part["data"]
            request_data["doc_file_type"] = doc_part["type"]
            request_data["doc_file_name"] = doc_part["name"]
        # Pass image data for combined processing (voice → text + image → multimodal)
        if img_data:
            request_data["image_data"] = img_data
            request_data["image_type"] = img_type
            request_data["image_name"] = img_name
            all_images = [img_data] + [p["data"] for p in extra_img_parts]
            if len(all_images) > 1:
                request_data["images"] = all_images
        if media_request_data is not None:
            request_data = media_request_data
            request_data["answer_parent_id"] = answer_parent_id
        elif file_path and audio_parts and not voice_file_data:
            # An audio file next to typed text may still become a soundtrack:
            # the video task reads this path when the router names a video intent.
            request_data["soundtrack_path"] = file_path
        request_id, position_info = current_app.request_queue.add_request(
            user_id, session_id, request_data, user_class, lang=session.get("language", "ru")
        )
        current_app.logger.info(
            f"send_message: queued request_id={request_id} type={request_type} "
            f"queue={position_info.get('queue_type')} pos={position_info.get('position')}"
        )
        response_data = {
            "status": "queued",
            "request_id": request_id,
            "position": position_info["position"],
            "estimated_wait": position_info["estimated_seconds"],
            "message": _("Request queued (position {pos})").format(pos=position_info["position"]),
            "user_message_id": user_message_id,
        }
        if resize_notice:
            response_data["resize_notice"] = resize_notice
            response_data["resize_notice_id"] = resize_notice_id
        return jsonify(response_data)

    # The chat model sees text only, and history hides non-text parts: without a
    # name it answers that nothing is attached instead of calling the tool.
    model_text = message_text
    if video_part is not None:
        with force_locale(session.get("language", "ru")):
            video_label = _("The message carries an attached video file")
        model_text = f"{model_text}\n\n{video_label}: {video_part['name']}".strip()

    # For text and image requests, queue the main processing task
    if request_type == "image" and file_data:
        request_data = {
            "type": "image",
            "text": message_text,
            "file_data": file_data,
            "file_type": file_type,
            "file_name": file_name,
            "preview": (message_text[:50] + "...") if message_text else (file_name or _("Image")),
            "response_style": response_style,
            "stream": True,
        }
        if extra_images:
            request_data["images"] = [file_data] + [p["data"] for p in extra_images]
    elif request_type == "video_frames":
        request_data = {
            "type": "video_frames",
            "text": message_text,
            "video_path": video_part["path"],
            "video_type": video_part["type"],
            "video_name": video_part["name"],
            "current_message_id": user_message_id,
            "preview": (message_text[:50] + "...") if message_text else (video_part["name"] or _("Video")),
            "response_style": response_style,
            "stream": False,
        }
    elif request_type == "video_understand":
        request_data = {
            "type": "video_understand",
            "text": message_text,
            "video_path": video_part["path"],
            "video_type": video_part["type"],
            "video_name": video_part["name"],
            "current_message_id": user_message_id,
            "preview": (message_text[:50] + "...") if message_text else (video_part["name"] or _("Video")),
            "response_style": response_style,
            "stream": False,
        }
    elif request_type == "doc_chat":
        # The document must be visible to the model: index it first (the same
        # pipeline as Documents uploads), then re-queue the question.
        request_data = {
            "type": "doc_chat",
            "text": model_text,
            "doc_file_data": doc_part["data"],
            "doc_file_type": doc_part["type"],
            "doc_file_name": doc_part["name"],
            "preview": (message_text[:50] + "...") if message_text else (doc_part["name"] or _("Text request")),
            "response_style": response_style,
            "stream": True,
            "current_message_id": user_message_id,
        }
        if extra_images:
            request_data["images"] = (
                [file_data] + [p["data"] for p in extra_images] if file_data else [p["data"] for p in extra_images]
            )
    else:
        request_data = {
            "type": "text",
            "text": model_text,
            "current_message_id": user_message_id,
            "preview": (message_text[:50] + "...") if message_text else _("Text request"),
            "response_style": response_style,
            "stream": True,
        }

    if corpus_ids and request_type in ("text", "doc_chat", "audio"):
        request_data["doc_ids"] = corpus_ids
    if scope_docs is not None:
        request_data["scope_docs"] = scope_docs
    request_data["answer_parent_id"] = answer_parent_id

    request_id, position_info = current_app.request_queue.add_request(
        user_id, session_id, request_data, user_class, lang=session.get("language", "ru")
    )
    if request_type == "doc_chat" and doc_part is not None:
        from app.index_budget import charge_document

        charge_document(current_app, user_id)

    response_data = {
        "status": "queued",
        "request_id": request_id,
        "position": position_info["position"],
        "estimated_wait": position_info["estimated_seconds"],
        "message": _("Request queued (position {pos})").format(pos=position_info["position"]),
        "user_message_id": user_message_id,
    }
    if resize_notice:
        response_data["resize_notice"] = resize_notice
        response_data["resize_notice_id"] = resize_notice_id
    return jsonify(response_data)


def _message_parts_and_text(raw_content, row: dict) -> tuple[list[dict], str]:
    """Split a stored user message into its content parts and visible text."""
    parts: list[dict] = []
    raw_text = "" if raw_content is None else str(raw_content)
    try:
        parsed = json.loads(raw_text)
    except (TypeError, ValueError):
        parsed = None
    if isinstance(parsed, list):
        parts = [dict(part) for part in parsed if isinstance(part, dict)]
    elif isinstance(parsed, dict) and isinstance(parsed.get("text"), str):
        parts = [{"type": "text", "text": parsed["text"]}]
    elif raw_text.strip():
        parts = [{"type": "text", "text": raw_text}]
    if (
        str(row.get("file_type") or "").startswith("image/")
        and row.get("file_path")
        and not any(part.get("type") == "image" for part in parts)
    ):
        parts.append(
            {
                "type": "image",
                "file_type": row.get("file_type"),
                "file_name": row.get("file_name"),
                "file_path": row.get("file_path"),
            }
        )
    for part in parts:
        if part.get("type") == "image" and not part.get("file_path") and row.get("file_path"):
            part["file_path"] = row.get("file_path")
            part.setdefault("file_type", row.get("file_type"))
            part.setdefault("file_name", row.get("file_name"))
    text = "\n".join(
        str(part.get("text") or "") for part in parts if part.get("type") == "text"
    ).strip()
    return parts, text


def _replayable_parts(raw_content, row: dict) -> tuple[list[dict], str]:
    """Only text and image attachments can be replayed for edit/regeneration."""
    parts, text = _message_parts_and_text(raw_content, row)
    images = [part for part in parts if part.get("type") == "image"]
    for part in parts:
        kind = part.get("type")
        if kind == "text":
            continue
        if kind == "image" and part.get("file_path"):
            continue
        raise ValueError("unsupported_message")
    if not text and not images:
        raise ValueError("unsupported_message")
    return parts, text


def _replay_request_from_parts(
    user_id: str,
    parts: list[dict],
    text: str,
    *,
    response_style: str,
    current_message_id: int,
    answer_parent_id: int | None,
    activate_branch: bool = False,
    skip_memory_extract: bool = False,
) -> dict:
    root = os.path.realpath(str(current_app.config.get("UPLOAD_FOLDER", "data/uploads")))
    images: list[dict[str, str]] = []
    for part in parts:
        if part.get("type") != "image":
            continue
        relative = str(part.get("file_path") or "")
        absolute = os.path.realpath(relative if os.path.isabs(relative) else os.path.join(root, relative))
        if not relative or not absolute.startswith(root + os.sep) or not os.path.isfile(absolute):
            raise ValueError("attachment_unreadable")
        try:
            with open(absolute, "rb") as handle:
                encoded = base64.b64encode(handle.read()).decode("utf-8")
        except OSError as exc:
            raise ValueError("attachment_unreadable") from exc
        name = str(part.get("file_name") or os.path.basename(relative))
        file_type = str(part.get("file_type") or mimetypes.guess_type(name)[0] or "image/png")
        images.append({"data": encoded, "type": file_type, "name": name})
    if images:
        first = images[0]
        request_data = {
            "type": "image",
            "text": text,
            "file_data": first["data"],
            "file_type": first["type"],
            "file_name": first["name"],
            "preview": (text[:50] + "...") if text else (first["name"] or _("Image")),
            "response_style": response_style or "neutral",
            "stream": True,
        }
        if len(images) > 1:
            request_data["images"] = [image["data"] for image in images]
    else:
        request_data = {
            "type": "text",
            "text": text,
            "preview": (text[:50] + "...") if text else _("Text request"),
            "response_style": response_style or "neutral",
            "stream": True,
        }
    request_data["current_message_id"] = current_message_id
    request_data["answer_parent_id"] = answer_parent_id
    if activate_branch:
        request_data["activate_branch"] = True
    if skip_memory_extract:
        request_data["skip_memory_extract"] = True
    return request_data


def _replay_error(code: str) -> tuple[dict, int]:
    messages = {
        "unsupported_message": _(
            "Editing and regeneration are available only for text messages and messages with attached images"
        ),
        "attachment_unreadable": _("The attachment of this message could not be read"),
        "empty_text": _("The message text cannot be empty"),
        "message_not_found": _("Message not found"),
        "not_regenerable": _("This message cannot be regenerated"),
        "not_latest": _("Only the latest answer can be regenerated"),
        "original_not_found": _("The original question for this message was not found"),
    }
    status = 404 if code == "message_not_found" else (404 if code == "original_not_found" else 400)
    return {"error": "⚠️ " + str(messages.get(code, _("The request could not be completed")))}, status


@bp.route("/sessions/<session_id>/messages/<int:message_id>/edit", methods=["POST"])
@limiter.limit(_web_send_rate_limit, key_func=lambda: session.get("login") or request.remote_addr)  # type: ignore[arg-type, return-value]
def edit_message(session_id, message_id):
    """Edit a user message: create a sibling on its branch and answer the new wording."""
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401
    login = session["login"]
    if not validate_session_ownership(session_id, login):
        return jsonify({"error": _("Session not found")}), 404
    data = request.get_json(silent=True) or {}
    new_text = str(data.get("text") or "").strip()
    if not new_text:
        return jsonify(_replay_error("empty_text")[0]), 400
    original = db.get_message_raw(session_id, message_id)
    if not original or original.get("role") != "user":
        return jsonify(_replay_error("message_not_found")[0]), 404
    try:
        original_parts, _old_text = _replayable_parts(original.get("content"), original)
    except ValueError as exc:
        return jsonify(_replay_error(str(exc))[0]), 400
    new_parts: list[dict] = []
    placed = False
    for part in original_parts:
        if part.get("type") == "text":
            if not placed:
                new_parts.append({**part, "text": new_text})
                placed = True
        else:
            new_parts.append(part)
    if not placed:
        new_parts.insert(0, {"type": "text", "text": new_text})
    new_content = json.dumps(new_parts, ensure_ascii=False)
    try:
        request_data = _replay_request_from_parts(
            login,
            new_parts,
            new_text,
            response_style=str(original.get("response_style") or "neutral"),
            current_message_id=0,
            answer_parent_id=None,
        )
    except ValueError as exc:
        return jsonify(_replay_error(str(exc))[0]), 400
    copied_file_path = original.get("file_path") if str(original.get("file_type") or "").startswith("image/") else None
    new_user_id = db.save_message(
        session_id,
        "user",
        new_content,
        file_type=original.get("file_type") if copied_file_path else None,
        file_name=original.get("file_name") if copied_file_path else None,
        file_path=copied_file_path,
        parent_id=original.get("parent_id"),
        activate=True,
    )
    request_data["current_message_id"] = new_user_id
    request_data["answer_parent_id"] = new_user_id
    db.clear_session_summary(session_id)
    request_id, position_info = current_app.request_queue.add_request(
        login,
        session_id,
        request_data,
        session.get("service_class", 2),
        lang=session.get("language", "ru"),
    )
    return jsonify(
        {
            "status": "queued",
            "request_id": request_id,
            "position": position_info["position"],
            "estimated_wait": position_info["estimated_seconds"],
            "message": _("Request queued (position {pos})").format(pos=position_info["position"]),
            "user_message_id": new_user_id,
        }
    )


@bp.route("/sessions/<session_id>/messages/<int:message_id>/regenerate", methods=["POST"])
@limiter.limit(_web_send_rate_limit, key_func=lambda: session.get("login") or request.remote_addr)  # type: ignore[arg-type, return-value]
def regenerate_message(session_id, message_id):
    """Answer the question behind an assistant message again as a sibling branch."""
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401
    login = session["login"]
    if not validate_session_ownership(session_id, login):
        return jsonify({"error": _("Session not found")}), 404
    assistant = db.get_message_raw(session_id, message_id)
    if not assistant or assistant.get("role") != "assistant":
        return jsonify(_replay_error("message_not_found")[0]), 404
    if str(assistant.get("model_name") or "") in ("system", "whisper") or assistant.get("scheduler_kind"):
        return jsonify(_replay_error("not_regenerable")[0]), 400
    if db.message_has_children(session_id, message_id):
        return jsonify(_replay_error("not_latest")[0]), 400
    current = assistant
    user_row = None
    seen: set[int] = set()
    while current is not None and current.get("parent_id") is not None:
        parent_id = int(current["parent_id"])
        if parent_id in seen:
            break
        seen.add(parent_id)
        parent = db.get_message_raw(session_id, parent_id)
        if not parent:
            break
        if parent.get("role") == "user":
            user_row = parent
            break
        current = parent
    if user_row is None:
        return jsonify(_replay_error("original_not_found")[0]), 404
    try:
        parts, text = _replayable_parts(user_row.get("content"), user_row)
        answer_parent = assistant.get("parent_id")
        if answer_parent is None:
            answer_parent = user_row["id"]
        request_data = _replay_request_from_parts(
            login,
            parts,
            text,
            response_style=str(assistant.get("response_style") or "neutral"),
            current_message_id=int(user_row["id"]),
            answer_parent_id=int(answer_parent),
            activate_branch=True,
            skip_memory_extract=True,
        )
    except ValueError as exc:
        return jsonify(_replay_error(str(exc))[0]), 400
    db.clear_session_summary(session_id)
    request_id, position_info = current_app.request_queue.add_request(
        login,
        session_id,
        request_data,
        session.get("service_class", 2),
        lang=session.get("language", "ru"),
    )
    return jsonify(
        {
            "status": "queued",
            "request_id": request_id,
            "position": position_info["position"],
            "estimated_wait": position_info["estimated_seconds"],
            "message": _("Request queued (position {pos})").format(pos=position_info["position"]),
            "user_message_id": int(user_row["id"]),
        }
    )


@bp.route("/cancel_task/<task_id>", methods=["POST"])
def cancel_task(task_id):
    """Cancel a running streaming task."""
    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401
    user_id = session["login"]
    cancelled = current_app.request_queue.cancel_task(task_id)
    if not cancelled:
        return jsonify({"error": _("Task not found")}), 404
    current_app.logger.info(f"User {user_id} cancelled task {task_id}")
    return jsonify({"status": "ok"})


HTML_FENCE_RE = re.compile(r"```html[ \t]*\n(.*?)```", re.DOTALL)

# Generated pages legitimately need CDN imports, inline scripts/styles and eval
# (legacy UMD bundles like cdnjs three.js r126 self-execute via Function()).
# Everything else — other origins, frames, arbitrary connections — stays locked.
# `frame-ancestors 'none'` keeps the page from being embedded anywhere, which is
# what makes the same CSP safe for a stored document opened in its own tab.
HTML_PREVIEW_CSP = (
    "default-src 'none'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://cdn.jsdelivr.net https://unpkg.com https://cdnjs.cloudflare.com; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
    "img-src 'self' data: blob: https:; "
    "font-src 'self' data: https://cdn.jsdelivr.net https://fonts.gstatic.com; "
    "connect-src 'self' https://cdn.jsdelivr.net https://unpkg.com https://cdnjs.cloudflare.com; "
    "media-src 'self' blob: data:; "
    "worker-src 'self' blob:; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; form-action 'self'"
)


def _looks_like_html_document(text: str) -> bool:
    head = text.lstrip()[:64].lower()
    return head.startswith("<!doctype html") or head.startswith("<html")


def _extract_html_code_block(content: str, index: int | None = None) -> str | None:
    """Return the block worth previewing, or a bare HTML document.

    A reply can carry several blocks — an import snippet, a fragment, then the
    page. The first one used to win, which opened a preview of a 99-byte
    ``<script>`` include: a blank page while the real document sat in the last
    block (measured 2026-11-09). A complete document is preferred; if none is
    complete, the longest block is taken, because a fragment still renders while
    a lone include does not.

    ``index`` selects the block the person clicked 💾 on, counted among the
    ```html fences of the message. It wins over the preference above: saving a
    page must keep *that* page, not a better-looking neighbour.

    A model sometimes answers with the whole page and no fence. The browser shows
    such a reply as code (see ``wrapBareHtmlDocument`` in chat-messages.js), and
    the preview accepts it too.
    """
    blocks = [match.group(1).strip() for match in HTML_FENCE_RE.finditer(content)]
    blocks = [block for block in blocks if block]
    if index is not None and 0 <= index < len(blocks):
        return blocks[index]
    if blocks:
        documents = [block for block in blocks if _looks_like_html_document(block)]
        if documents:
            return documents[0]
        return max(blocks, key=len)

    # A model sometimes prefixes the page with a sentence ("Document: page.html"
    # then the page). The browser fences it from the marker (measured
    # 2026-12-12: the old start-only check let its <style> cover the interface),
    # and the preview must find the same page.
    marker = re.search(r"<!doctype\s+html|<html[\s>]", content, re.IGNORECASE)
    if marker and content[: marker.start()].count("```") % 2 == 0:
        candidate = content[marker.start():].strip()
        if _looks_like_html_document(candidate):
            return candidate
    stripped = content.strip()
    if _looks_like_html_document(stripped):
        return stripped or None
    return None


_IMPORT_MAP_RE = re.compile(r'<script[^>]*\btype=["\']importmap["\']', re.IGNORECASE)
_THREE_CDN_VERSION_RE = re.compile(r"https://(?:unpkg\.com|cdn\.jsdelivr\.net/npm)/three@([0-9]+\.[0-9]+\.[0-9]+)/")
_BARE_THREE_IMPORT_RE = re.compile(r"""from\s+['"]three['"]|import\s+['"]three['"]""")
_THREE_BUILD_URL_RE = re.compile(
    r"https://(?:unpkg\.com|cdn\.jsdelivr\.net/npm)/three@[0-9]+\.[0-9]+\.[0-9]+/build/three\.(?:module|min)\.js"
)
_THREE_ADDONS_URL_RE = re.compile(
    r"https://(?:unpkg\.com|cdn\.jsdelivr\.net/npm)/three@[0-9]+\.[0-9]+\.[0-9]+/examples/jsm/"
)


_SCRIPT_BLOCK_RE = re.compile(r"(<script\b[^>]*>)(.*?)(</script>)", re.IGNORECASE | re.DOTALL)


def _rewrite_three_imports(match: re.Match[str]) -> str:
    """Bare-alias the CDN URLs inside an inline script, never in a src attribute."""
    opening: str = match.group(1)
    body: str = match.group(2)
    closing: str = match.group(3)
    if re.search(r"\bsrc\s*=", opening, re.IGNORECASE):
        return opening + body + closing
    # Only a module specifier is aliased. A bare URL in a string literal is not
    # an import: a classic loader keeps its CDN URLs in an array, and rewriting
    # them made `s.src='three'` request /api/html-preview/three (404, measured
    # 2026-12-06 — the preview said the CDN was unreachable while the saved file
    # worked).
    specifier = r"(?:\bfrom\s*|\bimport\s*\(\s*|\bimport\s*)"
    body = re.sub(
        rf"({specifier})(['\"]){_THREE_BUILD_URL_RE.pattern}\2",
        lambda m: f"{m.group(1)}{m.group(2)}three{m.group(2)}",
        body,
    )
    body = re.sub(
        rf"({specifier})(['\"]){_THREE_ADDONS_URL_RE.pattern}([^'\"]*)(['\"])",
        lambda m: f"{m.group(1)}{m.group(2)}three/addons/{m.group(3)}{m.group(4)}",
        body,
    )
    return opening + body + closing


def _ensure_three_importmap(html: str) -> str:
    """Repair generated pages that skipped the Three.js import map.

    The model usually writes the canonical pattern (<script type="importmap">
    mapping ``three`` and ``three/addons/``, then bare specifiers), but it
    sometimes emits absolute CDN URLs instead, e.g.
    ``import { OrbitControls } from 'https://unpkg.com/three@0.160.0/examples/jsm/...'``.
    Three r160+ addon modules import the bare ``three`` specifier internally,
    so without the map the whole module graph fails to link and the preview is
    a blank screen even on a saved file. This injects a map (version taken from
    the first CDN URL, defaulting to 0.160.0) and rewrites the absolute imports
    to the bare aliases. Pages with an existing map are returned untouched.
    """
    if _IMPORT_MAP_RE.search(html):
        return html

    version_match = _THREE_CDN_VERSION_RE.search(html)
    if version_match is None and not _BARE_THREE_IMPORT_RE.search(html):
        return html
    version = version_match.group(1) if version_match else "0.160.0"

    # Only imports may be rewritten. A classic <script src=".../three.min.js">
    # must keep its absolute URL: an import map does not resolve src attributes,
    # so rewriting it produced <script src="three"> — a 404, THREE undefined and
    # a blank preview while the saved file worked (measured 2026-11-09).
    html = _SCRIPT_BLOCK_RE.sub(_rewrite_three_imports, html)

    imports = {
        "three": f"https://unpkg.com/three@{version}/build/three.module.js",
        "three/addons/": f"https://unpkg.com/three@{version}/examples/jsm/",
    }
    importmap = '<script type="importmap">' + json.dumps({"imports": imports}) + "</script>"
    head = re.search(r"<head[^>]*>", html, re.IGNORECASE)
    html = html[: head.end()] + "\n" + importmap + html[head.end() :] if head else importmap + "\n" + html

    return html


@bp.route("/html-preview/<int:message_id>", methods=["GET"])
def api_html_preview(message_id: int):
    """Serve an assistant message's ```html code block as a standalone page.

    The chat's ▶ button used to open a blob: URL, which inherits the strict
    chat CSP (script-src 'self') and blocks CDN imports — generated pages with
    e.g. Three.js from jsdelivr rendered a blank screen. This endpoint serves
    the HTML with its own relaxed CSP so the preview works while the chat page
    itself stays strictly sandboxed. Pages that skipped the Three.js import map
    are repaired server-side (_ensure_three_importmap) — absolute CDN addon
    imports fail to link without it and the preview would stay blank.
    """
    from flask import Response

    if "login" not in session:
        return jsonify({"error": _("Not authorized")}), 401

    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT id, session_id, content FROM messages WHERE id = %s", (message_id,))
        row = c.fetchone()

    if not row:
        return jsonify({"error": _("Message not found")}), 404

    message = dict(row) if not isinstance(row, dict) else row
    if not validate_session_ownership(message["session_id"], session["login"]):
        current_app.logger.warning(
            f"User {session['login']} attempted to preview message {message_id} in a foreign session"
        )
        return jsonify({"error": _("Message not found")}), 404

    html = _extract_html_code_block(message.get("content") or "")
    if not html:
        return jsonify({"error": _("No HTML code block found in this message")}), 404

    # Relax only what generated pages legitimately need: CDN imports, inline
    # scripts/styles, and eval (legacy UMD bundles like cdnjs three.js r126
    # self-execute via Function() — without 'unsafe-eval' they abort and
    # THREE.Scene never exists). Everything else (frames, other origins) stays
    # locked down. strict-origin-when-cross-origin + frame-ancestors 'none'
    # keep the preview from being embeddable elsewhere.
    csp = HTML_PREVIEW_CSP
    # Nested code fences (``` inside the html block) would break the page —
    # strip residual fence markers defensively.
    html = re.sub(r"^```(?:html)?\s*", "", html)
    html = re.sub(r"\s*```$", "", html)
    html = _ensure_three_importmap(html)

    return Response(html, mimetype="text/html", headers={"Content-Security-Policy": csp, "X-Own-CSP": "1"})
