"""Bridge between the public API blueprint and the existing chat queue."""

import base64
import contextlib
import hashlib
import json
import struct
import time
from typing import Any, cast

import redis as redis_lib
from flask import current_app

from app.db import create_session, save_message, update_session_visit
from app.utils import save_uploaded_file, validate_session_ownership

CONVERSATION_KEY_PREFIX = "api_conv:"
SESSION_TITLE_PREFIX = "flai:conv:"
DEFAULT_SESSION_TITLE = "flai:api"
RESULT_POLL_INTERVAL_S = 2.0
API_CHAT_MODEL = "flai-chat"
API_EMBEDDINGS_MODEL = "flai-embeddings"
DEFAULT_RESPONSE_STYLE = "neutral"
DEFAULT_SERVICE_CLASS = 2
PREVIEW_CHARS = 50


class ApiSessionNotFoundError(Exception):
    """Raised when a requested session does not belong to the API caller."""


class ApiLocalizedError(Exception):
    """Base for API errors that carry an untranslated message id.

    The route translates ``msgid`` so the caller sees the error in their own
    language, keeping every user-facing string in the catalogs.
    """

    def __init__(self, msgid: str, *args: Any, **kwargs: Any) -> None:
        super().__init__(msgid)
        self.msgid = msgid
        self.msgid_args = args
        self.msgid_kwargs = kwargs

    def localized(self, translate: Any) -> str:
        """Return the translated message, filling its placeholders."""
        text: str = translate(self.msgid)
        if self.msgid_kwargs:
            return text.format(**self.msgid_kwargs)
        return text % self.msgid_args if self.msgid_args else text


class ApiTaskError(ApiLocalizedError):
    """Raised when the queue reports a terminal error for an API task.

    ``status_code`` is the HTTP status the failing subsystem named (a camera
    refusing an unknown room reports 404), or None when it named none.
    """

    status_code: int | None = None


class ApiTaskTimeoutError(Exception):
    """Raised when an API task is still running after the sync wait budget."""

    def __init__(self, task_id: str) -> None:
        super().__init__(task_id)
        self.task_id = task_id


class ApiImageRejectedError(ApiLocalizedError):
    """Raised when an OpenAI image content part cannot be used."""


def get_request_queue() -> Any:
    """Return the shared RedisRequestQueue of the running app."""
    return cast(Any, current_app).request_queue


def get_redis_client() -> redis_lib.Redis:
    """Return a new Redis client. Every caller closes the client it receives."""
    return redis_lib.from_url(current_app.config["REDIS_URL"], decode_responses=True)


API_TASK_KEY_PREFIX = "api:task:"
API_TASKS_KEY_PREFIX = "api:tasks:"
API_TASK_INDEX_MAX = 500
REGISTER_API_TASK_SCRIPT = """
local values = redis.call('HGETALL', KEYS[1])
local existing = {}
for i = 1, #values, 2 do existing[values[i]] = values[i + 1] end
local login = ARGV[1]
local session_id = ARGV[2]
local endpoint = ARGV[3]
local created_at = ARGV[4]
local ttl = tonumber(ARGV[5])
local task_id = ARGV[6]
local max_tasks = tonumber(ARGV[7])
local only_if_absent = ARGV[8] == '1'
if only_if_absent and next(existing) then
    if not existing.login or not existing.session_id or not existing.endpoint or not existing.created_at then
        return 0
    end
    if existing.login ~= login then return 0 end
    if existing.session_id ~= session_id or existing.endpoint ~= endpoint then return 0 end
    created_at = existing.created_at
else
    redis.call('HSET', KEYS[1], 'login', login, 'session_id', session_id, 'endpoint', endpoint, 'created_at', created_at)
end
redis.call('ZADD', KEYS[2], created_at, task_id)
redis.call('EXPIRE', KEYS[1], ttl)
redis.call('EXPIRE', KEYS[2], ttl)
local count = redis.call('ZCARD', KEYS[2])
if count > max_tasks then redis.call('ZREMRANGEBYRANK', KEYS[2], 0, count - max_tasks - 1) end
return 1
"""
API_TASK_RESULT_FIELDS = frozenset(
    {
        "response",
        "text",
        "model",
        "model_used",
        "prompt_tokens",
        "completion_tokens",
        "is_error",
        "usage",
        "status",
    }
)


def register_api_task(
    api_user: dict[str, Any],
    task_id: str,
    session_id: str,
    endpoint: str,
    only_if_absent: bool = False,
) -> bool:
    """Index a queue task under its API owner for status/cancel authorization.

    For requeued IDs, ``only_if_absent`` reserves the login field with HSETNX
    and refuses to overwrite a task already owned by a different API user.
    """
    login = str(api_user["login"])
    created_at = time.time()
    task_key = f"{API_TASK_KEY_PREFIX}{task_id}"
    index_key = f"{API_TASKS_KEY_PREFIX}{login}"
    session_value = session_id or ""
    client = get_redis_client()
    try:
        ttl = int(current_app.config.get("REDIS_RESULT_TTL", 3600))
        result = client.eval(
            REGISTER_API_TASK_SCRIPT,
            2,
            task_key,
            index_key,
            login,
            session_value,
            endpoint,
            str(created_at),
            ttl,
            task_id,
            API_TASK_INDEX_MAX,
            "1" if only_if_absent else "0",
        )
        return bool(result)
    finally:
        client.close()


