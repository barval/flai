"""Which progress stage a tool announces, and that the UI can render it.

A document request spends its time in the model composing the tool call: the SVG
schema took 25 s of argument generation before the tool itself ran for 0.6 s.
The name arrives in the first stream delta, so the stage is announced there.
"""

import json
import re
from pathlib import Path

import pytest

from app.queue import TOOL_STAGES, tool_stage

pytestmark = pytest.mark.unit


def test_a_document_is_announced_as_a_document():
    assert tool_stage("write_document", {"format": "md"}) == "writing_document"


def test_a_drawing_is_announced_as_a_drawing():
    assert tool_stage("write_document", {"format": "svg"}) == "creating_svg"


def test_the_call_is_announced_before_its_arguments_are_known():
    # The stream carries the name first; the arguments arrive many seconds later.
    assert tool_stage("write_document") == "writing_document"


def test_editing_and_restoring_have_their_own_stages():
    assert tool_stage("edit_document") == "editing_document"
    assert tool_stage("restore_document_version") == "restoring_document"


def test_view_image_has_its_own_stage():
    from app.queue import tool_stage_from_prefix

    assert tool_stage("view_image", {}) == "viewing_image"
    assert tool_stage_from_prefix("view_image", "") == "viewing_image"


def _po_messages(path: Path) -> dict[str, str]:
    messages: dict[str, str] = {}
    current: str | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("msgid "):
            current = line[len('msgid "') : -1]
        elif line.startswith("msgstr ") and current is not None:
            messages[current] = line[len('msgstr "') : -1]
            current = None
    return messages


def test_every_stage_and_tool_label_is_translated_in_both_catalogs():
    js = Path("app/static/js/events.js").read_text(encoding="utf-8")
    html = Path("app/templates/chat.html").read_text(encoding="utf-8")
    en = _po_messages(Path("translations/en/LC_MESSAGES/messages.po"))
    ru = _po_messages(Path("translations/ru/LC_MESSAGES/messages.po"))

    # Progress stages: the key in chat.html and a non-empty Russian translation.
    for key in set(re.findall(r"'stage_[a-z_]+'", html)):
        name = key.strip("'")
        match = re.search(rf"'{name}': \{{\{{ _\('([^']+)'\)\|tojson \}}\}}", html)
        assert match, f"{name} has no gettext msgid in chat.html"
        msgid = match.group(1)
        assert msgid in en, f"{msgid!r} is missing from the English catalog"
        assert msgid in ru, f"{msgid!r} is missing from the Russian catalog"
        assert ru[msgid], f"{msgid!r} has an empty Russian translation"
        if msgid.isascii() and not msgid.startswith("tool_"):
            assert ru[msgid] != msgid, f"{msgid!r} was not translated in Russian"

    # Tool labels: every TOOL_META label resolves to a key present in the UI and catalogs.
    for name, key in re.findall(r"^\s+([a-z_]+): \['[^']+', '([a-z_]+)'\],", js, re.M):
        if not key.startswith("tool_"):
            continue
        match = re.search(rf"'{key}': \{{\{{ _\('([^']+)'\)\|tojson \}}\}}", html)
        assert match, f"{name}: {key} is missing from chat.html"
        msgid = match.group(1)
        assert msgid in en and msgid in ru, f"{name}: {msgid!r} is missing from a .po catalog"
        assert en[msgid] and ru[msgid], f"{name}: {msgid!r} has an empty translation"
        assert ru[msgid] != en[msgid], f"{name}: {msgid!r} is not translated in Russian"

    # The newly added tool must show a Russian label, not the raw tool name.
    assert "view_image: ['👁️', 'tool_view_image']" in js
    assert "viewing_image: 'stage_viewing_image'" in js
    assert "'tool_view_image': {{ _('tool_view_image')|tojson }}" in html
    assert ru["tool_view_image"] == "Смотрю изображение..."
    assert ru["👁️ Looking at the image..."] == "👁️ Смотрю изображение..."


def test_a_tool_without_a_stage_announces_nothing():
    assert tool_stage("activate_skill") is None


def test_every_stage_has_a_label_and_a_translation():
    js = Path("app/static/js/events.js").read_text(encoding="utf-8")
    html = Path("app/templates/chat.html").read_text(encoding="utf-8")
    mapped = set(re.findall(r"^\s+[a-z_]+: '(stage_[a-z_]+)',", js, re.M))
    for stage in sorted(set(TOOL_STAGES.values()) | {"creating_svg"}):
        key = f"stage_{stage}"
        assert key in mapped, f"{stage} has no STAGE_LABEL_KEYS entry"
        assert f"'{key}'" in html, f"{stage} has no translation in chat.html"


