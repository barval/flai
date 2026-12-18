#!/usr/bin/env python3
"""Check that the smart-help topic registry, reference text, skill and docs agree.

The topic registry lives in ``app/help_topics.py``. Every topic must have a
``## <id>`` section in both ``prompts/en/help_topics.md`` and
``prompts/ru/help_topics.md`` with the same ids, count and order, each section
non-empty and within the 1 500-character cap. The bundled ``flai-help`` skill
must exist in both language variants and name the ``flai_check`` tool, and both
READMEs must link their HELP document.

Read-only. Run from the repository root.

Exit codes:
    0  the help surfaces agree
    1  at least one finding
    2  a file this gate needs is missing or unreadable
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

TOPIC_ID = re.compile(r'^\s+id="([A-Za-z0-9_]+)",', re.M)
SECTION_HEADING = re.compile(r"^##\s+([A-Za-z0-9_]+)\s*$")
MAX_SECTION_CHARS = 1500


def _block(text: str, start: str, end: str) -> str:
    begin = text.index(start)
    return text[begin : text.index(end, begin)]


def registry_ids(root: Path) -> list[str] | None:
    path = root / "app" / "help_topics.py"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    try:
        block = _block(text, "HELP_TOPICS", "\n)")
    except ValueError:
        block = text
    ids = TOPIC_ID.findall(block)
    return ids or None


def parse_sections(path: Path) -> list[tuple[str, str]] | None:
    """Return ``[(id, body)]`` in file order, or None when the file is unreadable."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    sections: list[tuple[str, str]] = []
    current: str | None = None
    lines: list[str] = []

    def flush() -> None:
        nonlocal current, lines
        if current is not None:
            sections.append((current, "\n".join(lines).strip()))
        current = None
        lines = []

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            match = SECTION_HEADING.match(stripped)
            flush()
            if match:
                current = match.group(1)
            continue
        if current is not None:
            lines.append(line)
    flush()
    return sections


def check_reference(relative: str, path: Path, expected: list[str]) -> list[str]:
    findings: list[str] = []
    sections = parse_sections(path)
    if sections is None:
        return [f"MISSING FILE   {relative} — the topic reference file is required"]
    ids = [topic_id for topic_id, _ in sections]
    seen: set[str] = set()
    for topic_id in ids:
        if topic_id in seen:
            findings.append(f"DUPLICATE      {relative}: section '## {topic_id}' appears more than once")
        seen.add(topic_id)
    for topic_id in expected:
        if topic_id not in seen:
            findings.append(f"TOPIC MISSING  {relative}: no section '## {topic_id}' for a registry topic")
    for topic_id in ids:
        if topic_id not in expected:
            findings.append(f"TOPIC EXTRA    {relative}: section '## {topic_id}' is not in the registry")
    if len(ids) != len(expected):
        findings.append(f"COUNT          {relative}: {len(ids)} section(s), registry has {len(expected)}")
    if not findings and ids != expected:
        findings.append(f"ORDER          {relative}: section order differs from app/help_topics.py")
    for topic_id, body in sections:
        if not body:
            findings.append(f"EMPTY SECTION  {relative}: '## {topic_id}' has no body")
        elif len(body) > MAX_SECTION_CHARS:
            findings.append(
                f"TOO LONG       {relative}: '## {topic_id}' is {len(body)} chars (cap {MAX_SECTION_CHARS})"
            )
    return findings


def check_skill(root: Path, relative: str) -> list[str]:
    path = root / relative
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return [f"SKILL MISSING  {relative} — the bundled flai-help skill is required"]
    if "flai_check" not in text:
        return [f"SKILL TOOL     {relative} does not name the flai_check tool"]
    return []


def check_readme_link(root: Path, relative: str, target: str) -> list[str]:
    findings: list[str] = []
    if not (root / target).exists():
        findings.append(f"DOC MISSING    {target} — the HELP document is required")
    path = root / relative
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        findings.append(f"README MISSING {relative} — cannot check the link to {target}")
        return findings
    pattern = re.compile(r"\]\(\s*(?:\./)?(?:" + re.escape(target) + r")(?:#[^)\s]*)?\s*\)")
    if not pattern.search(text):
        findings.append(f"README LINK    {relative} does not link {target}")
    return findings


def main() -> int:
    root = Path(__file__).resolve().parents[4]
    expected = registry_ids(root)
    if expected is None:
        print(f"cannot read HELP_TOPICS from {root / 'app' / 'help_topics.py'}", file=sys.stderr)
        return 2

    findings: list[str] = []
    for relative in ("prompts/en/help_topics.md", "prompts/ru/help_topics.md"):
        findings.extend(check_reference(relative, root / relative, expected))
    for relative in ("skills/flai-help/SKILL.md", "skills/flai-help/SKILL.ru.md"):
        findings.extend(check_skill(root, relative))
    findings.extend(check_readme_link(root, "README.md", "docs/HELP.md"))
    findings.extend(check_readme_link(root, "README-ru.md", "docs/HELP-ru.md"))

    if findings:
        for finding in findings:
            print(finding)
        print(f"\n{len(findings)} help coverage finding(s)")
        return 1

    print(f"Help coverage matches: {len(expected)} topics in both languages, skill and README links present.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
