# tests/test_text_hygiene.py
"""Assistant text cleanup: glued foreign-script fragments only."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.text_hygiene import (
    normalize_answer_sentinels,
)
from app.text_hygiene import (
    sanitize_foreign_script_insertions as clean,
)


@pytest.mark.unit
def test_glued_cjk_fragments_are_removed_from_assistant_prose():
    assert clean("считаю, работаю с датами и提醒你 о времени;") == "считаю, работаю с датами и о времени;"
    assert clean("круглый小人 с огромными глазами") == "круглый с огромными глазами"
    assert clean("работы停止 прекращать нельзя будет") == "работы прекращать нельзя будет"


@pytest.mark.unit
def test_meaningful_or_separated_cjk_is_kept():
    for text in (
        "Перевод: 你好 — привет",
        "Он сказал «提醒你» и улыбнулся",
        "你好，世界",
        "Слово 停止 означает «стоп».",
    ):
        assert clean(text) == text


@pytest.mark.unit
def test_cjk_inside_code_is_never_touched():
    text = "Пример:\n```python\n# 提醒你\nprint('ok')\n```\nи `提醒你` в коде."
    assert clean(text) == text


@pytest.mark.unit
def test_plain_text_without_cjk_is_unchanged():
    text = "Полностью Локальный ИИ (ПЛИИ) — твой персональный ассистент."
    assert clean(text) == text


@pytest.mark.unit
def test_mixed_latin_cyrillic_words_are_repaired():
    assert clean("| 18:00 | −3° | −6° | пасmurно |") == "| 18:00 | −3° | −6° | пасмурно |"
    assert clean("warmая одежда нужна именно из-за ветра") == "тёплая одежда нужна именно из-за ветра"


@pytest.mark.unit
def test_mixed_script_repair_keeps_urls_code_and_acronyms():
    text = (
        "FLAI и API-ключи работают; пример `пасmurно` и "
        "https://example.com/пасmutно?q=warmая не трогаем."
    )
    assert clean(text) == text
    assert clean("```text\nпасmurно warmая\n```") == "```text\nпасmurно warmая\n```"


@pytest.mark.unit
def test_json_escapes_survive_mixed_script_repair():
    """A JSON newline escape \\n before Cyrillic is not a mixed-script word.

    Measured 2026-12-24: the music answer envelope stored ``"\\nИ"`` as
    ``"\\нИ"`` (Cyrillic н), so JSON.parse failed and the chat rendered the raw
    JSON instead of the song card.
    """
    import json

    payload = '{"prefix": "🎵 Музыка создана: ", "lyrics": "Куплет,\\nИ в каждом окне."}'
    assert clean(payload) == payload
    assert json.loads(clean(payload))["lyrics"] == "Куплет,\nИ в каждом окне."


@pytest.mark.unit
def test_json_hygiene_repairs_words_without_corrupting_escapes():
    import json

    raw = '{"prefix": "пасmurно", "text": "Строка\\nИ ещё"}'
    cleaned = clean(raw)
    assert "\\н" not in cleaned
    parsed = json.loads(cleaned)
    assert parsed["prefix"] == "пасмурно"
    assert parsed["text"] == "Строка\nИ ещё"


@pytest.mark.unit
def test_prompts_forbid_mixed_script_and_foreign_words():
    for path in (
        "prompts/en/chat.template",
        "prompts/en/chat_simple.template",
        "prompts/en/reasoning.template",
    ):
        content = Path(path).read_text(encoding="utf-8")
        assert "Do not mix Latin and Cyrillic letters inside a word" in content
        assert "feels like" in content and "deutlich" in content
    for path in (
        "prompts/ru/chat.template",
        "prompts/ru/chat_simple.template",
        "prompts/ru/reasoning.template",
    ):
        content = Path(path).read_text(encoding="utf-8")
        assert "Не смешивай латиницу и кириллицу внутри слова" in content
        assert "feels like" in content and "deutlich" in content


@pytest.mark.unit
def test_answer_saving_applies_the_sanitizer():
    source = Path("app/queue.py").read_text(encoding="utf-8")
    assert "normalize_answer_sentinels(sanitize_foreign_script_insertions(text))" in source
    assert "sanitize_foreign_script_insertions(self._sanitize_tool_service_text(full_response))" in source


@pytest.mark.unit
def test_transliterated_russian_image_sentinel_is_repaired():
    text = "=== ТЕКСТ НА ИЗОБРАЖЕНИИ ===\nTEKST OTSTSUTSTVUYET"
    assert normalize_answer_sentinels(text) == "=== ТЕКСТ НА ИЗОБРАЖЕНИИ ===\nТЕКСТ ОТСУТСТВУЕТ"
    assert normalize_answer_sentinels("Обычный текст без маркера.") == "Обычный текст без маркера."
    prompts = Path("prompts/ru")
    for name in ("image.template", "rlm_image.template"):
        assert "только кириллицей" in (prompts / name).read_text(encoding="utf-8")
