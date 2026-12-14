"""Choosing between two takes of the same song.

One render is a lottery: measured 2026-12-04, two runs of the same configuration
scored 0.04 and 0.50 lyric recall on the long fixture, so half the requests that
produce a song produce one the model did not really sing. Rendering twice and
keeping the better take needs a signal, and the only one available offline is
Whisper: transcribe both songs and ask how much of the requested lyric came back.

The measure is deliberately crude — the share of distinct lyric words that appear
in the transcript — because a transcription of singing is bad in absolute terms
(0.04 is a real number, not a bug) and only the comparison matters. Punctuation,
case and word order are ignored; a word shorter than three characters is skipped,
since the Russian and English words for "and" say nothing about whether the
line was sung.

No lyrics means no signal: an instrumental cannot be scored this way, so the
second take is not rendered and the caller keeps one song.
"""

from __future__ import annotations

import re

_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


def lyric_words(lyrics: str) -> list[str]:
    """Distinct singable words of the lyric, normalised for comparison."""
    seen: dict[str, None] = {}
    for line in (lyrics or "").splitlines():
        stripped = line.strip()
        if not stripped or (stripped.startswith("[") and stripped.endswith("]")):
            continue
        for word in _WORD.findall(stripped.lower()):
            if len(word) >= 3:
                seen.setdefault(word, None)
    return list(seen)


def lyric_recall(lyrics: str, transcript: str) -> float:
    """Share of the requested words that the transcript contains, 0.0-1.0."""
    words = lyric_words(lyrics)
    if not words:
        return 0.0
    heard = set(_WORD.findall((transcript or "").lower()))
    if not heard:
        return 0.0
    return round(sum(1 for word in words if word in heard) / len(words), 4)


MUSIC_RECALL_WARN = 0.6


def lyric_sections(lyrics: str) -> list[tuple[str, list[str]]]:
    """One ``(label, words)`` pair per verse block.

    A block is separated by a blank line or opened by a ``[Verse]``-style tag; the
    label is its first three words, which is what a person scanning the warning
    can recognise. Blank input yields no blocks.
    """
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in (lyrics or "").splitlines():
        stripped = line.strip()
        if not stripped or (stripped.startswith("[") and stripped.endswith("]")):
            if current:
                blocks.append(current)
                current = []
            if stripped.startswith("[") and stripped.endswith("]"):
                continue
            continue
        current.append(stripped)
    if current:
        blocks.append(current)
    sections: list[tuple[str, list[str]]] = []
    for block in blocks:
        words: dict[str, None] = {}
        for line in block:
            for word in _WORD.findall(line.lower()):
                if len(word) >= 3:
                    words.setdefault(word, None)
        if words:
            sections.append((" ".join(block[0].split()[:3]), list(words)))
    return sections


def section_recall(lyrics: str, transcript: str) -> list[tuple[str, float]]:
    """Share of each verse block's words that the transcript contains."""
    heard = set(_WORD.findall((transcript or "").lower()))
    result: list[tuple[str, float]] = []
    for label, words in lyric_sections(lyrics):
        share = sum(1 for word in words if word in heard) / len(words)
        result.append((label, round(share, 4)))
    return result


def lrc_timestamp(seconds: float) -> str:
    """``[mm:ss.xx]`` — the LRC form of one moment."""
    total = max(0.0, float(seconds))
    minutes = int(total // 60)
    rest = total - minutes * 60
    return f"[{minutes:02d}:{rest:05.2f}]"


def build_lrc(lyrics: str, duration_s: float) -> str:
    """Timed lyric lines for a karaoke player.

    The timing is **proportional**: the lyric lines are spread evenly across the
    rendered duration. It is not a forced alignment — Whisper's transcript of
    singing is too weak to time a verse reliably — so the file is honest about
    being approximate rather than confidently wrong. Section tags are skipped.
    """
    lines = [
        line.strip()
        for line in (lyrics or "").splitlines()
        if line.strip() and not (line.strip().startswith("[") and line.strip().endswith("]"))
    ]
    if not lines or float(duration_s) <= 0:
        return ""
    step = float(duration_s) / len(lines)
    timed = [f"{lrc_timestamp(index * step)}{line}" for index, line in enumerate(lines)]
    return "\n".join(timed) + "\n"


def pick_better(first: float, second: float) -> int:
    """Index of the take to keep: 0 for the first, 1 for the second.

    A tie keeps the first, so an identical pair does not depend on the order the
    transcriptions finished in.
    """
    return 1 if second > first else 0
