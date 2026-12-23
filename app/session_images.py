"""Images already present in a chat session or a background task.

A follow-up question about an earlier image must not require uploading it again.
This module lists images on the active branch, gives each a stable id
(``message_id:index``), formats the short catalogue for the chat prompt and router,
and loads the bytes only after path containment inside the caller's own session.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
from typing import Any, cast

MAX_LISTED_IMAGES = 50
IMAGE_CONTEXT_LIMIT = 12
ROUTER_IMAGE_LIMIT = 5
MAX_IMAGE_BYTES = 64 * 1024 * 1024

_ORIGIN_LABELS = {
    "user": ("user attachment", "вложение пользователя"),
    "camera": ("camera snapshot", "снимок камеры"),
    "generated": ("generated image", "сгенерированное изображение"),
}


def _is_image_part(part: dict[str, Any]) -> bool:
    return str(part.get("type") or "") == "image" or str(part.get("file_type") or "").startswith("image/")


def _origin(row: dict[str, Any]) -> str:
    role = str(row.get("role") or "")
    model_type = str(row.get("model_type") or "")
    if role == "user":
        return "user"
    if model_type == "camera":
        return "camera"
    if model_type in ("image_gen", "image_edit"):
        return "generated"
    return "generated" if role == "assistant" else "user"


def _caption(row: dict[str, Any]) -> str:
    try:
        from app.db import _extract_text_content

        text = _extract_text_content(str(row.get("content") or ""))
    except Exception:  # noqa: BLE001 - a malformed row must not lose the image list
        text = ""
    return " ".join(str(text or "").split())[:160]


def images_from_message_row(row: dict[str, Any]) -> list[dict[str, Any]]:
    """The image attachments of one stored message, in reading order."""
    raw_id = row.get("id")
    try:
        message_id: Any = int(str(raw_id))
    except (TypeError, ValueError):
        message_id = raw_id
    content = row.get("content")
    parsed: Any = None
    if isinstance(content, str) and content.strip().startswith(("[", "{")):
        try:
            parsed = json.loads(content)
        except (TypeError, ValueError):
            parsed = None
    parts = parsed if isinstance(parsed, list) else []
    caption = _caption(row)
    role = str(row.get("role") or "")
    origin = _origin(row)
    row_is_image = str(row.get("file_type") or "").startswith("image/")
    images: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(part: dict[str, Any], fallback_path: str | None = None) -> None:
        path = str(part.get("file_path") or fallback_path or "").strip()
        if not path or path in seen:
            return
        file_name = str(part.get("file_name") or row.get("file_name") or os.path.basename(path))
        file_type = str(part.get("file_type") or row.get("file_type") or mimetypes.guess_type(file_name)[0] or "")
        if file_type and not file_type.startswith("image/"):
            return
        if not file_type:
            file_type = "image/png"
        seen.add(path)
        images.append(
            {
                "id": f"{message_id}:{len(images)}",
                "message_id": message_id,
                "role": role,
                "origin": origin,
                "file_path": path,
                "file_name": file_name,
                "file_type": file_type,
                "caption": caption,
                "timestamp": str(row.get("timestamp") or ""),
            }
        )

    first_image_part = True
    for part in parts:
        if not isinstance(part, dict) or not _is_image_part(part):
            continue
        add(part, row.get("file_path") if first_image_part else None)
        first_image_part = False
    if row_is_image and row.get("file_path"):
        add(row)
    return images


def list_session_images(
    session_id: str, user_id: str | None = None, limit: int | None = MAX_LISTED_IMAGES
) -> list[dict[str, Any]]:
    """Images on the active branch of a session, oldest first.

    With ``user_id`` the session must belong to that account: a tool context can
    never widen access to another user's session by naming its id.
    """
    if not session_id:
        return []
    from app import db
    from app.database import get_db

    with get_db() as conn:
        cursor = conn.cursor()
        if user_id is not None:
            cursor.execute("SELECT user_id FROM chat_sessions WHERE id = %s", (session_id,))
            session_row = cursor.fetchone()
            if not session_row or str(session_row["user_id"]) != str(user_id):
                return []
        path_ids, _leaf = db._session_path_ids(cursor, session_id)
        if not path_ids:
            return []
        cursor.execute(
            "SELECT id, role, content, file_type, file_name, file_path, model_type, timestamp "
            "FROM messages WHERE session_id = %s AND id = ANY(%s::int[]) "
            "ORDER BY timestamp ASC, id ASC",
            (session_id, path_ids),
        )
        rows = [dict(row) for row in cursor.fetchall()]
    images: list[dict[str, Any]] = []
    for row in rows:
        for image in images_from_message_row(row):
            image["scope"] = session_id
            images.append(image)
    if limit is not None and limit > 0:
        images = images[-limit:]
    return images


def images_from_task(task_id: str, task_images: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """The attached images of one background task, addressed by task file name."""
    if not task_id:
        return []
    images: list[dict[str, Any]] = []
    for index, part in enumerate(task_images or []):
        if not isinstance(part, dict) or not part.get("file_path"):
            continue
        file_name = str(part.get("file_name") or os.path.basename(str(part["file_path"])))
        file_type = str(part.get("file_type") or mimetypes.guess_type(file_name)[0] or "image/png")
        images.append(
            {
                "id": f"task:{index}",
                "message_id": None,
                "role": "user",
                "origin": "user",
                "file_path": str(part["file_path"]),
                "file_name": file_name,
                "file_type": file_type,
                "caption": "",
                "timestamp": "",
                "scope": task_id,
            }
        )
    return images


def select_image(images: list[dict[str, Any]], query: str | None = None) -> dict[str, Any] | None:
    """Resolve an image by id, message id, file name, or default to the newest."""
    if not images:
        return None
    raw = str(query or "").strip()
    if not raw or raw.casefold() in {"last", "latest", "последнее", "последняя", "последний"}:
        return images[-1]
    lowered = raw.casefold()
    for image in reversed(images):
        if str(image.get("id") or "").casefold() == lowered:
            return cast(dict[str, Any], image)
    if raw.isdigit():
        matches = [image for image in images if str(image.get("message_id")) == raw]
        if len(matches) == 1:
            return matches[0]
        return None
    wanted = os.path.basename(raw).casefold()
    matches = [
        image
        for image in images
        if str(image.get("file_name") or "").casefold() == lowered
        or os.path.basename(str(image.get("file_name") or "")).casefold() == wanted
    ]
    if matches:
        return matches[-1]
    partial = [image for image in images if lowered and lowered in str(image.get("file_name") or "").casefold()]
    if len(partial) == 1:
        return partial[0]
    return None


def _origin_label(origin: str, lang: str) -> str:
    labels = _ORIGIN_LABELS.get(origin, _ORIGIN_LABELS["generated"])
    return labels[1] if lang == "ru" else labels[0]


def _image_descriptor(image: dict[str, Any], lang: str) -> str:
    parts = [f"image_id={image.get('id')}", _origin_label(str(image.get("origin") or ""), lang)]
    if image.get("file_name"):
        parts.append(f"file={image.get('file_name')}")
    return "; ".join(parts)


def format_session_images_section(
    images: list[dict[str, Any]], lang: str = "ru", limit: int = IMAGE_CONTEXT_LIMIT
) -> str:
    """The prompt block listing images available to ``view_image``."""
    if not images:
        return ""
    shown = images[-limit:] if limit > 0 else images
    if lang == "ru":
        lines = [
            "# ИЗОБРАЖЕНИЯ, УЖЕ ИМЕЮЩИЕСЯ В РАЗГОВОРЕ",
            "В этом разговоре уже есть перечисленные ниже изображения. Если человек задаёт "
            "уточняющий вопрос об одном из них, не прикрепляя его снова, вызови инструмент "
            "`view_image` с его `image` (image_id или именем файла; без `image` берётся самое "
            "свежее) и вопросом. Не проси прислать изображение заново и не говори, что не видишь "
            "прежние изображения; это обычный чат, а не поиск по истории.",
        ]
        for image in shown:
            line = f"- {_image_descriptor(image, lang)}"
            if image.get("caption"):
                line += f"; earlier message text=\"{image['caption']}\""
            lines.append(line)
        if len(images) > len(shown):
            lines.append(f"- … ещё более старых изображений: {len(images) - len(shown)} (в список не попали).")
        return "\n".join(lines)
    lines = [
        "# IMAGES ALREADY IN THIS CONVERSATION",
        "This conversation already contains the images listed below. When the person asks a "
        "follow-up question about one of them without attaching it again, call `view_image` with "
        "its `image` (an image_id or its file name; omit `image` for the most recent one) and the "
        "question. Do not ask to upload it again and do not say you cannot see earlier images; "
        "this is ordinary chat, not history search.",
    ]
    for image in shown:
        line = f"- {_image_descriptor(image, lang)}"
        if image.get("caption"):
            line += f"; earlier message text=\"{image['caption']}\""
        lines.append(line)
    if len(images) > len(shown):
        lines.append(f"- … {len(images) - len(shown)} older image(s) are not listed.")
    return "\n".join(lines)


def format_router_images_hint(
    images: list[dict[str, Any]], lang: str = "ru", limit: int = ROUTER_IMAGE_LIMIT
) -> str:
    """One compact line for the router/kernel digest."""
    if not images:
        return ""
    shown = images[-limit:]
    items = ", ".join(
        f"{image.get('id')} ({_origin_label(str(image.get('origin') or ''), lang)}"
        + (f", {image.get('file_name')}" if image.get("file_name") else "")
        + ")"
        for image in shown
    )
    if lang == "ru":
        return (
            f"Изображения в этом разговоре: {items}. Если текущий вопрос — о том, что видно на уже "
            "имеющемся изображении (включая количество, надпись или факт с картинки, а также короткий "
            "уточняющий вопрос без упоминания изображения), это обычный чат с инструментом view_image, "
            "а НЕ поиск по истории, камера, поиск по документам, поиск в интернете, рассуждение или "
            "генерация изображения — даже если в документах есть похожие слова."
        )
    return (
        f"Images already in this conversation: {items}. If the current question asks about what is "
        "visible in an existing image (including a count, text or fact from the picture, or a short "
        "follow-up that does not name the image), it is ordinary chat with the view_image tool — NEVER "
        "history search, camera, document search, web search, reasoning or image generation, even when "
        "documents contain similar words."
    )


def load_image_bytes(app: Any, image: dict[str, Any]) -> bytes | None:
    """Read one owned image file, contained inside its session/task upload folder."""
    rel = str(image.get("file_path") or "").strip()
    scope = str(image.get("scope") or image.get("session_id") or image.get("task_id") or "").strip()
    if not rel or not scope:
        return None
    try:
        upload_folder = str(app.config.get("UPLOAD_FOLDER") or "data/uploads")
    except Exception:  # noqa: BLE001 - missing config means no readable image
        return None
    root = os.path.realpath(upload_folder)
    allowed = os.path.realpath(os.path.join(root, scope))
    absolute = os.path.realpath(rel if os.path.isabs(rel) else os.path.join(root, rel))
    try:
        if os.path.commonpath([absolute, allowed]) != allowed or absolute == allowed:
            return None
    except ValueError:
        return None
    if not os.path.isfile(absolute):
        return None
    try:
        if os.path.getsize(absolute) > MAX_IMAGE_BYTES:
            return None
        with open(absolute, "rb") as handle:
            return handle.read()
    except OSError:
        return None


def image_data_url(image: dict[str, Any], raw: bytes) -> str:
    """A data URL carrying the image's real MIME type for the multimodal model."""
    file_type = str(image.get("file_type") or "").strip()
    if not file_type.startswith("image/"):
        file_type = mimetypes.guess_type(str(image.get("file_name") or ""))[0] or "image/png"
    return f"data:{file_type};base64,{base64.b64encode(raw).decode('ascii')}"


def available_images_text(images: list[dict[str, Any]], lang: str = "ru", limit: int = 8) -> str:
    """A short list appended to a not-found refusal so the model can correct its call."""
    shown = images[-limit:]
    return ", ".join(
        f"{image.get('id')} ({image.get('file_name') or 'image'})" for image in shown
    )