def get_api_task_owner(task_id: str) -> dict[str, str] | None:
    """Return registry metadata, or ``None`` when the task is unknown/expired."""
    client = get_redis_client()
    try:
        metadata = client.hgetall(f"{API_TASK_KEY_PREFIX}{task_id}")
    finally:
        client.close()
    if not metadata:
        return None
    return {str(key): str(value) for key, value in metadata.items()}


def get_api_task_message(login: str, session_id: str, message_id: int) -> dict[str, Any] | None:
    """Fetch generated media metadata through an owner-checked session join.

    ``whisper`` covers the cleaned recording of a voice isolation: it is stored
    on a ``whisper``-typed message, and without it here the documented content
    URL of ``/v1/audio/isolations`` answered 404 (measured live 2026-11-26).
    A transcription row carries no ``file_path``, so the guard above keeps it out.
    """
    if not session_id or message_id <= 0:
        return None
    from app.database import get_db

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT m.id, m.session_id, m.file_path, m.file_name, m.file_type
            FROM messages AS m
            JOIN chat_sessions AS cs ON cs.id = m.session_id
            WHERE m.id = %s AND m.session_id = %s AND cs.user_id = %s AND m.role = 'assistant'
              AND m.file_path IS NOT NULL AND m.file_path != ''
              AND m.model_type IN ('image_gen', 'image_edit', 'video', 'whisper')
            LIMIT 1
            """,
            (message_id, session_id, login),
        )
        row = cursor.fetchone()
    return dict(row) if row else None


def remove_api_task(login: str, task_id: str) -> bool:
    """Drop one task from its owner registry (``DELETE /v1/flai/tasks/<id>``).

    Refuses an unknown task or one owned by another caller, so a delete can
    never touch a foreign entry. Returns whether the entry was removed.
    """
    metadata = get_api_task_owner(task_id)
    if not metadata or metadata.get("login") != login:
        return False
    client = get_redis_client()
    try:
        client.delete(f"{API_TASK_KEY_PREFIX}{task_id}")
        client.zrem(f"{API_TASKS_KEY_PREFIX}{login}", task_id)
        return True
    finally:
        client.close()


def list_api_tasks(login: str, limit: int = 20) -> list[dict[str, str]]:
    """List the most recently registered tasks belonging to one API owner."""
    client = get_redis_client()
    try:
        task_ids = client.zrevrange(f"{API_TASKS_KEY_PREFIX}{login}", 0, max(0, limit - 1))
        tasks: list[dict[str, str]] = []
        for task_id in task_ids:
            if isinstance(task_id, bytes):
                task_id = task_id.decode("utf-8")
            metadata = client.hgetall(f"{API_TASK_KEY_PREFIX}{task_id}")
            if metadata and metadata.get("login") == login:
                tasks.append({"task_id": str(task_id), **{str(k): str(v) for k, v in metadata.items()}})
        return tasks
    finally:
        client.close()


def sanitize_api_task_result(result: dict[str, Any]) -> dict[str, Any]:
    """Expose safe task result fields, never paths, file bytes or credentials."""
    safe = {key: value for key, value in result.items() if key in API_TASK_RESULT_FIELDS and key != "status"}
    usage = safe.get("usage")
    if isinstance(usage, dict):
        safe["usage"] = {key: value for key, value in usage.items() if key in ("prompt_tokens", "completion_tokens")}
    if "response" in safe:
        safe["response"] = unwrap_message_text(safe["response"])
    error = result.get("error")
    if isinstance(error, str) and error.startswith("⚠️ "):
        safe["error"] = error
    return safe


def enqueue_image_generation(
    api_user: dict[str, Any],
    session_id: str,
    prompt: str,
    response_style: str,
    image_references: list[dict[str, str]] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Queue an explicit public-API image generation request.

    ``image_references`` are optional example images («draw something
    similar»): each is described by the multimodal model and the descriptions
    steer the SD prompt, mirroring the web `[-IMAGE-]` path.
    """
    saved_refs: list[dict[str, Any]] = []
    for ref in image_references or []:
        path = save_uploaded_file(
            file_data=ref["file_data"],
            filename=ref["file_name"],
            session_id=session_id,
            upload_folder=current_app.config["UPLOAD_FOLDER"],
            user_id=api_user["login"],
        )
        if path is not None:
            ref["file_path"] = path
        saved_refs.append(ref)
    message_id = save_message(
        session_id,
        "user",
        _build_user_content(prompt, saved_refs),
        user_id=api_user["login"],
        response_style=response_style,
    )
    update_session_visit(api_user["login"], session_id)
    request_data: dict[str, Any] = {
        "type": "image_gen",
        "text": prompt,
        "current_message_id": message_id,
        "preview": prompt[:50] + "..." if len(prompt) > 50 else prompt,
        "response_style": response_style,
        "stream": False,
    }
    if image_references:
        request_data["images"] = [ref["file_data"] for ref in image_references]
    task_id, queue_info = get_request_queue().add_request(
        api_user["login"],
        session_id,
        request_data,
        api_user.get("service_class", DEFAULT_SERVICE_CLASS),
        api_user.get("language", "ru"),
    )
    return str(task_id), dict(queue_info)


