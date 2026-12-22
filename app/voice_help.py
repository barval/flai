"""Human-friendly FLAI help answers for the voice dialog's local layer.

The chat tool ``flai_check`` prints a machine-oriented list of topic ids and
status codes because a model reads it. A person listening to the voice dialog
must get a normal localized answer instead: a curated capabilities summary for
general questions, or a short excerpt of the matching help topic.
"""

from __future__ import annotations

import gettext as gettext_lib
import re
from pathlib import Path
from typing import Any

from app.help_topics import HELP_TOPICS, HelpTopic, load_reference

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROMPTS_DIR = PROJECT_ROOT / "prompts"
_TRANSLATION_CACHE: dict[str, Any] = {}

_TOKEN_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+")

_STOPWORDS = frozenset(
    {
        "как",
        "что",
        "где",
        "когда",
        "почему",
        "зачем",
        "какой",
        "какая",
        "какие",
        "можно",
        "нужно",
        "надо",
        "работает",
        "работают",
        "сделать",
        "настроить",
        "настройка",
        "настройки",
        "помоги",
        "подскажи",
        "расскажи",
        "покажи",
        "кто",
        "ты",
        "тебе",
        "тебя",
        "вопрос",
        "самом",
        "самого",
        "сам",
        "себе",
        "этого",
        "этом",
        "этой",
        "этот",
        "меня",
        "есть",
        "или",
        "для",
        "про",
        "при",
        "над",
        "под",
        "без",
        "the",
        "what",
        "where",
        "when",
        "why",
        "how",
        "does",
        "doesn",
        "work",
        "works",
        "working",
        "can",
        "could",
        "you",
        "your",
        "with",
        "this",
        "that",
        "from",
        "have",
        "about",
        "configure",
        "configuration",
        "settings",
        "help",
        "please",
        "tell",
        "show",
        "flai",
    }
)


def capabilities_text(lang: str) -> str:
    for code in (lang if lang in ("ru", "en") else "en", "en"):
        path = PROMPTS_DIR / code / "voice_help_capabilities.txt"
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    return ""


def _translator(lang: str):
    if lang in _TRANSLATION_CACHE:
        return _TRANSLATION_CACHE[lang]
    translator = None
    path = PROJECT_ROOT / "translations" / lang / "LC_MESSAGES" / "messages.mo"
    try:
        with path.open("rb") as fh:
            translator = gettext_lib.GNUTranslations(fh)
    except (OSError, UnicodeError):
        translator = None
    _TRANSLATION_CACHE[lang] = translator
    return translator


def _localized_title(topic: HelpTopic, lang: str) -> str:
    translator = _translator(lang)
    if translator is None:
        return topic.title
    try:
        return str(translator.gettext(topic.title))
    except Exception:  # noqa: BLE001 - fall back to the source title
        return topic.title


def _query_tokens(text: str) -> list[str]:
    result: list[str] = []
    for raw in _TOKEN_RE.findall(text.lower()):
        if len(raw) >= 3 and raw not in _STOPWORDS and raw not in result:
            result.append(raw)
    return result


def match_help_topic(transcript: str, query: str, lang: str) -> str | None:
    """Return one help topic id matching the already-classified flai_help turn.

    Match the user's own transcript only: the model's ``query`` sometimes echoes
    a prompt description ("вопрос о самом FLAI") and would select an unrelated
    topic.
    """
    tokens = _query_tokens(transcript)
    if not tokens:
        return None
    best_id: str | None = None
    best_score = 0
    for topic in HELP_TOPICS:
        title_text = f"{topic.id} {topic.title} {_localized_title(topic, lang)}".lower()
        reference = load_reference(topic.id, lang).lower()
        score = 0
        for token in tokens:
            if token in title_text:
                score += 5
            elif token in reference:
                score += 1
        if score > best_score:
            best_score = score
            best_id = topic.id
    return best_id if best_score >= 2 else None


def _short_reference(reference: str, limit: int = 600) -> str:
    text = re.sub(r"^#+\s*", "", reference, flags=re.MULTILINE)
    text = re.sub(r"^\s*[-*]\s*", "", text, flags=re.MULTILINE)
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def voice_help_answer(
    transcript: str,
    query: str,
    *,
    lang: str,
    login: str | None,
    app: Any,
) -> str:
    """Localized short answer for a flai_help voice turn (no second LLM call)."""
    topic_id = match_help_topic(transcript, query, lang)
    if topic_id:
        try:
            from app.help_checks import run_check

            result = run_check(topic_id, login=login, lang=lang, app=app)
            lines: list[str] = []
            for finding in result.findings[:2]:
                if finding.text:
                    lines.append(finding.text)
                if finding.advice:
                    lines.append(finding.advice)
            if not lines and result.reference:
                lines.append(_short_reference(result.reference))
            if lines:
                return " ".join(lines)
        except Exception:  # noqa: BLE001 - fall back to the capabilities summary
            pass
    return capabilities_text(lang)
