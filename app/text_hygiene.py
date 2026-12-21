"""Post-processing guard against accidental foreign-script inserts in answers.

A multilingual model occasionally glues a Chinese/Japanese/Korean word into a
Russian or English sentence without a separator — for example, a Russian word
followed immediately by the CJK word for "remind". Only such glued fragments are
removed; spaced, quoted, code or answer-language CJK is kept, because it may be
the subject of the conversation.
"""

from __future__ import annotations

import re

_CJK_RANGES = (
    "\u3040-\u30ff"  # Hiragana and Katakana
    "\u3400-\u4dbf"  # CJK Unified Ideographs Extension A
    "\u4e00-\u9fff"  # CJK Unified Ideographs
    "\uf900-\ufaff"  # CJK Compatibility Ideographs
    "\uac00-\ud7af"  # Hangul syllables
    "\u1100-\u11ff"  # Hangul Jamo
    "\U00020000-\U0002ebef"  # CJK Unified Ideographs Extensions B-F
)
_CJK_CLASS = f"[{_CJK_RANGES}]"
_CJK_RE = re.compile(f"{_CJK_CLASS}+")
_WORD_RE = re.compile(r"[A-Za-z\u0400-\u04ff\u0500-\u052f]")
_PROTECTED_RE = re.compile(r"```.*?```|~~~.*?~~~|`[^`\n]+`", re.S)


def _clean_segment(segment: str) -> str:
    if not _CJK_RE.search(segment):
        return segment

    def _replace(match: re.Match[str]) -> str:
        left = segment[match.start() - 1] if match.start() > 0 else ""
        right = segment[match.end()] if match.end() < len(segment) else ""
        left_word = bool(left and _WORD_RE.match(left))
        right_word = bool(right and _WORD_RE.match(right))
        if not (left_word or right_word):
            return match.group(0)
        return " " if left_word and right_word else ""

    return _CJK_RE.sub(_replace, segment)


_RU_NO_TEXT_RE = re.compile(
    r"\bTEKST\s+(?:OTSTSUTSTVUYET|OTSUTSTVUYET|OTSUTSTVUET|OTSTUTSTVUYET)\b",
    re.IGNORECASE,
)


def normalize_answer_sentinels(text: str) -> str:
    """Repair a Latin transliteration of the Russian image no-text sentinel.

    The prompt asks for the exact phrase «ТЕКСТ ОТСУТСТВУЕТ», and Qwen4 once
    emitted it as «TEKST OTSTSUTSTVUYET» in a Russian image extraction. Only
    this fixed marker is rewritten; ordinary transliterated prose is untouched.
    """
    if not text or "tekst" not in text.lower():
        return text
    return _RU_NO_TEXT_RE.sub("ТЕКСТ ОТСУТСТВУЕТ", text)


def sanitize_foreign_script_insertions(text: str) -> str:
    """Remove CJK/Kana/Hangul runs glued directly to Cyrillic/Latin letters.

    Fenced code blocks and inline code are left untouched. Separate, quoted or
    all-CJK text is left untouched so meaningful foreign-language content and
    translations survive.
    """
    if not text or not _CJK_RE.search(text):
        return text
    pieces: list[str] = []
    last = 0
    for match in _PROTECTED_RE.finditer(text):
        pieces.append(_clean_segment(text[last:match.start()]))
        pieces.append(match.group(0))
        last = match.end()
    pieces.append(_clean_segment(text[last:]))
    return "".join(pieces)