def enqueue_voice_isolation(
    api_user: dict[str, Any],
    session_id: str,
    file_data: str,
    file_type: str,
    file_name: str,
) -> tuple[str, dict[str, Any]]:
    """Queue the public-API isolation of one uploaded recording.

    The bytes are saved to disk first, like an upload: the task reads the file by
    its path, and the completed message carries the cleaned WAV for the content
    endpoint.
    """
    file_path = save_uploaded_file(
        file_data=file_data,
        filename=file_name,
        session_id=session_id,
        upload_folder=current_app.config["UPLOAD_FOLDER"],
        user_id=api_user["login"],
    )
    content = json.dumps(
        [{"type": "audio", "file_type": file_type, "file_name": file_name, "file_path": file_path}],
        ensure_ascii=False,
    )
    message_id = save_message(
        session_id,
        "user",
        content,
        user_id=api_user["login"],
        response_style=api_user.get("response_style", "neutral"),
    )
    update_session_visit(api_user["login"], session_id)
    request_data: dict[str, Any] = {
        "type": "voice_isolate",
        "text": "",
        "file_path": file_path,
        "file_type": file_type,
        "file_name": file_name,
        "current_message_id": message_id,
        "preview": file_name,
        "stream": False,
        "api_request": True,
    }
    task_id, queue_info = get_request_queue().add_request(
        api_user["login"],
        session_id,
        request_data,
        api_user.get("service_class", DEFAULT_SERVICE_CLASS),
        api_user.get("language", "ru"),
        task_type="voice_isolate",
    )
    return str(task_id), dict(queue_info)


def enqueue_image_edit(
    api_user: dict[str, Any],
    session_id: str,
    prompt: str,
    file_data: str,
    file_type: str,
    file_name: str,
    response_style: str,
) -> tuple[str, dict[str, Any]]:
    """Queue an explicit image edit through the normal serialized GPU worker."""
    file_path = save_uploaded_file(
        file_data=file_data,
        filename=file_name,
        session_id=session_id,
        upload_folder=current_app.config["UPLOAD_FOLDER"],
        user_id=api_user["login"],
    )
    message_id = save_message(
        session_id,
        "user",
        _build_user_content(
            prompt,
            [{"type": "image", "file_type": file_type, "file_name": file_name, "file_path": file_path}],
        ),
        file_data,
        file_type,
        file_name,
        file_path=file_path,
        user_id=api_user["login"],
        response_style=response_style,
    )
    update_session_visit(api_user["login"], session_id)
    request_data = {
        "type": "image",
        "text": prompt,
        "current_message_id": message_id,
        "file_data": file_data,
        "file_type": file_type,
        "file_name": file_name,
        "preview": prompt[:50] + "..." if len(prompt) > 50 else prompt,
        "response_style": response_style,
        "stream": False,
        "file_path": file_path,
    }
    task_id, queue_info = get_request_queue().add_api_image_edit(
        api_user["login"],
        session_id,
        request_data,
        api_user.get("service_class", DEFAULT_SERVICE_CLASS),
        api_user.get("language", "ru"),
    )
    return str(task_id), dict(queue_info)


def enqueue_video_generation(
    api_user: dict[str, Any],
    session_id: str,
    prompt: str,
    options: dict[str, int],
) -> tuple[str, dict[str, Any]]:
    """Queue an explicit public-API video generation request."""
    message_id = save_message(
        session_id,
        "user",
        _build_user_content(prompt, []),
        user_id=api_user["login"],
        response_style=api_user.get("response_style", DEFAULT_RESPONSE_STYLE),
    )
    update_session_visit(api_user["login"], session_id)
    request_data = {
        "type": "video",
        "text": prompt,
        "current_message_id": message_id,
        "preview": prompt[:50] + "..." if len(prompt) > 50 else prompt,
        "response_style": api_user.get("response_style", DEFAULT_RESPONSE_STYLE),
        "stream": False,
        **options,
    }
    task_id, queue_info = get_request_queue().add_request(
        api_user["login"],
        session_id,
        request_data,
        api_user.get("service_class", DEFAULT_SERVICE_CLASS),
        api_user.get("language", "ru"),
    )
    return str(task_id), dict(queue_info)


def client_fingerprint(client_user: str) -> str:
    """Return a stable, non-reversible fingerprint of a client-supplied user id."""
    return hashlib.sha1(client_user.encode("utf-8")).hexdigest()  # noqa: S324 - key hygiene, not security


def conversation_key(login: str, client_user: str) -> str:
    """Return the Redis key mapping an API caller to a persistent session."""
    return f"{CONVERSATION_KEY_PREFIX}{login}:{client_fingerprint(client_user)}"


def create_api_session(api_user: dict[str, Any], client_user: str | None) -> str:
    """Persist a new chat session for the API caller and return its id."""
    title = f"{SESSION_TITLE_PREFIX}{client_fingerprint(client_user)[:32]}" if client_user else DEFAULT_SESSION_TITLE
    session_id: str = create_session(user_id=api_user["login"], title=title, lang=api_user.get("language", "ru"))
    return session_id


