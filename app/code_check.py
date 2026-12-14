"""Deterministic checks for code the model puts in an answer.

A prompt that asks the model to re-read its own code is a request, not a check:
the model cannot run the page, and a case-sensitive import path (measured
2026-12-11: `ORBIT_CONTROLS.JS` instead of `OrbitControls.js`) is not a syntax
error it would notice. These checks are cheap, local and truthful:

* Python blocks are compiled by the interpreter that ships with the image;
* HTML blocks are parsed for unbalanced tags;
* three.js imports are compared with the pinned version and the canonical
  spelling of the addons this project uses.

Only issues that are certainly wrong are reported, so a partial snippet is not
sent back for repair.
"""

from __future__ import annotations

import re
import subprocess
from html.parser import HTMLParser

_THREE_VERSION = "0.164.0"
# Published releases with the module layout the preview expects (`build/three.module.js`
# and `examples/jsm/`). The prompt asks for 0.164.0; the checker accepts any real
# release in this range, so a valid newer page is not sent back for repair. The
# patch component must be 0: three.js publishes rNNN as `0.NNN.0`, and an invented
# patch (`0.163.2`) is a 404.
_THREE_VERSION_MIN = (0, 160, 0)
_THREE_VERSION_MAX = (0, 170, 0)
_FENCE_RE = re.compile(r"```(?P<lang>[a-zA-Z0-9_+-]*)[ \t]*\n(?P<body>.*?)(?:\n)?```", re.DOTALL)
_THREE_ADDON_RE = re.compile(r"three/addons/(?P<path>[A-Za-z0-9_./-]+)")
_EXAMPLES_ADDON_RE = re.compile(r"examples/jsm/(?P<path>[A-Za-z0-9_./-]+)")
_THREE_VERSION_RE = re.compile(r"three@(?P<version>\d+\.\d+\.\d+)")

# The addons the prompt names. The map is canonical spelling by lower-case path;
# an import that differs only by case is a 404 on every case-sensitive CDN.
_ADDONS = {
    "controls/orbitcontrols.js": "controls/OrbitControls.js",
    "controls/flycontrols.js": "controls/FlyControls.js",
    "controls/pointerlockcontrols.js": "controls/PointerLockControls.js",
    "loaders/gltfloader.js": "loaders/GLTFLoader.js",
    "loaders/objloader.js": "loaders/OBJLoader.js",
    "loaders/textureloader.js": "loaders/TextureLoader.js",
    "loaders/rgbeloader.js": "loaders/RGBELoader.js",
    "loaders/fbxloader.js": "loaders/FBXLoader.js",
    "loaders/dracoloader.js": "loaders/DRACOLoader.js",
    "controls/dragcontrols.js": "controls/DragControls.js",
    "geometries/textgeometry.js": "geometries/TextGeometry.js",
    "postprocessing/effectcomposer.js": "postprocessing/EffectComposer.js",
    "postprocessing/renderpass.js": "postprocessing/RenderPass.js",
    "postprocessing/unrealbloompass.js": "postprocessing/UnrealBloomPass.js",
    "helpers/gridhelper.js": "helpers/GridHelper.js",
    "helpers/axeshelper.js": "helpers/AxesHelper.js",
    "environments/roomenvironment.js": "environments/RoomEnvironment.js",
}

# Spelling variants of the same addon: `ORBIT_CONTROLS.JS` differs by case and
# an underscore, and both are a 404 on a case-sensitive CDN.
_ADDONS_NORMALIZED = {re.sub(r"[_-]", "", key): canonical for key, canonical in _ADDONS.items()}

_VOID_TAGS = frozenset(
    ["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"]
)
_OPTIONAL_CLOSE = frozenset(["p", "li", "tr", "td", "th", "option", "thead", "tbody", "tfoot"])


