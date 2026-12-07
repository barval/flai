"""Comparisons between stored document versions.

The library keeps the last ten states of a generated document (``document_versions``)
and, until v13.8, there was no way to see what changed between two of them. The
diff is computed on the stored text, not on the rendered container: a Word or PDF
version is re-rendered from its body, so the body is what a person is comparing.
"""

from __future__ import annotations

import difflib

# Formats whose stored body is text a person can diff line by line. A container
# format keeps text too (it is re-rendered from it), but the *rendered* bytes are
# what the person downloads, so a text diff of the body is offered only when the
# row itself is one of these.
TEXT_FORMATS = frozenset({"md", "txt", "csv", "json", "svg"})

MAX_DIFF_LINES = 400


def text_diff(old: str, new: str, *, fmt: str = "md", max_lines: int = MAX_DIFF_LINES) -> str:
    """A unified diff of two bodies, or an empty string when it is not text.

    Bounded on purpose: a 2 MB body would otherwise produce a diff nobody can
    read, and the browser would hold all of it.
    """
    if fmt not in TEXT_FORMATS:
        return ""
    lines = list(
        difflib.unified_diff(
            (old or "").splitlines(),
            (new or "").splitlines(),
            fromfile="previous",
            tofile="current",
            lineterm="",
        )
    )
    if len(lines) > max_lines:
        lines = lines[:max_lines] + ["…"]
    return "\n".join(lines)