def resolve_api_session(
    api_user: dict[str, Any],
    requested_session_id: str | None = None,
    client_user: str | None = None,
) -> str:
    """Resolve the chat session an API request must use.

    An explicit ``requested_session_id`` is honoured only when the API caller
    owns it. Otherwise a ``client_user`` value maps to a persistent session
    through Redis, and a caller without either gets a fresh session. The
    cookie-backed Flask session is never read or written.
    """
    login = api_user["login"]

    if requested_session_id:
        if not validate_session_ownership(requested_session_id, login):
            raise ApiSessionNotFoundError(requested_session_id)
        return requested_session_id

    if not client_user:
        return create_api_session(api_user, None)

    key = conversation_key(login, client_user)
    client = get_redis_client()
    try:
        cached: str | None = client.get(key)
        if cached and validate_session_ownership(cached, login):
            return cached
        session_id = create_api_session(api_user, client_user)
        client.set(key, session_id)
        return session_id
    finally:
        client.close()


def parse_data_url(url: str) -> tuple[str, str, str]:
    """Split an OpenAI ``data:`` image URL into (file_data, file_type, file_name)."""
    from app.utils import resize_image_if_needed

    if not isinstance(url, str) or not url.startswith("data:"):
        raise ApiImageRejectedError("Only data: URLs are supported for image content parts")

    header, separator, payload = url.partition(",")
    if not separator or "base64" not in header:
        raise ApiImageRejectedError("Image data URL must be base64 encoded")

    file_type = header[len("data:") :].split(";", 1)[0].strip()
    if not file_type.startswith("image/"):
        raise ApiImageRejectedError("Only image content parts are supported")

    file_data = payload.strip()
    if not file_data:
        raise ApiImageRejectedError("Image data URL is empty")

    file_name = f"image.{file_type.split('/', 1)[1]}" if "/" in file_type else "image.png"
    max_size = current_app.config.get("MAX_IMAGE_SIZE", 1536)
    new_data, new_type, new_name, _resized, _orig, _new = resize_image_if_needed(
        file_data, file_type, file_name, max_size
    )
    return new_data, new_type, new_name


def parse_video_data_url(url: str) -> tuple[str, str, str]:
    """Split a FLAI ``data:video/...`` URL into (file_data, file_type, file_name).

    Unlike an image, a clip is never resized on the way in: it is written to disk
    and handed to the queue, and the frame extraction decides the pixels.
    """
    if not isinstance(url, str) or not url.startswith("data:"):
        raise ApiImageRejectedError("Only data: URLs are supported for video content parts")
    header, separator, payload = url.partition(",")
    if not separator or "base64" not in header:
        raise ApiImageRejectedError("The video data URL must be base64 encoded")
    file_type = header[len("data:") :].split(";", 1)[0].strip()
    if not file_type.startswith("video/"):
        raise ApiImageRejectedError("The video part must carry a video/* data: URL")
    file_data = payload.strip()
    if not file_data:
        raise ApiImageRejectedError("The video data URL is empty")
    extension = (file_type.split("/", 1)[1] or "mp4").strip() or "mp4"
    return file_data, file_type, f"video.{extension}"


def normalize_chat_messages(messages: Any) -> tuple[str, list[dict[str, str]], list[dict[str, str]]]:
    """Return the user text, the images and the clip of an OpenAI request.

    Up to ``MAX_CHAT_IMAGES`` image parts are kept (parity with the web
    multi-attachment chat); parts beyond the cap are rejected with a
    localized error instead of being silently mis-attached. A clip arrives as a
    FLAI extension part, ``{"type": "video_url", "video_url": {"url": "data:video/mp4;base64,…"}}``,
    one per request and never together with images.
    """
    if not isinstance(messages, list) or not messages:
        raise ApiImageRejectedError("'messages' must be a non-empty array")

    texts: list[str] = []
    images: list[dict[str, str]] = []
    videos: list[dict[str, str]] = []
    max_images = current_app.config.get("MAX_CHAT_IMAGES", 4)
    for message in messages:
        if not isinstance(message, dict):
            raise ApiImageRejectedError("Each entry of 'messages' must be an object")

        role = message.get("role")
        if role not in ("user", "assistant", "system", "developer"):
            raise ApiImageRejectedError("Each message needs a supported 'role'")

        content = message.get("content")
        if content is None:
            continue
        if isinstance(content, str):
            if content:
                texts.append(content)
            continue
        if not isinstance(content, list):
            raise ApiImageRejectedError("Message content must be a string or an array of parts")

        for part in content:
            if not isinstance(part, dict):
                raise ApiImageRejectedError("Each content part must be an object")
            part_type = part.get("type")
            if part_type == "text":
                part_text = part.get("text")
                if isinstance(part_text, str) and part_text:
                    texts.append(part_text)
            elif part_type == "image_url":
                if len(images) >= max_images:
                    raise ApiImageRejectedError("max_images_reached", max=str(max_images))
                image_url = part.get("image_url")
                url = image_url.get("url") if isinstance(image_url, dict) else image_url
                if not isinstance(url, str):
                    raise ApiImageRejectedError("Only data: URLs are supported for image content parts")
                file_data, file_type, file_name = parse_data_url(url)
                images.append({"file_data": file_data, "file_type": file_type, "file_name": file_name})
            elif part_type in ("video_url", "video"):
                if videos:
                    raise ApiImageRejectedError("Only one video per message is supported")
                if images:
                    raise ApiImageRejectedError("A video cannot be combined with images")
                video_url = part.get("video_url") or part.get("video") or {}
                url = video_url.get("url") if isinstance(video_url, dict) else video_url
                if not isinstance(url, str):
                    raise ApiImageRejectedError("Only data: URLs are supported for video content parts")
                file_data, file_type, file_name = parse_video_data_url(url)
                limit_mb = int(current_app.config.get("MAX_DOCUMENT_SIZE_MB", 25) or 0)
                size = len(file_data) * 3 // 4
                if limit_mb and size > limit_mb * 1024 * 1024:
                    raise ApiImageRejectedError("max_video_size_reached", max=str(limit_mb))
                videos.append({"file_data": file_data, "file_type": file_type, "file_name": file_name})
            else:
                raise ApiImageRejectedError("Unsupported content part type: %s", part_type)

    text = "\n".join(texts).strip()
    if not text and not images and not videos:
        raise ApiImageRejectedError("'messages' contains no text, image or video content")
    return text, images, videos