class _TagBalance(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.issues: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in _VOID_TAGS:
            return
        self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        return

    def handle_endtag(self, tag):
        if tag in _VOID_TAGS:
            return
        if tag in self.stack:
            # Tolerate optional end tags: close everything above the match.
            while self.stack and self.stack[-1] != tag:
                if self.stack[-1] not in _OPTIONAL_CLOSE:
                    self.issues.append(f"<{self.stack[-1]}> is not closed before </{tag}>")
                self.stack.pop()
            if self.stack:
                self.stack.pop()
        elif tag not in _OPTIONAL_CLOSE:
            self.issues.append(f"</{tag}> has no opening tag")

    def finish(self) -> list[str]:
        for tag in self.stack:
            if tag not in _OPTIONAL_CLOSE:
                self.issues.append(f"<{tag}> is never closed")
        return self.issues


def _check_python(body: str) -> list[str]:
    if not body.strip() or body[:1].isspace():
        # A fragment that starts indented is a snippet, not a module.
        return []
    try:
        compile(body, "<answer>", "exec")
    except SyntaxError as exc:
        where = f" (line {exc.lineno})" if exc.lineno else ""
        return [f"Python syntax error{where}: {exc.msg}"]
    return []


def _check_html(body: str) -> list[str]:
    lowered = body.lower()
    if "<html" not in lowered and "<!doctype" not in lowered:
        # A fragment is not a document: its tags may be balanced by the page it
        # is pasted into. Only a full page gets the balance check.
        return []
    parser = _TagBalance()
    try:
        parser.feed(body)
        parser.close()
    except Exception:  # noqa: BLE001 — a broken page is a finding, not a crash
        return ["HTML could not be parsed"]
    return parser.finish()


def _check_bash(body: str) -> list[str]:
    """`bash -n` parses without running anything: the exact check, no dependency."""
    if not body.strip():
        return []
    try:
        proc = subprocess.run(
            ["bash", "-n"], input=body, text=True, capture_output=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode == 0:
        return []
    detail = " ".join((proc.stderr or "").split())[:240] or "syntax error"
    return [f"Bash syntax error: {detail}"]


def _check_js(body: str) -> list[str]:
    """Parse the block with tree-sitter; report the first error or missing node.

    The grammar is MIT and ships prebuilt wheels, so the check is offline. A block
    that starts indented is a snippet copied out of a function, not a module.
    """
    if not body.strip() or body[:1].isspace():
        return []
    try:
        import tree_sitter_javascript
        from tree_sitter import Language, Parser
    except Exception:  # noqa: BLE001 — a missing wheel must not fail the answer
        return []
    try:
        tree = Parser(Language(tree_sitter_javascript.language())).parse(body.encode("utf-8"))
    except Exception:  # noqa: BLE001
        return []
    if not tree.root_node.has_error:
        return []
    node = _first_error(tree.root_node)
    if node is None:
        return ["JavaScript syntax error"]
    line = node.start_point[0] + 1
    what = f"missing {node.type}" if node.is_missing else f"unexpected {node.type}"
    return [f"JavaScript syntax error (line {line}): {what}"]


def _first_error(node):
    if node.is_error or node.is_missing:
        return node
    for child in node.children:
        found = _first_error(child)
        if found is not None:
            return found
    return None


def _check_three_imports(body: str) -> list[str]:
    issues: list[str] = []
    for match in _THREE_VERSION_RE.finditer(body):
        version = match.group("version")
        try:
            parts = tuple(int(part) for part in version.split("."))
        except ValueError:
            parts = ()
        if not (_THREE_VERSION_MIN <= parts <= _THREE_VERSION_MAX and len(parts) == 3 and parts[2] == 0):
            issues.append(
                f"three.js {version} is not a published release in "
                f"{'.'.join(map(str, _THREE_VERSION_MIN))}-{'.'.join(map(str, _THREE_VERSION_MAX))}; "
                f"the prompt pins {_THREE_VERSION}"
            )
    seen: set[str] = set()
    for pattern in (_THREE_ADDON_RE, _EXAMPLES_ADDON_RE):
        for match in pattern.finditer(body):
            path = re.sub(r"[_-]", "", match.group("path").lower())
            canonical = _ADDONS_NORMALIZED.get(path)
            if canonical and canonical.lower() not in seen and match.group("path") != canonical:
                seen.add(canonical.lower())
                issues.append(f"three.js addon path is case-sensitive: use {canonical}")
    return issues


def check_answer(text: str) -> list[str]:
    """Deterministic defects in the code blocks of ``text`` (empty list = clean).

    Only fenced blocks are checked; prose that mentions a file name is not code.
    The strings are English because they go back to the model as a repair
    instruction, not to the person.
    """
    if not text or "```" not in text:
        return []
    issues: list[str] = []
    for match in _FENCE_RE.finditer(text):
        lang = (match.group("lang") or "").lower()
        body = match.group("body")
        if lang in ("python", "py"):
            issues.extend(_check_python(body))
        elif lang in ("html", "htm"):
            issues.extend(_check_html(body))
            issues.extend(_check_three_imports(body))
        elif lang in ("js", "javascript", "mjs"):
            issues.extend(_check_three_imports(body))
            issues.extend(_check_js(body))
        elif lang in ("bash", "sh", "shell"):
            issues.extend(_check_bash(body))
    return issues[:10]
