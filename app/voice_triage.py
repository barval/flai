"""Voice-dialog triage helpers and the three-layer action map.

The triage call is a compact LLM decision, not a keyword filter: it returns one
JSON action from the closed vocabulary below. Layer 1 is ordinary conversation;
layer 2 covers fast local actions (time, reminders, FLAI help); layer 3 covers
search, RAG, reasoning, media, camera and other longer workflows.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"

LAYER_DIALOG = 1
LAYER_LOCAL = 2
LAYER_EXTERNAL = 3

ACTION_LAYERS: dict[str, int] = {
    "dialog": LAYER_DIALOG,
    "time": LAYER_LOCAL,
    "reminder": LAYER_LOCAL,
    "flai_help": LAYER_LOCAL,
    "search": LAYER_EXTERNAL,
    "rag": LAYER_EXTERNAL,
    "reasoning": LAYER_EXTERNAL,
    "search_reasoning": LAYER_EXTERNAL,
    "camera": LAYER_EXTERNAL,
    "image": LAYER_EXTERNAL,
    "video": LAYER_EXTERNAL,
    "music": LAYER_EXTERNAL,
    "history": LAYER_EXTERNAL,
    "crawl": LAYER_EXTERNAL,
    "remember": LAYER_EXTERNAL,
    "task": LAYER_EXTERNAL,
}

ACTION_ALIASES: dict[str, str] = {
    "none": "dialog",
    "chat": "dialog",
    "smalltalk": "dialog",
    "schedule": "reminder",
    "alarm": "reminder",
    "help": "flai_help",
    "reasoning_web": "search_reasoning",
    "web_search": "search",
    "document": "rag",
    "documents": "rag",
    "generate_image": "image",
    "generate_video": "video",
    "generate_music": "music",
    "background_task": "task",
}

VOICE_TRIAGE_ACTIONS = tuple(ACTION_LAYERS)

LONG_HANDOFF_ACTIONS = frozenset({"video", "task"})
ACTION_PRELUDE_CATEGORY: dict[str, str] = {
    "search": "search",
    "search_reasoning": "search",
    "rag": "documents",
    "history": "documents",
    "crawl": "documents",
    "remember": "documents",
    "reasoning": "reasoning",
    "image": "media",
    "music": "media",
    "video": "long_handoff",
    "task": "long_handoff",
    "camera": "camera",
}
PRELUDE_STYLES = ("neutral", "friendly", "professional", "academic", "funny")
PRELUDE_CATEGORIES = ("search", "documents", "reasoning", "media", "camera", "long_handoff")
PRELUDE_MIN_VARIANTS = 5


def prelude_category(action: str) -> str:
    return ACTION_PRELUDE_CATEGORY.get(action, "reasoning")


def is_long_handoff(action: str) -> bool:
    return action in LONG_HANDOFF_ACTIONS


def load_prelude_sets(lang: str) -> dict[str, dict[str, list[str]]]:
    path = PROMPTS_DIR / lang / "voice_preludes_by_style.json"
    if not path.is_file():
        path = PROMPTS_DIR / "en" / "voice_preludes_by_style.json"
    return cast("dict[str, dict[str, list[str]]]", json.loads(path.read_text(encoding="utf-8")))


def pick_prelude(
    lang: str,
    style: str,
    category: str,
    recent: list[str] | None = None,
    rng: random.Random | None = None,
) -> str:
    """Pick a localized layer-3 prelude, avoiding the last phrases when possible."""
    data = load_prelude_sets(lang)
    style_key = style if style in data else "neutral"
    pool = data.get(style_key, {}).get(category) or data.get("neutral", {}).get(category) or []
    if not pool:
        return ""
    recent_set = set(recent or [])
    candidates = [phrase for phrase in pool if phrase not in recent_set] or list(pool)
    chooser = rng or random
    return chooser.choice(candidates)


@dataclass(frozen=True)
class TriageDecision:
    action: str
    layer: int
    query: str = ""
    when: str = ""
    text: str = ""
    reply: str = ""
    confidence: float = 0.0


class TriageParseError(ValueError):
    """The model answer was not a valid triage JSON object."""


def _first_json_object(text: str) -> str | None:
    """First balanced JSON object in model output (string-aware)."""
    if not isinstance(text, str):
        return None
    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        escaped = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start : i + 1]
        start = text.find("{", start + 1)
    return None


def normalize_action(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    key = raw.strip().lower().replace("-", "_").replace(" ", "_")
    if key in ACTION_LAYERS:
        return key
    return ACTION_ALIASES.get(key)


def parse_triage_json(raw: str, *, combined: bool = False) -> TriageDecision:
    """Parse one triage JSON answer; raise TriageParseError for a bad shape."""
    candidate = _first_json_object(raw)
    if candidate is None:
        raise TriageParseError("no JSON object in triage answer")
    try:
        data = json.loads(candidate)
    except (json.JSONDecodeError, TypeError) as exc:
        raise TriageParseError("invalid triage JSON") from exc
    if not isinstance(data, dict):
        raise TriageParseError("triage JSON must be an object")

    action = normalize_action(data.get("action", data.get("intent")))
    if action is None:
        raise TriageParseError(f"unknown triage action: {data.get('action')!r}")

    def text_field(name: str) -> str:
        value = data.get(name, "")
        return str(value).strip() if value is not None else ""

    confidence_raw = data.get("confidence", 0.0)
    try:
        confidence = float(confidence_raw)
    except (TypeError, ValueError):
        confidence = 0.0
    if confidence > 1.0:
        confidence = 1.0
    if confidence < 0.0:
        confidence = 0.0

    reply = text_field("reply") if combined else ""
    return TriageDecision(
        action=action,
        layer=ACTION_LAYERS[action],
        query=text_field("query"),
        when=text_field("when"),
        text=text_field("text"),
        reply=reply,
        confidence=confidence,
    )


def load_triage_template(lang: str, *, combined: bool = False) -> str:
    name = "voice_triage_combined.template" if combined else "voice_triage.template"
    path = PROMPTS_DIR / lang / name
    if not path.is_file():
        path = PROMPTS_DIR / "en" / name
    return path.read_text(encoding="utf-8")


def render_triage_system_prompt(
    lang: str,
    *,
    combined: bool = False,
    current_time_str: str = "",
    style_instruction: str = "",
    voice_gender_instruction: str = "",
) -> str:
    template = load_triage_template(lang, combined=combined)
    return template.format(
        response_language="русский" if lang == "ru" else "English",
        current_time_str=current_time_str,
        style_instruction=style_instruction,
        voice_gender_instruction=voice_gender_instruction,
    )


def build_triage_messages(
    system_prompt: str,
    transcript: str,
    history: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    messages = [{"role": "system", "content": system_prompt}]
    for item in history or []:
        messages.append({"role": item["role"], "content": item["content"]})
    messages.append({"role": "user", "content": transcript})
    return messages
