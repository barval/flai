"""Links in model answers must open in a separate tab."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UTILS_JS = (ROOT / "app" / "static" / "js" / "chat-utils.js").read_text(encoding="utf-8")
MESSAGES_JS = (ROOT / "app" / "static" / "js" / "chat-messages.js").read_text(encoding="utf-8")
EVENTS_JS = (ROOT / "app" / "static" / "js" / "events.js").read_text(encoding="utf-8")
TASKS_JS = (ROOT / "app" / "static" / "js" / "chat-tasks.js").read_text(encoding="utf-8")


def test_helper_sets_blank_target_and_safe_rel():
    assert "function makeLinksOpenInNewTab(root)" in UTILS_JS
    assert "link.setAttribute('target', '_blank');" in UTILS_JS
    assert "rel.includes('noopener')" in UTILS_JS
    assert "rel.includes('noreferrer')" in UTILS_JS
    assert "href.startsWith('#')" in UTILS_JS


def test_all_markdown_render_paths_apply_the_helper():
    assert "makeLinksOpenInNewTab(contentDiv)" in MESSAGES_JS
    assert "makeLinksOpenInNewTab(contentDiv)" in EVENTS_JS
    assert "makeLinksOpenInNewTab(content)" in TASKS_JS


def test_prompts_do_not_copy_raw_technical_errors():
    ru_reasoning = (ROOT / "prompts" / "ru" / "reasoning.template").read_text(encoding="utf-8")
    en_reasoning = (ROOT / "prompts" / "en" / "reasoning.template").read_text(encoding="utf-8")
    ru_chat = (ROOT / "prompts" / "ru" / "chat.template").read_text(encoding="utf-8")
    en_chat = (ROOT / "prompts" / "en" / "chat.template").read_text(encoding="utf-8")

    assert "сырые технические сообщения об ошибках" in ru_reasoning
    assert "raw technical error messages" in en_reasoning
    assert "сырые технические ошибки" in ru_chat
    assert "raw technical errors" in en_chat


def test_raw_bracket_document_citations_become_labelled_links():
    html = (ROOT / "app" / "templates" / "chat.html").read_text(encoding="utf-8")
    assert "makeCitationLinksClickable(contentDiv)" in MESSAGES_JS
    assert "makeCitationLinksClickable(contentDiv)" in EVENTS_JS
    assert "makeCitationLinksClickable(content)" in TASKS_JS
    assert "function makeCitationLinksClickable(root)" in UTILS_JS
    assert "makeCitationLinksClickable(contentDiv);" in MESSAGES_JS
    assert "('rag_source_link')" in UTILS_JS
    assert "'rag_source_link': {{ _('Source {n}')|tojson }}" in html
    assert "labelTemplate.replace('{n}', String(sourceNumber(match[1])))" in UTILS_JS


def test_citation_prompts_forbid_bare_urls_in_brackets():
    for rel in ("prompts/ru/reasoning.template", "prompts/ru/rag.template"):
        assert "голый адрес в квадратных скобках" in (ROOT / rel).read_text(encoding="utf-8")
    for rel in ("prompts/en/reasoning.template", "prompts/en/rag.template"):
        assert "bare URL in square brackets" in (ROOT / rel).read_text(encoding="utf-8")


def test_saved_chat_export_unwraps_unreachable_internal_links():
    export_js = (ROOT / "app" / "static" / "js" / "chat-export.js").read_text(encoding="utf-8")
    assert "function unwrapUnreachableLinks(container)" in export_js
    assert "anchor.replaceWith(document.createTextNode(anchor.textContent || ''));" in export_js
    assert "const contentClone = contentEl.cloneNode(true);" in export_js
    assert "unwrapUnreachableLinks(contentClone);" in export_js
