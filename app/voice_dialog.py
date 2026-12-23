"""Helpers for the stage-1 voice dialog fast path.

The voice dialog is a turn-based conversation over the existing chat queue. It
keeps the prompt small on purpose: only the newest bounded history plus the new
transcript, never the full chat template, tools or the request kernel.
"""

from __future__ import annotations

from typing import Any

VOICE_DIALOG_TYPE = "voice_dialog"

_SENTENCE_END = ".!?…"


def normalize_voice_history(
    messages: list[dict[str, Any]],
    limit: int,
    max_chars: int,
    exclude_id: int | None = None,
) -> list[dict[str, str]]:
    """Return the newest bounded user/assistant text pairs, oldest first."""
    if limit <= 0 or max_chars <= 0:
        return []
    result: list[dict[str, str]] = []
    for message in reversed(messages):
        if len(result) >= limit:
            break
        role = str(message.get("role") or "")
        if role not in ("user", "assistant"):
            continue
        if exclude_id is not None and message.get("id") == exclude_id:
            continue
        content = str(message.get("content") or "").strip()
        if not content:
            continue
        if len(content) > max_chars:
            content = content[:max_chars].rstrip() + "…"
        result.append({"role": role, "content": content})
    result.reverse()
    while result and result[0]["role"] != "user":
        result.pop(0)
    return result


def build_voice_messages(
    history: list[dict[str, str]],
    transcript: str,
    system_prompt: str,
) -> list[dict[str, str]]:
    """Assemble system + bounded history + current spoken turn."""
    messages = [{"role": "system", "content": system_prompt}]
    messages.extend({"role": item["role"], "content": item["content"]} for item in history)
    messages.append({"role": "user", "content": transcript})
    return messages


def voice_gender_instruction(lang: str, gender: str | None) -> str:
    """Tell the spoken model which grammatical gender matches the TTS voice.

    Russian marks past-tense and short-adjective self-references, so a female
    voice answering «я понял» or a male voice answering «я готова» is jarring.
    English mostly does not mark gender, so its line only keeps a consistent
    persona. Unknown values fall back to the TTS default (male).
    """
    female = str(gender or "").strip().lower() == "female"
    if str(lang or "").lower().startswith("ru"):
        if female:
            return (
                "Ты говоришь женским голосом. Согласуй все слова о себе в женском роде "
                "(например: «я поняла», «я готова», «я рада»)."
            )
        return (
            "Ты говоришь мужским голосом. Согласуй все слова о себе в мужском роде "
            "(например: «я понял», «я готов», «я рад»)."
        )
    if female:
        return (
            "You speak with a female voice. Keep self-references consistent with a female "
            "persona whenever the answer language marks gender."
        )
    return (
        "You speak with a male voice. Keep self-references consistent with a male persona "
        "whenever the answer language marks gender."
    )


def cap_voice_answer(text: str, max_tokens: int) -> str:
    """Bound a spoken answer, preferring a complete sentence when cutting."""
    max_chars = max(40, int(max_tokens) * 4)
    if len(text) <= max_chars:
        return text
    head = text[:max_chars]
    cut = max(head.rfind(char) for char in _SENTENCE_END)
    if cut >= 0:
        return head[: cut + 1].rstrip()
    return head.rstrip() + "…"
