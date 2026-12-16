"""Tests for the PostgreSQL-backed long-term memory module."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.unit


class FakeRepository:
    """In-memory stand-in for memory_entries SQL (one row per active fact)."""

    def __init__(self):
        self.rows: list[dict] = []
        self._next = 1
        self.fail = False

    def _check(self):
        if self.fail:
            raise RuntimeError("db down")

    def add_entry(self, profile, text, **kwargs):
        self._check()
        row = {
            "id": f"id-{self._next}",
            "user_id": profile,
            "text": text,
            "kind": kwargs.get("kind", "note"),
            "source": kwargs.get("source", "manual"),
            "confidence": kwargs.get("confidence", 0.7),
            "session_id": kwargs.get("session_id"),
            "metadata": dict(kwargs.get("metadata") or {}),
            "embedding": kwargs.get("embedding"),
            "embedding_model": kwargs.get("embedding_model", ""),
            "created_at": datetime.now(UTC),
            "archived_at": None,
        }
        self._next += 1
        self.rows.append(row)
        return {"id": row["id"], "fact_id": row["id"], "created_at": row["created_at"]}

    def list_entries(self, profile, limit=500):
        from app.memory_store import _row_to_fact

        self._check()
        active = [_row_to_fact(r) for r in self.rows if r["user_id"] == profile and r["archived_at"] is None]
        return active[:limit]

    def archive_entry(self, fact_id, profile, reason, merged_into):
        self._check()
        for row in self.rows:
            if row["id"] == fact_id and row["user_id"] == profile:
                row["archived_at"] = datetime.now(UTC)
                row["archive_reason"] = reason
                row["merged_into"] = merged_into
                return True
        return False

    def delete_profile(self, profile):
        self._check()
        self.rows = [r for r in self.rows if r["user_id"] != profile]
        return True

    def source_ids(self, profile, source):
        self._check()
        return [r["id"] for r in self.rows if r["user_id"] == profile and r["archived_at"] is None and r["source"] == source]


class FakeEmbedder:
    def __init__(self, vectors=None, configured=True):
        self.vectors = vectors or {}
        self.configured = configured
        self.available = configured
        self.calls: list[list[str]] = []

    def embed(self, texts):
        self.calls.append(list(texts))
        return [self.vectors.get(t, [0.0, 0.0]) for t in texts]

    def warmup(self):
        self.calls.append(["warmup"])
        return True


def _app(config=None):
    return SimpleNamespace(
        config={"SLM_RECALL_LIMIT": 7, "MEMORY_EMBED_URL": "", "MEMORY_EMBED_TIMEOUT_S": 10, **(config or {})},
        logger=SimpleNamespace(),
    )


def _module(repo=None, embedder=None):
    from modules.slm import SlmModule

    return SlmModule(
        app=_app(),
        repository=repo or FakeRepository(),
        embedder=embedder if embedder is not None else FakeEmbedder(configured=False),
    )


class TestInit:
    def test_module_is_available_without_any_url(self):
        module = _module()
        assert module.available
        assert module.check_availability() is True

    def test_remember_when_unavailable_is_false(self):
        module = _module()
        module.available = False
        assert module.remember("Я люблю кошек", profile="u") is False
        assert module.recall("кошки", profile="u") == []
        assert module.list_facts(profile="u") == []


class TestRememberListDelete:
    def test_remember_maps_metadata_and_returns_true(self):
        repo = FakeRepository()
        module = _module(repo)
        ok = module.remember(
            "Я живу в Тбилиси",
            metadata={"kind": "profile", "source": "user_request", "confidence": 1.0, "session_id": "s1"},
            profile="alice",
        )
        assert ok is True
        facts = module.list_facts(profile="alice")
        assert len(facts) == 1
        fact = facts[0]
        assert fact["content"] == "Я живу в Тбилиси"
        assert fact["kind"] == "profile"
        assert fact["source"] == "user_request"
        assert fact["confidence"] == 1.0
        assert fact["session_id"] == "s1"
        assert fact["metadata"]["session_id"] == "s1"

    def test_empty_text_is_rejected(self):
        assert _module().remember("   ", profile="alice") is False

    def test_repository_failure_degrades_silently(self):
        repo = FakeRepository()
        repo.fail = True
        module = _module(repo)
        assert module.remember("факт", profile="alice") is False
        assert module.recall("факт", profile="alice") == []
        assert module.list_facts(profile="alice") == []
        assert module.check_similarity("факт", profile="alice") == 0.0

    def test_delete_fact_archives_with_reason(self):
        repo = FakeRepository()
        module = _module(repo)
        module.remember("дубликат", metadata={"source": "llm_extract"}, profile="alice")
        fid = module.list_facts(profile="alice")[0]["fact_id"]
        assert module.delete_fact(fid, profile="alice", reason="duplicate", merged_into="other") is True
        assert module.list_facts(profile="alice") == []
        row = repo.rows[0]
        assert row["archive_reason"] == "duplicate" and row["merged_into"] == "other"
        assert module.delete_fact("missing", profile="alice") is False

    def test_fact_meta_ids_filters_by_source(self):
        repo = FakeRepository()
        module = _module(repo)
        module.remember("a", metadata={"source": "auto_import"}, profile="alice")
        module.remember("b", metadata={"source": "llm_extract"}, profile="alice")
        ids = module.fact_meta_ids("alice", "auto_import")
        assert len(ids) == 1 and ids[0] == "id-1"

    def test_delete_profile_erases_everything_and_is_scoped(self):
        repo = FakeRepository()
        module = _module(repo)
        module.remember("a", profile="alice")
        module.remember("b", profile="bob")
        assert module.delete_profile("alice") is True
        assert module.list_facts(profile="alice") == []
        assert len(module.list_facts(profile="bob")) == 1
        assert module.delete_profile("") is False


class TestRecall:
    def test_lexical_recall_finds_relevant_fact_and_ignores_other_user(self):
        repo = FakeRepository()
        module = _module(repo)
        module.remember("Моя собака Рекс — лабрадор", metadata={"source": "llm_extract"}, profile="alice")
        module.remember("Секретная заметка", metadata={"source": "llm_extract"}, profile="bob")
        results = module.recall("собака Рекс", limit=5, profile="alice")
        assert results
        assert any("Рекс" in f["content"] for f in results)
        assert not any("Секретная" in f["content"] for f in results)
        assert all("embedding" not in f for f in results)

    def test_profile_block_leads_even_when_query_is_unrelated(self):
        repo = FakeRepository()
        module = _module(repo)
        module.remember(
            "Пользователь: инженер, любит Python",
            metadata={"kind": "profile", "source": "profile_consolidation"},
            profile="alice",
        )
        module.remember("Моя собака Рекс", metadata={"source": "llm_extract"}, profile="alice")
        results = module.recall("совсем другой вопрос", limit=5, profile="alice")
        assert results
        assert results[0]["kind"] == "profile"
        assert results[0]["score"] == 1.0

    def test_profile_history_is_not_injected(self):
        repo = FakeRepository()
        module = _module(repo)
        module.remember("Старый город", metadata={"kind": "profile_history", "source": "profile_consolidation"}, profile="alice")
        assert module.recall("город", limit=5, profile="alice") == []

    def test_semantic_recall_uses_cosine_when_tokens_do_not_match(self):
        repo = FakeRepository()
        embedder = FakeEmbedder({"любимый питомец": [1.0, 0.0], "у меня живёт кот": [0.99, 0.1]})
        module = _module(repo, embedder)
        module.remember("у меня живёт кот", metadata={"source": "llm_extract"}, profile="alice")
        results = module.recall("любимый питомец", limit=5, profile="alice")
        assert len(results) == 1
        assert results[0]["content"] == "у меня живёт кот"
        assert results[0]["score"] >= 0.5

    def test_recall_limit_is_respected(self):
        repo = FakeRepository()
        module = _module(repo)
        for i in range(8):
            module.remember(f"факт номер {i} про кошек", metadata={"source": "llm_extract"}, profile="alice")
        assert len(module.recall("кошек", limit=3, profile="alice")) <= 3

    def test_default_profile_when_profile_is_none(self):
        repo = FakeRepository()
        module = _module(repo)
        module.remember("заметка", profile=None)
        assert module.list_facts() and repo.rows[0]["user_id"] == "default"


class TestSimilarityForgetWarmup:
    def test_exact_duplicate_scores_high_and_unrelated_low(self):
        repo = FakeRepository()
        module = _module(repo)
        module.remember("Я люблю программировать на Python", profile="alice")
        assert module.check_similarity("Я люблю программировать на Python", profile="alice") > 0.95
        assert module.check_similarity("Погода сегодня солнечная", profile="alice") < 0.5
        assert module.check_similarity("что угодно", profile="nobody") == 0.0

    def test_semantic_similarity_uses_embeddings(self):
        repo = FakeRepository()
        embedder = FakeEmbedder({"факт": [1.0, 0.0], "запрос": [1.0, 0.0]})
        module = _module(repo, embedder)
        module.remember("факт", profile="alice")
        assert module.check_similarity("запрос", profile="alice") == 1.0

    def test_forget_archives_matches(self):
        repo = FakeRepository()
        module = _module(repo)
        module.remember("Я живу в Москве", metadata={"source": "llm_extract"}, profile="alice")
        assert module.forget("Москве", profile="alice") is True
        assert module.list_facts(profile="alice") == []
        assert repo.rows[0]["archive_reason"] == "forget"

    def test_warmup_returns_true_without_configured_embedder(self):
        module = _module(embedder=FakeEmbedder(configured=False))
        assert module.warmup() is True

    def test_warmup_calls_configured_embedder(self):
        embedder = FakeEmbedder(configured=True)
        module = _module(embedder=embedder)
        assert module.warmup() is True
        assert embedder.calls == [["warmup"]]
