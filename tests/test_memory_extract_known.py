"""Typed fact extraction dedupes against memory_facts, not remembered entries."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.queue import RedisRequestQueue

pytestmark = pytest.mark.unit


def test_extract_known_facts_use_typed_facts_only(monkeypatch):
    queue = RedisRequestQueue.__new__(RedisRequestQueue)
    queue.app = MagicMock()
    queue.logger = MagicMock()
    queue.redis = MagicMock()
    queue.redis.exists.return_value = 0
    queue.background_queue_key = "background_queue"

    slm = MagicMock()
    slm.available = True
    slm.list_facts.return_value = [{"text": "Пользователь живёт в Казани"}]
    base = MagicMock()
    base.llamacpp.chat_stream.return_value = iter(['{"facts": [], "notes": []}'])
    queue.app.modules = {"slm": slm, "base": base}

    captured = {}

    def fake_format(template, params, lang=None):
        captured["template"] = template
        captured.update(params)
        return "PROMPT"

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params=None):
            self.query = query

        def fetchall(self):
            return [
                {
                    "predicate": "lives_in",
                    "value": "Казань",
                    "sentence": "Живёт в Казани",
                    "confidence": 0.9,
                    "valid_from": None,
                }
            ]

    class FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def cursor(self):
            return FakeCursor()

    monkeypatch.setattr("app.queue.format_prompt", fake_format)
    monkeypatch.setattr("app.database.get_db", lambda: FakeConn())

    task = {
        "user_id": "u1",
        "session_id": "s1",
        "lang": "ru",
        "data": {
            "query": "Я живу в Казани, у меня есть кот Барсик.",
            "response": "Запомнил.",
        },
    }
    result = queue._process_memory_extract(task)

    assert result["status"] == "ok"
    assert captured["template"] == "memory_triples.template"
    assert "Живёт в Казани" in captured["known_facts"]
    assert "Пользователь живёт в Казани" not in captured["known_facts"]
    slm.list_facts.assert_not_called()
