# check_api_parity.py
"""Every shipped capability is reachable through the public API, or declared web-only.

The release gate used to stop at the menus of ``/v1``: the voice action shipped as
a chat tool, the web UI could call it, and the API had no way to send an audio
attachment at all. Nothing compared "the product can do it" with "the API can ask
for it".

The registry below is the comparison. A capability either names the ``/v1`` route
that serves it, or records why it is web-only — and a web-only capability must be
listed under "Not available through the API" in both API documents, so the gap is
stated rather than discovered by a user.

Exit codes: 0 clean, 1 findings, 2 the repository could not be read.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]

# capability -> route, or None with a reason in WEB_ONLY
CAPABILITIES: dict[str, str] = {
    "chat": "/v1/chat/completions",
    "chat-async": "/v1/flai/chat/async",
    "embeddings": "/v1/embeddings",
    "speech-synthesis": "/v1/audio/speech",
    "transcription": "/v1/audio/transcriptions",
    "voice-isolation": "/v1/audio/isolations",
    "image-generation": "/v1/images/generations",
    "image-editing": "/v1/images/edits",
    "video-generation": "/v1/videos",
    "files-and-documents": "/v1/files",
    "deep-analysis": "/v1/flai/rlm",
    "sessions": "/v1/flai/sessions",
    "task-control": "/v1/flai/tasks",
    "image-to-svg": "/v1/chat/completions",
}

# capability -> the phrase that must appear in each language's API document
WEB_ONLY: dict[str, dict[str, str]] = {
    "admin-panel": {"en": "admin panel", "ru": "админ-панель"},
    "document-folders-and-sharing": {"en": "folders", "ru": "папки"},
    "music-generation": {"en": "music generation", "ru": "генерация музыки"},
    "background-tasks": {"en": "tasks tab", "ru": "вкладка «задачи»"},
}

DOCS = {
    "en": ROOT / "docs" / "API.md",
    "ru": ROOT / "docs" / "API-ru.md",
}


def api_routes() -> set[str]:
    text = (ROOT / "app" / "routes" / "api_v1.py").read_text(encoding="utf-8")
    return set(re.findall(r'@bp\.route\(\s*"([^"]+)"', text))


def main() -> int:
    if not (ROOT / "app" / "routes" / "api_v1.py").exists():
        print(f"not a repository root: {ROOT}", file=sys.stderr)
        return 2

    routes = api_routes()
    findings: list[str] = []

    for name, route in CAPABILITIES.items():
        # The blueprint carries ``url_prefix="/v1"``; the decorators do not.
        if route.removeprefix("/v1") not in routes:
            findings.append(f"MISSING ROUTE  {name}: {route} is not registered")

    for lang, path in DOCS.items():
        if not path.exists():
            findings.append(f"MISSING DOC    {lang}: {path.name} does not exist")
            continue
        text = path.read_text(encoding="utf-8")
        section = re.search(r"^#+ .*?(?:not available|недоступн).*$", text, re.IGNORECASE | re.MULTILINE)
        body = text[section.start():] if section else ""
        if not section:
            findings.append(f"NO WEB-ONLY SECTION  {lang}: {path.name} has no 'not available' section")
            continue
        for name, phrases in WEB_ONLY.items():
            if phrases[lang] not in body.lower():
                findings.append(f"UNDECLARED    {lang}: {name} is web-only and is not named in {path.name}")

    for finding in findings:
        print(finding)
    print(f"\n{len(findings)} finding(s); {len(CAPABILITIES)} API capability(ies), {len(WEB_ONLY)} web-only")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