def _build_user_content(
    text: str, images: list[dict[str, Any]] | None, videos: list[dict[str, Any]] | None = None
) -> str:
    """Serialize a user turn the way the web route stores it.

    Attachment parts carry their disk ``file_path`` (never the raw base64), so
    a history reload — web or API — ships only plain paths. Callers that still
    pass base64 without a stored file keep it as a fallback source.
    """
    content: list[dict[str, Any]] = []
    if text:
        content.append({"type": "text", "text": text})
    for img in images or []:
        part: dict[str, Any] = {"type": "image"}
        for key in ("file_type", "file_name", "file_path"):
            if img.get(key):
                part[key] = img[key]
        if not part.get("file_path") and img.get("file_data"):
            part["file_data"] = img["file_data"]
        content.append(part)
    for clip in videos or []:
        part = {"type": "video"}
        for key in ("file_type", "file_name", "file_path"):
            if clip.get(key):
                part[key] = clip[key]
        content.append(part)
    return json.dumps(content, ensure_ascii=False)


def _enqueue_chat_data(
    text: str,
    images: list[dict[str, str]] | None,
    request_type: str,
    message_id: int,
    preview: str,
    response_style: str,
) -> dict[str, Any]:
    """Build the web-shaped request_data for a text or image chat task.

    Mirrors the web route: the first image keeps the legacy ``file_data``
    columns, the full list travels in ``images`` so the slow worker runs the
    joint multi-image call with the per-image fallback.
    """
    images = images or []
    data: dict[str, Any] = {
        "type": request_type,
        "text": text,
        "preview": preview,
        "response_style": response_style,
        "stream": True,
        # A service account speaks for itself: the chat must not introduce it by
        # the account's own name (the voice columns are such accounts).
        "api_request": True,
    }
    if request_type == "image":
        first = images[0]
        data.update(
            {
                "file_data": first["file_data"],
                "file_type": first["file_type"],
                "file_name": first["file_name"],
                "images": [img["file_data"] for img in images],
            }
        )
    else:
        data["current_message_id"] = message_id
    return data


