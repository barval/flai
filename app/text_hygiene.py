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
_PROTECTED_RE = re.compile(
    r"```.*?```|~~~.*?~~~|`[^`\n]+`|https?://[^\s)\]>]+|www\.[^\s)\]>]+",
    re.S,
)
# A token right after a backslash is an escape sequence (for example the \n
# inside a JSON string): its Latin letter must not merge with the Cyrillic word
# that follows it, or "\nИ" becomes the invalid escape "\нИ".
_WORD_TOKEN_RE = re.compile(r"(?<!\\)[A-Za-z\u0400-\u04ff\u0500-\u052f]+")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04ff\u0500-\u052f]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_LATIN_TO_CYRILLIC = str.maketrans(
    {
        "a": "а",
        "b": "б",
        "c": "с",
        "d": "д",
        "e": "е",
        "f": "ф",
        "g": "г",
        "h": "х",
        "i": "и",
        "j": "й",
        "k": "к",
        "l": "л",
        "m": "м",
        "n": "н",
        "o": "о",
        "p": "р",
        "q": "к",
        "r": "р",
        "s": "с",
        "t": "т",
        "u": "у",
        "v": "в",
        "w": "в",
        "x": "х",
        "y": "у",
        "z": "з",
    }
)
# A lowercase English stem that the model glued to a Russian inflection
# (measured 2026-12-23: «warmая» in a weather answer).
_FOREIGN_STEMS = {"warm": "тёпл"}


def _repair_mixed_word(match: re.Match[str]) -> str:
    word = match.group(0)
    if not (_CYRILLIC_RE.search(word) and _LATIN_RE.search(word)):
        return word
    latin = "".join(ch for ch in word if ch.isascii() and ch.isalpha())
    # Acronyms and proper names (API, FLAI, GPT) are intentional; keep them.
    if any(ch.isupper() for ch in latin):
        return word
    cyrillic_count = len(_CYRILLIC_RE.findall(word))
    latin_count = len(_LATIN_RE.findall(word))
    if cyrillic_count >= latin_count:
        return word.translate(_LATIN_TO_CYRILLIC)
    for stem, replacement in _FOREIGN_STEMS.items():
        if word.startswith(stem):
            return replacement + word[len(stem) :]
    return word


def _repair_mixed_scripts(segment: str) -> str:
    if not (_CYRILLIC_RE.search(segment) and _LATIN_RE.search(segment)):
        return segment
    return _WORD_TOKEN_RE.sub(_repair_mixed_word, segment)


def _clean_segment(segment: str) -> str:
    if _CJK_RE.search(segment):

        def _replace(match: re.Match[str]) -> str:
            left = segment[match.start() - 1] if match.start() > 0 else ""
            right = segment[match.end()] if match.end() < len(segment) else ""
            left_word = bool(left and _WORD_RE.match(left))
            right_word = bool(right and _WORD_RE.match(right))
            if not (left_word or right_word):
                return match.group(0)
            return " " if left_word and right_word else ""

        segment = _CJK_RE.sub(_replace, segment)
    return _repair_mixed_scripts(segment)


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
    """Clean glued foreign-script fragments and mixed-script Russian words.

    Removes CJK/Kana/Hangul runs glued directly to Cyrillic/Latin letters and
    repairs a Latin run inside a Russian word (for example ``пасmurно`` becomes
    ``пасмурно``). Fenced code blocks, inline code, URLs and ASCII acronyms are
    left untouched, and separate, quoted or all-CJK text survives.
    """
    if not text or not (_CJK_RE.search(text) or (_CYRILLIC_RE.search(text) and _LATIN_RE.search(text))):
        return text
    pieces: list[str] = []
    last = 0
    for match in _PROTECTED_RE.finditer(text):
        pieces.append(_clean_segment(text[last:match.start()]))
        pieces.append(match.group(0))
        last = match.end()
    pieces.append(_clean_segment(text[last:]))
    return "".join(pieces)