def test_the_queue_and_music_stages_render():
    """The GPU wait and the music render are long silent stretches otherwise."""
    js = Path("app/static/js/events.js").read_text(encoding="utf-8")
    html = Path("app/templates/chat.html").read_text(encoding="utf-8")
    for stage in ("waiting_for_gpu", "generating_music"):
        assert f"{stage}: 'stage_{stage}'" in js, f"{stage} is not mapped in events.js"
        assert f"'stage_{stage}'" in html, f"{stage} has no translation in chat.html"


class _FakeStream:
    """Just enough of a requests response to drive the SSE parser."""

    status_code = 200
    text = ""

    def __init__(self, lines):
        self._lines = lines

    def iter_lines(self):
        return iter(self._lines)

    def close(self):
        return None


def _sse(delta: dict) -> bytes:
    return ("data: " + json.dumps({"choices": [{"delta": delta}]})).encode()


@pytest.mark.unit
def test_the_stream_announces_the_call_before_any_argument(monkeypatch):
    """The name arrives first; the SVG arguments took 25 s more."""
    import app.llamacpp_client as client

    lines = [
        _sse({"tool_calls": [{"index": 0, "id": "call_1", "function": {"name": "write_document", "arguments": ""}}]}),
        _sse({"tool_calls": [{"index": 0, "function": {"arguments": '{"format": "svg"}'}}]}),
        b"data: [DONE]",
    ]
    monkeypatch.setattr(client.requests, "post", lambda *a, **kw: _FakeStream(lines))

    seen: list[tuple[str, str]] = []

    def on_call(name: str, arguments: str) -> bool:
        seen.append((name, arguments))
        return True

    backend = client.DirectLlamaBackend()
    chunks = list(
        backend.chat_stream(
            [{"role": "user", "content": "draw it"}],
            "test-model",
            {"context_length": 4096, "temperature": 0.7, "top_p": 0.9, "repeat_penalty": 1.1},
            10,
            "ru",
            tools=[{"type": "function", "function": {"name": "write_document", "parameters": {}}}],
            tool_call_started=on_call,
        )
    )

    assert seen[0][0] == "write_document"
    assert seen[0][1] == ""
    assert any(isinstance(chunk, dict) and chunk.get("type") == "tool_calls" for chunk in chunks)


@pytest.mark.unit
def test_the_stream_is_asked_again_until_the_label_is_final(monkeypatch):
    """The name comes first, the format a moment later: the label must follow it."""
    import app.llamacpp_client as client

    lines = [
        _sse({"tool_calls": [{"index": 0, "id": "call_1", "function": {"name": "write_document", "arguments": ""}}]}),
        _sse({"tool_calls": [{"index": 0, "function": {"arguments": '{"name": "scene", '}}]}),
        _sse({"tool_calls": [{"index": 0, "function": {"arguments": '"format": "svg"}'}}]}),
        b"data: [DONE]",
    ]
    monkeypatch.setattr(client.requests, "post", lambda *a, **kw: _FakeStream(lines))

    seen: list[tuple[str, str]] = []

    def on_call(name: str, arguments: str) -> bool:
        seen.append((name, arguments))
        return "svg" in arguments  # the label is final only once the format is readable

    list(
        client.DirectLlamaBackend().chat_stream(
            [{"role": "user", "content": "draw it"}],
            "test-model",
            {"context_length": 4096, "temperature": 0.7, "top_p": 0.9, "repeat_penalty": 1.1},
            10,
            "ru",
            tools=[{"type": "function", "function": {"name": "write_document", "parameters": {}}}],
            tool_call_started=on_call,
        )
    )

    assert len(seen) >= 2
    assert {name for name, _ in seen} == {"write_document"}
    assert seen[0][1] == ""
    assert "svg" in seen[-1][1]


@pytest.mark.unit
def test_a_document_is_announced_before_its_format_is_known():
    """Measured: a call without a format key showed no status at all."""
    from app.queue import tool_stage_from_prefix

    assert tool_stage_from_prefix("write_document", "") == "writing_document"
    assert tool_stage_from_prefix("write_document", '{"name": "x", "format": "sv') == "writing_document"
    assert tool_stage_from_prefix("write_document", '{"name": "x", "format": "svg"') == "creating_svg"
    assert tool_stage_from_prefix("write_document", '{"format": "md"') == "writing_document"
    assert tool_stage_from_prefix("web_search", "") == "searching_web"


@pytest.mark.unit
def test_an_unknown_stage_leaves_the_label_on_screen():
    """A tab opened before an upgrade lacks the new stage id.

    Measured: renaming a stage turned a label the user was already reading into the
    generic "Working...", because every unknown id fell back to it.
    """
    js = Path("app/static/js/events.js").read_text(encoding="utf-8")

    assert "hasOwnProperty.call(STAGE_LABEL_KEYS, data.stage)" in js
    assert "_updateProgressElement(data.task_id, data.session_id, label);" in js
    assert "if (text === undefined)" in js