def enqueue_chat(
    api_user: dict[str, Any],
    session_id: str,
    text: str,
    images: list[dict[str, str]] | None = None,
    videos: list[dict[str, str]] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Persist an API user turn and submit it to the normal chat queue.

    Returns the queue task id and position info. The task is always a web-shaped
    text, image or clip task, so the LLM router — not the API — decides what
    happens; a clip takes the same WeMM-or-frames path the web chat does.
    """
    images = images or []
    videos = videos or []
    login = api_user["login"]
    lang = api_user.get("language", "ru")
    response_style = api_user.get("response_style", DEFAULT_RESPONSE_STYLE)
    service_class = api_user.get("service_class", DEFAULT_SERVICE_CLASS)

    # Save every image to disk so the persisted content JSON carries plain
    # file_path parts (same storage layout as the web multi-attachment chat).
    uploaded: list[dict[str, Any]] = []
    for img in images:
        path = save_uploaded_file(
            file_data=img["file_data"],
            filename=img["file_name"],
            session_id=session_id,
            upload_folder=current_app.config["UPLOAD_FOLDER"],
            user_id=login,
        )
        if path:
            img["file_path"] = path
        uploaded.append(img)

    file_data = file_type = file_name = file_path = None
    if images:
        file_data = images[0]["file_data"]
        file_type = images[0]["file_type"]
        file_name = images[0]["file_name"]
        file_path = images[0].get("file_path")

    uploaded_videos: list[dict[str, Any]] = []
    for clip in videos:
        path = save_uploaded_file(
            file_data=clip["file_data"],
            filename=clip["file_name"],
            session_id=session_id,
            upload_folder=current_app.config["UPLOAD_FOLDER"],
            user_id=login,
        )
        if path:
            clip["file_path"] = path
        uploaded_videos.append(clip)

    message_id = save_message(
        session_id,
        "user",
        _build_user_content(text, uploaded, uploaded_videos),
        file_data,
        file_type,
        file_name,
        file_path,
        user_id=login,
        response_style=response_style,
    )
    update_session_visit(login, session_id)

    preview = text[:PREVIEW_CHARS] if text else (file_name or "")
    if uploaded_videos:
        from app.video_mode import mode_for_request

        clip = uploaded_videos[0]
        mode = mode_for_request()
        request_type = {"wemm": "video_understand", "hybrid": "video_frames"}.get(mode, "text")
        preview = f"{text[:PREVIEW_CHARS]}..." if text else (clip["file_name"] or "Video")
        request_data = {
            "type": request_type,
            "text": text,
            "current_message_id": message_id,
            "preview": preview,
            "response_style": response_style,
            "stream": False,
            "api_request": True,
        }
        if request_type != "text":
            request_data.update(
                {
                    "video_path": clip.get("file_path"),
                    "video_type": clip["file_type"],
                    "video_name": clip["file_name"],
                }
            )
    elif images:
        preview = f"{preview}..." if text else (file_name or "Image")
        request_type = "image"
        request_data = _enqueue_chat_data(text, images, request_type, message_id, preview, response_style)
    else:
        preview = f"{preview}..." if text else "Text request"
        request_type = "text"
        request_data = _enqueue_chat_data(text, images, request_type, message_id, preview, response_style)

    task_id, queue_info = get_request_queue().add_request(login, session_id, request_data, service_class, lang)
    return str(task_id), dict(queue_info)


def _next_task_id(event_data: dict[str, Any]) -> str | None:
    """Return the requeued task id when a completed envelope is not final."""
    inner = event_data.get("result")
    if isinstance(inner, dict) and inner.get("status") == "queued":
        return inner.get("request_id")
    return None


def _read_events(pubsub: Any, active_id: str) -> dict[str, Any] | None:
    """Drain the pub/sub stream and return the terminal result for *active_id*."""
    while True:
        message = pubsub.get_message(timeout=RESULT_POLL_INTERVAL_S)
        if not message or message.get("type") != "message":
            return None
        try:
            envelope = json.loads(message["data"])
        except (TypeError, ValueError):
            continue
        if envelope.get("type") != "result_completed":
            continue
        data = envelope.get("data") or {}
        if data.get("task_id") != active_id:
            continue
        return data


def wait_for_result(login: str, task_id: str, timeout_s: float) -> dict[str, Any]:
    """Block until a queued task reaches a terminal state, following requeues.

    The queue requeues a fast CPU phase onto the slow GPU worker, so an outer
    "completed" envelope may only mean "this phase finished". Nested requeues are
    followed until a task returns a real result, an error, or the wait budget runs out.
    """
    queue = get_request_queue()
    client = get_redis_client()
    pubsub = client.pubsub()
    pubsub.subscribe(f"user:events:{login}")

    active_id = task_id
    deadline = time.monotonic() + timeout_s
    try:
        while True:
            stored = queue.check_result(active_id)
            if stored:
                nxt = _next_task_id(stored)
                if nxt:
                    if not _register_requeued_api_task(login, active_id, nxt):
                        raise ApiTaskError("Task %s failed", active_id)
                    active_id = nxt
                    continue
                return _resolve_terminal(active_id, stored)

            event_data = _read_events(pubsub, active_id)
            if event_data is not None:
                nxt = _next_task_id(event_data)
                if nxt:
                    if not _register_requeued_api_task(login, active_id, nxt):
                        raise ApiTaskError("Task %s failed", active_id)
                    active_id = nxt
                    continue
                return _resolve_terminal(active_id, event_data)

            if time.monotonic() >= deadline:
                raise ApiTaskTimeoutError(active_id)
    finally:
        _close_pubsub(pubsub, client)


def _register_requeued_api_task(login: str, previous_id: str, next_id: str) -> bool:
    """Carry API-task ownership to a requeued child task before following it."""
    metadata = get_api_task_owner(previous_id)
    if not metadata:
        return False
    if metadata.get("login") != login:
        return False
    return register_api_task(
        {"login": login},
        next_id,
        metadata.get("session_id", ""),
        metadata.get("endpoint", ""),
        only_if_absent=True,
    )


def _task_error(message: str, inner: dict[str, Any]) -> ApiTaskError:
    """An ApiTaskError that keeps the HTTP status the subsystem named.

    The queue result carries ``http_status`` when the failing subsystem knows
    the right code (camera: 404 unknown room, 403 denied, 503 down); the route
    turns it into a 4xx/5xx answer instead of a blanket 500.
    """
    exc = ApiTaskError(message)
    try:
        exc.status_code = int(inner.get("http_status") or 0) or None
    except (TypeError, ValueError):
        exc.status_code = None
    return exc


def _resolve_terminal(task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Turn a terminal queue payload into the inner result or raise."""
    if payload.get("status") == "error":
        inner = payload.get("result") or {}
        error = inner.get("error") or payload.get("error")
        if isinstance(error, str) and error.startswith("⚠️ "):
            raise _task_error(error, inner)
        raise ApiTaskError("Task %s failed", task_id)

    inner = payload.get("result")
    if not isinstance(inner, dict):
        raise ApiTaskError("Task %s returned no result", task_id)
    if inner.get("is_error") and "response" not in inner:
        # A handler failed without producing an answer. Chat errors that carry a
        # persisted response stay 200 so the caller sees the same ⚠️ text the web
        # chat shows, matching OpenAI's "the model answered" semantics.
        error = inner.get("error")
        if isinstance(error, str) and error.startswith("⚠️ "):
            raise _task_error(error, inner)
        raise ApiTaskError("Task %s failed", task_id)
    nxt = _next_task_id({"result": inner})
    if nxt:
        raise ApiTaskError("Task %s was requeued to %s without a follow-up", task_id, nxt)
    return inner


def _close_pubsub(pubsub: Any, client: Any) -> None:
    with contextlib.suppress(Exception):
        pubsub.unsubscribe()
    with contextlib.suppress(Exception):
        client.close()


def _int_or_zero(value: Any) -> int:
    return value if isinstance(value, int) and value > 0 else 0


# Media handlers save their message as this envelope so the web UI can render a
# prefix ("Image generated for: ...") above the request. The API spoke the same
# envelope verbatim (measured 2026-12-13: an image request answered with
# {"prefix": "\U0001f3a8 \u0418\u0437\u043e\u0431\u0440\u0430\u0436\u0435\u043d\u0438\u0435 ...", "text": "..."}).
_ENVELOPE_KEYS = {"prefix", "text", "lyrics"}


def unwrap_message_text(text: Any) -> str:
    """Return the prose of a stored message, unwrapping the media envelope."""
    if not isinstance(text, str) or not text:
        return ""
    stripped = text.lstrip()
    if not stripped.startswith("{"):
        return text
    try:
        data = json.loads(stripped)
    except (ValueError, TypeError):
        return text
    if not isinstance(data, dict) or "prefix" not in data or not set(data) <= _ENVELOPE_KEYS:
        return text
    joined = f"{data.get('prefix') or ''}{data.get('text') or ''}".strip()
    return joined or text


def result_text(result: dict[str, Any]) -> str:
    """The answer text of a queue result, whatever shape the handler returned.

    Most handlers return ``response``. A handler that saves several messages —
    the camera fan-out stores one snapshot per room and then the composed
    answer — returns the messages themselves, and reading only ``response``
    turned a successful task into an empty completion, which the caller reports
    as "the model returned no answer". The last message that carries text is
    the answer.
    """
    text = unwrap_message_text(result.get("response"))
    if text:
        return text
    messages = result.get("messages")
    if isinstance(messages, list):
        for message in reversed(messages):
            candidate = message.get("response") if isinstance(message, dict) else None
            candidate = unwrap_message_text(candidate)
            if candidate:
                return candidate
    return ""


def serialize_chat_completion(result: dict[str, Any], task_id: str, session_id: str) -> dict[str, Any]:
    """Build an OpenAI ``chat.completion`` body from a queue result."""
    prompt_tokens = _int_or_zero(result.get("prompt_tokens"))
    completion_tokens = _int_or_zero(result.get("completion_tokens"))
    return {
        "id": f"chatcmpl-{task_id}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": API_CHAT_MODEL,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": result_text(result)},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
        "flai_session_id": session_id,
    }


def _now() -> float:
    """Monotonic clock seam, kept separate so streaming can be tested."""
    return time.monotonic()


def _sse(payload: dict[str, Any]) -> str:
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


SSE_DONE = "data: [DONE]\n\n"
SSE_HEARTBEAT_S = 15.0
SSE_POLL_INTERVAL_S = 0.5


def _translate(translate: Any, msgid: str, *args: Any) -> str:
    text = translate(msgid) if translate else msgid
    return text % args if args else text


def _chunk(
    task_id: str,
    created: int,
    delta: dict[str, Any],
    finish_reason: str | None = None,
    usage: dict[str, int] | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Build one ``chat.completion.chunk`` body."""
    body: dict[str, Any] = {
        "id": f"chatcmpl-{task_id}",
        "object": "chat.completion.chunk",
        "created": created,
        "model": API_CHAT_MODEL,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    if usage is not None:
        body["choices"] = []
        body["usage"] = usage
    if session_id:
        body["flai_session_id"] = session_id
    return body


def _error_payload(message: str, code: str) -> dict[str, Any]:
    return {"error": {"message": message, "type": "server_error", "param": None, "code": code}}


def _stream_terminal(
    status: str,
    result: dict[str, Any],
    task_id: str,
    created: int,
    emitted: str,
    session_id: str,
    include_usage: bool,
    translate: Any,
) -> Any:
    """Yield the closing chunks of a finished task and terminate the stream."""
    if status == "error":
        message = (result or {}).get("error")
        if not isinstance(message, str) or not message.startswith("⚠️ "):
            message = _translate(translate, "Task %s failed", task_id)
        yield _sse(_error_payload(message, "task_failed"))
        yield SSE_DONE
        return
    if result.get("is_error") and "response" not in result:
        yield _sse(_error_payload(_translate(translate, "Task %s failed", task_id), "task_failed"))
        yield SSE_DONE
        return

    final_text = result_text(result or {})
    if final_text.startswith(emitted):
        tail = final_text[len(emitted) :]
    elif emitted:
        # Post-processing rewrote the answer after tokens went out; the client
        # already has a complete, coherent stream, so do not duplicate it.
        tail = ""
    else:
        tail = final_text
    if tail:
        yield _sse(_chunk(task_id, created, {"content": tail}))

    yield _sse(_chunk(task_id, created, {}, finish_reason="stop", session_id=session_id))
    if include_usage:
        prompt_tokens = _int_or_zero((result or {}).get("prompt_tokens"))
        completion_tokens = _int_or_zero((result or {}).get("completion_tokens"))
        yield _sse(
            _chunk(
                task_id,
                created,
                {},
                usage={
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                },
            )
        )
    yield SSE_DONE


def stream_chat(
    login: str,
    task_id: str,
    session_id: str,
    include_usage: bool = False,
    timeout_s: float | None = None,
    translate: Any = None,
) -> Any:
    """Yield OpenAI SSE chunks for a queued task, following requeued phases.

    Tokens are forwarded as they are produced. Progress events and tokens that
    belong to another task are dropped: an API caller only sees the answer.
    A client disconnect closes the subscription without cancelling the task, so
    the answer still lands in the web chat.
    """
    if timeout_s is None:
        timeout_s = current_app.config.get("API_SYNC_MAX_WAIT", 600)

    queue = get_request_queue()
    client = get_redis_client()
    pubsub = client.pubsub()
    pubsub.subscribe(f"user:events:{login}")

    active_id = task_id
    created = int(time.time())
    emitted: list[str] = []
    deadline = _now() + timeout_s
    last_beat = _now()

    try:
        yield _sse(_chunk(task_id, created, {"role": "assistant"}, session_id=session_id))
        while True:
            message = pubsub.get_message(timeout=SSE_POLL_INTERVAL_S)
            if message and message.get("type") == "message":
                try:
                    envelope = json.loads(message["data"])
                except (TypeError, ValueError):
                    envelope = {}
                kind = envelope.get("type")
                data = envelope.get("data") or {}
                if data.get("task_id") != active_id or not isinstance(data, dict):
                    envelope = {}
                elif kind == "stream_token" and data.get("token"):
                    emitted.append(data["token"])
                    yield _sse(_chunk(active_id, created, {"content": data["token"]}))
                elif kind == "result_completed":
                    nxt = _next_task_id(data)
                    if nxt:
                        if not _register_requeued_api_task(login, active_id, nxt):
                            yield _sse(
                                _error_payload(_translate(translate, "Task %s failed", active_id), "task_failed")
                            )
                            yield SSE_DONE
                            return
                        active_id = nxt
                        continue
                    yield from _stream_terminal(
                        data.get("status", "completed"),
                        data.get("result") or {},
                        active_id,
                        created,
                        "".join(emitted),
                        session_id,
                        include_usage,
                        translate,
                    )
                    return
            else:
                stored = queue.check_result(active_id)
                if stored:
                    nxt = _next_task_id(stored)
                    if nxt:
                        if not _register_requeued_api_task(login, active_id, nxt):
                            yield _sse(
                                _error_payload(_translate(translate, "Task %s failed", active_id), "task_failed")
                            )
                            yield SSE_DONE
                            return
                        active_id = nxt
                        continue
                    yield from _stream_terminal(
                        stored.get("status", "completed"),
                        stored.get("result") or {},
                        active_id,
                        created,
                        "".join(emitted),
                        session_id,
                        include_usage,
                        translate,
                    )
                    return

            now = _now()
            if now - last_beat >= SSE_HEARTBEAT_S:
                last_beat = now
                yield ": ping\n\n"
            if now >= deadline:
                message_text = _translate(translate, "Task %s is still running and was not cancelled", active_id)
                yield _sse(_error_payload(message_text, "task_timeout"))
                yield SSE_DONE
                return
    finally:
        _close_pubsub(pubsub, client)


API_EMBEDDINGS_SESSION = "api"


def enqueue_embeddings(api_user: dict[str, Any], texts: list[str]) -> str:
    """Queue a batch embedding request.

    Embeddings are stateless: no chat session is created, no message is
    persisted and nothing appears in the user's chat. The task still goes
    through the queue so it holds the GPU lock like every other model call.
    """
    request_data = {"type": "api_embedding", "input": texts, "stream": False}
    task_id, _queue_info = get_request_queue().add_request(
        api_user["login"],
        API_EMBEDDINGS_SESSION,
        request_data,
        api_user.get("service_class", DEFAULT_SERVICE_CLASS),
        api_user.get("language", "ru"),
    )
    return str(task_id)


def enqueue_transcription(
    api_user: dict[str, Any],
    file_data: str,
    file_type: str | None,
    file_name: str | None,
    language: str | None = None,
) -> str:
    """Queue an audio transcription request.

    Like embeddings this is stateless: the dedicated ``api_transcribe`` task type
    writes no chat message and opens no usage account, so the transcript reaches
    the caller only through the API response. ``language`` overrides the account
    language for this call only.
    """
    request_data = {
        "type": "api_transcribe",
        "file_data": file_data,
        "file_type": file_type,
        "file_name": file_name,
        "stream": False,
    }
    task_id, _queue_info = get_request_queue().add_request(
        api_user["login"],
        API_EMBEDDINGS_SESSION,
        request_data,
        api_user.get("service_class", DEFAULT_SERVICE_CLASS),
        language or api_user.get("language", "ru"),
    )
    return str(task_id)


def _encode_vector(vector: list[float]) -> str:
    """Encode a vector as base64 little-endian float32, the OpenAI wire format."""
    return base64.b64encode(struct.pack(f"<{len(vector)}f", *vector)).decode("ascii")


def serialize_embeddings(result: dict[str, Any], encoding_format: str = "float") -> dict[str, Any]:
    """Build an OpenAI ``list`` body from a completed embedding task."""
    vectors = result.get("embeddings")
    if not isinstance(vectors, list) or not vectors:
        raise ApiTaskError("Task %s returned no vectors", result.get("task_id", ""))

    encode = _encode_vector if encoding_format == "base64" else list
    return {
        "object": "list",
        "data": [
            {"object": "embedding", "index": index, "embedding": encode(vector)} for index, vector in enumerate(vectors)
        ],
        "model": API_EMBEDDINGS_MODEL,
        "usage": {"prompt_tokens": 0, "total_tokens": 0},
    }
