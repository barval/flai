"""Pure helpers and HTTP client of the PostgreSQL memory store."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

pytestmark = pytest.mark.unit


class TestTokenizeAndScore:
    def test_ru_basic_and_stopwords(self):
        from app.memory_store import _tokenize

        tokens = _tokenize("Я работаю программистом в Google")
        assert "программистом" in tokens and "google" in tokens
        assert "я" not in tokens and "в" not in tokens

    def test_en_and_short_tokens(self):
        from app.memory_store import _tokenize

        tokens = _tokenize("I love my cat Whiskers и O X")
        assert "love" in tokens and "cat" in tokens and "whiskers" in tokens
        assert "i" not in tokens and "my" not in tokens

    def test_keyword_score(self):
        from app.memory_store import _keyword_score

        assert _keyword_score(["собака", "рекс"], "Моя собака Рекс — лабрадор") == 1.0
        assert abs(_keyword_score(["собака", "рекс", "гулять"], "Моя собака Рекс") - 2 / 3) < 0.01
        assert _keyword_score(["привет"], "Моя собака Рекс") == 0.0
        assert _keyword_score([], "любой текст") == 0.0


class TestRecencyAndWindow:
    def test_recency_accepts_datetime_iso_and_epoch(self):
        from app.memory_store import _recency_boost

        now = datetime.now(UTC)
        assert _recency_boost(now - timedelta(hours=1)) > 1.2
        assert _recency_boost((now - timedelta(days=365)).timestamp()) < 1.1
        assert _recency_boost(now.isoformat()) > 1.2
        assert _recency_boost(0) == 1.0
        assert _recency_boost(None) == 1.0
        assert _recency_boost("not-a-date") == 1.0

    def test_temporal_windows(self):
        from app.memory_store import _time_window_from_query

        window = _time_window_from_query("что я делал вчера")
        assert window is not None and window[1] - window[0] == 86400
        assert _time_window_from_query("сегодня") is not None
        assert _time_window_from_query("recently I went hiking") is not None
        assert _time_window_from_query("как зовут мою собаку") is None

    def test_cosine(self):
        from app.memory_store import _cosine

        assert _cosine([1.0, 0.0], [1.0, 0.0]) == 1.0
        assert _cosine([1.0, 0.0], [0.0, 1.0]) == 0.0
        assert _cosine([1.0], [1.0, 2.0]) == 0.0
        assert _cosine([], [1.0]) == 0.0


class TestHybridRank:
    def _entry(self, fid, text, **extra):
        row = {
            "fact_id": fid,
            "text": text,
            "kind": "note",
            "source": "llm_extract",
            "confidence": 0.7,
            "metadata": {},
            "created_at": datetime.now(UTC).isoformat(),
        }
        row.update(extra)
        return row

    def test_keyword_match_is_ranked_and_misses_are_dropped(self):
        from app.memory_store import hybrid_rank

        entries = [
            self._entry("a", "Моя собака Рекс — лабрадор"),
            self._entry("b", "Я работаю программистом в Google"),
        ]
        ranked = hybrid_rank("собака Рекс", entries, limit=5)
        assert ranked and ranked[0]["fact_id"] == "a"
        assert all(item["fact_id"] != "b" for item in ranked)

    def test_profile_leads_and_profile_history_is_excluded(self):
        from app.memory_store import hybrid_rank

        entries = [
            self._entry("profile", "Профиль: инженер", kind="profile"),
            self._entry("history", "Старый профиль", kind="profile_history"),
            self._entry("note", "Моя собака Рекс"),
        ]
        ranked = hybrid_rank("собака", entries, limit=5)
        assert ranked[0]["fact_id"] == "profile"
        assert [item["fact_id"] for item in ranked] == ["profile", "note"]

    def test_semantic_score_works_without_token_overlap(self):
        from app.memory_store import hybrid_rank

        entries = [
            self._entry("a", "у меня живёт кот", embedding=[0.99, 0.1]),
        ]
        ranked = hybrid_rank("любимый питомец", entries, query_embedding=[1.0, 0.0], limit=5)
        assert ranked and ranked[0]["fact_id"] == "a"
        assert ranked[0]["score"] >= 0.5

    def test_temporal_window_filters_old_entries(self):
        from app.memory_store import hybrid_rank

        old = (datetime.now(UTC) - timedelta(days=10)).isoformat()
        entries = [
            self._entry("old", "Сегодня ходил в кино", created_at=old),
            self._entry("new", "Сегодня ходил в кино"),
        ]
        ranked = hybrid_rank("сегодня кино", entries, limit=5)
        assert [item["fact_id"] for item in ranked] == ["new"]


class TestEmbedderClient:
    def test_no_url_means_unconfigured_and_no_request(self, monkeypatch):
        from app.memory_embed import MemoryEmbedder

        embedder = MemoryEmbedder("")
        assert embedder.configured is False
        monkeypatch.setattr("requests.post", lambda *a, **k: pytest.fail("must not call HTTP"))
        assert embedder.embed(["text"]) is None

    def test_successful_embed_parses_vectors(self, monkeypatch):
        from app.memory_embed import MemoryEmbedder

        class Response:
            def raise_for_status(self):
                return None

            def json(self):
                return {"embeddings": [[0.1, 0.2], [0.3, 0.4]]}

        monkeypatch.setattr("app.memory_embed.requests.post", lambda *a, **k: Response())
        embedder = MemoryEmbedder("http://embed:8767")
        assert embedder.embed(["a", "b"]) == [[0.1, 0.2], [0.3, 0.4]]

    def test_failure_opens_circuit_breaker(self, monkeypatch):
        from app.memory_embed import MemoryEmbedder

        calls = []

        def fail(*args, **kwargs):
            calls.append(1)
            raise RuntimeError("down")

        monkeypatch.setattr("app.memory_embed.requests.post", fail)
        embedder = MemoryEmbedder("http://embed:8767")
        assert embedder.embed(["a"]) is None
        assert embedder.embed(["b"]) is None
        assert len(calls) == 1
        assert embedder.available is False

    def test_bad_payload_is_rejected(self, monkeypatch):
        from app.memory_embed import MemoryEmbedder

        class Response:
            def raise_for_status(self):
                return None

            def json(self):
                return {"embeddings": []}

        monkeypatch.setattr("app.memory_embed.requests.post", lambda *a, **k: Response())
        embedder = MemoryEmbedder("http://embed:8767")
        assert embedder.embed(["a"]) is None


class TestSchemaAndConfig:
    def test_memory_entries_table_is_created_in_schema(self):
        from pathlib import Path

        source = Path("app/database.py").read_text(encoding="utf-8")
        assert "CREATE TABLE IF NOT EXISTS memory_entries" in source
        assert "embedding JSONB" in source

    def test_embedding_url_and_timeout_have_config_entries(self):
        from pathlib import Path

        config = Path("app/config.py").read_text(encoding="utf-8")
        assert 'app.config["MEMORY_EMBED_URL"]' in config
        assert 'app.config["MEMORY_EMBED_TIMEOUT_S"]' in config

class TestLegacyMigration:
    def test_reads_active_rows_with_metadata_from_legacy_sqlite(self, tmp_path):
        import sqlite3

        from app.slm_import import read_legacy_slm_facts

        db = tmp_path / "memory.db"
        conn = sqlite3.connect(str(db))
        conn.execute(
            "CREATE TABLE atomic_facts (fact_id TEXT PRIMARY KEY, content TEXT, confidence REAL, "
            "created_at TEXT, lifecycle TEXT, profile_id TEXT)"
        )
        conn.executemany(
            "INSERT INTO atomic_facts VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("f1", "Я живу в Тбилиси", 0.9, "2026-01-01T10:00:00", "active", "alice"),
                ("f2", "Архивный факт", 0.8, "2026-01-01T10:00:00", "archived", "alice"),
                ("f3", "Чужой факт", 0.9, "2026-01-01T10:00:00", "active", "bob"),
            ],
        )
        conn.commit()
        meta = tmp_path / "meta.db"
        mconn = sqlite3.connect(str(meta))
        mconn.execute(
            "CREATE TABLE fact_meta (fact_id TEXT PRIMARY KEY, profile TEXT, kind TEXT, source TEXT, "
            "confidence REAL, created_at TEXT)"
        )
        mconn.execute(
            "INSERT INTO fact_meta VALUES (?, ?, ?, ?, ?, ?)",
            ("f1", "alice", "profile", "user_request", 1.0, "2026-01-01"),
        )
        mconn.commit()
        mconn.close()
        conn.close()

        rows = read_legacy_slm_facts(str(db), "alice", str(meta))
        assert len(rows) == 1
        assert rows[0]["content"] == "Я живу в Тбилиси"
        assert rows[0]["kind"] == "profile"
        assert rows[0]["source"] == "user_request"
        assert rows[0]["confidence"] == 1.0

    def test_missing_file_returns_empty(self, tmp_path):
        from app.slm_import import read_legacy_slm_facts

        assert read_legacy_slm_facts(str(tmp_path / "missing.db"), "alice") == []


class TestReplacementCompleteness:
    def test_new_embedding_sidecar_replaces_superlocalmemory_everywhere(self):
        from pathlib import Path

        root = Path(".")
        assert (root / "services/memory-embed/app.py").exists()
        assert (root / "services/memory-embed/Dockerfile").exists()
        assert not (root / "services/superlocalmemory").exists()
        compose = (root / "docker-compose.gpu.base.yml").read_text(encoding="utf-8")
        cpu = (root / "docker-compose.cpu.yml").read_text(encoding="utf-8")
        for text in (compose, cpu):
            assert "memory-embed" in text
            assert "superlocalmemory" not in text
            assert "slm_data" not in text
            assert "flai-superlocalmemory" not in text

    def test_workflow_and_metadata_point_at_the_new_sidecar(self):
        from pathlib import Path

        workflow = Path(".github/workflows/images.yml").read_text(encoding="utf-8")
        assert "flai-memory-embed" in workflow
        assert "flai-superlocalmemory" not in workflow
        metadata = Path(".github/dockerhub-metadata.json").read_text(encoding="utf-8")
        assert "flai-memory-embed" in metadata
        assert "flai-superlocalmemory" not in metadata

    def test_module_no_longer_uses_http_for_storage(self):
        from pathlib import Path

        source = Path("modules/slm.py").read_text(encoding="utf-8")
        assert "requests" not in source
        assert "MemoryRepository" in source
        assert "MEMORY_EMBED_URL" in source


class TestAdaptiveRecall:
    def test_adaptive_settings_defaults_and_overrides(self):
        from app.memory_store import adaptive_recall_settings

        defaults = adaptive_recall_settings({})
        assert defaults["adaptive"] is True
        assert defaults["adaptive_floor"] == 0.40
        assert defaults["adaptive_ratio"] == 0.75
        assert defaults["adaptive_contrast"] == 0.05
        assert defaults["adaptive_max_facts"] == 3

        custom = adaptive_recall_settings(
            {
                "SLM_ADAPTIVE_RECALL": "0",
                "SLM_ADAPTIVE_FLOOR": "0.5",
                "SLM_ADAPTIVE_RATIO": "0.8",
                "SLM_ADAPTIVE_CONTRAST": "0.1",
                "SLM_ADAPTIVE_MAX_FACTS": "2",
            }
        )
        assert custom == {
            "adaptive": False,
            "adaptive_floor": 0.5,
            "adaptive_ratio": 0.8,
            "adaptive_contrast": 0.1,
            "adaptive_max_facts": 2,
        }

    def test_adaptive_cutoff_requires_absolute_floor(self):
        from app.memory_store import adaptive_cutoff

        assert adaptive_cutoff([], floor=0.4, ratio=0.75, contrast=0.05) is None
        assert adaptive_cutoff([0.39, 0.2, 0.1], floor=0.4, ratio=0.75, contrast=0.05) is None

    def test_adaptive_cutoff_requires_contrast_over_background(self):
        from app.memory_store import adaptive_cutoff

        # best clears the floor but the rest of the store is almost as close
        assert adaptive_cutoff([0.55, 0.52, 0.51], floor=0.4, ratio=0.75, contrast=0.05) is None

    def test_adaptive_cutoff_uses_ratio_for_multiple_facts(self):
        from app.memory_store import adaptive_cutoff

        cutoff = adaptive_cutoff([0.8, 0.65, 0.2], floor=0.4, ratio=0.75, contrast=0.05)
        assert cutoff == pytest.approx(0.6)
        cutoff = adaptive_cutoff([0.45, 0.2, 0.1], floor=0.4, ratio=0.75, contrast=0.05)
        assert cutoff == 0.4
