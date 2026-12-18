"""Long-term memory module (PostgreSQL + optional CPU embedding sidecar).

Replaces the SuperLocalMemory container: facts are rows in PostgreSQL
(``memory_entries``, beside typed intervals in ``memory_facts``), the merge and
extraction logic stays in FLAI, and semantic recall uses a lightweight ONNX
embedding sidecar when configured. The class keeps the ``SlmModule`` name and
method contract so every caller (chat, tasks, CLI, routes) is unchanged; the
HTTP wrapper and its SQLite daemon are gone.
"""

from __future__ import annotations

import logging
from typing import Any

from app.memory_embed import MemoryEmbedder
from app.memory_store import (
    MemoryRepository,
    _cosine,
    hybrid_rank,
    lexical_similarity,
    normalize_profile,
)
from app.mixins import TranslationMixin


class SlmModule(TranslationMixin):
    """Interface to PostgreSQL-backed long-term cross-session memory."""

    def __init__(self, app: Any = None, repository: MemoryRepository | None = None, embedder: MemoryEmbedder | None = None):
        self.logger = logging.getLogger(__name__)
        self.available = False
        self.recall_limit = 7
        self.adaptive_recall = False
        self.candidate_floor = 0.3
        self.repo = repository or MemoryRepository()
        self.embedder = embedder
        self.url = None
        if app is not None:
            self.init_app(app)

    def init_app(self, app: Any) -> None:
        """Initialize from Flask config; the store itself needs no health probe."""
        self.url = app.config.get("MEMORY_EMBED_URL")
        self.recall_limit = app.config.get("SLM_RECALL_LIMIT", 7)
        from app.memory_store import _config_flag

        self.adaptive_recall = _config_flag(app.config.get("SLM_ADAPTIVE_RECALL", False))
        self.candidate_floor = 0.1 if self.adaptive_recall else 0.3
        if self.embedder is None:
            self.embedder = MemoryEmbedder(
                self.url,
                timeout_s=float(app.config.get("MEMORY_EMBED_TIMEOUT_S", 10) or 10),
            )
        self.available = True

    def check_availability(self) -> bool:
        """Kept for callers that re-check; PostgreSQL needs no network probe."""
        return bool(self.available)

    def _embed_text(self, text: str) -> list[float] | None:
        if self.embedder is None or not getattr(self.embedder, "available", False):
            return None
        try:
            vectors = self.embedder.embed([text])
        except Exception as e:
            self.logger.debug(f"memory embed failed: {e}")
            return None
        if vectors and vectors[0]:
            return vectors[0]
        return None

    def remember(
        self,
        text: str,
        metadata: dict[str, Any] | None = None,
        profile: str | None = None,
    ) -> bool:
        """Persist one free-text memory fact for a user account."""
        if not self.available:
            return False
        body = str(text or "").strip()
        if not body:
            return False
        meta = dict(metadata or {})
        kind = str(meta.get("kind") or "note")
        source = str(meta.get("source") or "manual")
        try:
            confidence = float(meta.get("confidence", 0.7) if meta.get("confidence") is not None else 0.7)
        except (TypeError, ValueError):
            confidence = 0.7
        vector = self._embed_text(body)
        try:
            stored = self.repo.add_entry(
                normalize_profile(profile),
                body,
                kind=kind,
                source=source,
                confidence=confidence,
                session_id=meta.get("session_id") or None,
                metadata=meta,
                embedding=vector,
                embedding_model=str(meta.get("embedding_model") or ("memory-embed" if vector else "")),
            )
            return stored is not None
        except Exception as e:
            self.logger.warning(f"memory remember failed: {e}")
            return False

    def recall(
        self,
        query: str,
        limit: int | None = None,
        profile: str | None = None,
        semantic: bool = False,
    ) -> list[dict[str, Any]]:
        """Hybrid lexical + semantic recall, scoped to one user profile."""
        if not self.available:
            return []
        limit = int(limit or self.recall_limit or 7)
        try:
            entries = self.repo.list_entries(normalize_profile(profile), limit=500)
        except Exception as e:
            self.logger.warning(f"memory recall failed: {e}")
            return []
        if not entries:
            return []
        query_embedding = self._embed_text(query) if semantic or self.embedder is not None else None
        ranked = hybrid_rank(
            query,
            entries,
            query_embedding=query_embedding,
            limit=limit,
            min_candidate_score=self.candidate_floor,
        )
        return [{k: v for k, v in fact.items() if k not in ("embedding", "embedding_model")} for fact in ranked]

    def warmup(self) -> bool:
        """Load the embedding sidecar's model when one is configured."""
        if not self.available:
            return False
        if self.embedder is None or not getattr(self.embedder, "configured", False):
            return True
        try:
            return bool(self.embedder.warmup())
        except Exception as e:
            self.logger.debug(f"memory warm-up failed: {e}")
            return False

    def forget(self, query: str, profile: str | None = None) -> bool:
        """Archive memories matching a query."""
        if not self.available:
            return False
        try:
            matches = self.recall(query, limit=20, profile=profile)
            for fact in matches:
                fact_id = fact.get("fact_id") or fact.get("id")
                if fact_id:
                    self.delete_fact(str(fact_id), profile=profile, reason="forget")
            return True
        except Exception as e:
            self.logger.warning(f"memory forget failed: {e}")
            return False

    def list_facts(self, limit: int = 20, profile: str | None = None) -> list[dict[str, Any]]:
        """List active memories chronologically (newest first)."""
        if not self.available:
            return []
        try:
            return self.repo.list_entries(normalize_profile(profile), limit=int(limit or 20))
        except Exception as e:
            self.logger.warning(f"memory list failed: {e}")
            return []

    def fact_meta_ids(self, profile: str, source: str) -> list[str]:
        """Ids of active facts written by one source."""
        if not self.available:
            return []
        try:
            return self.repo.source_ids(normalize_profile(profile), source)
        except Exception as e:
            self.logger.warning(f"memory source ids failed: {e}")
            return []

    def delete_fact(
        self,
        fact_id: str,
        profile: str | None = None,
        reason: str | None = None,
        merged_into: str | None = None,
    ) -> bool:
        """Retire a fact by archiving it (nothing is physically deleted)."""
        if not self.available:
            return False
        try:
            return self.repo.archive_entry(str(fact_id), normalize_profile(profile), reason, merged_into)
        except Exception as e:
            self.logger.warning(f"memory delete failed: {e}")
            return False

    def delete_profile(self, profile: str) -> bool:
        """Permanently delete all memory facts of an account (GDPR erasure)."""
        if not profile:
            return False
        if not self.available:
            return False
        try:
            return self.repo.delete_profile(normalize_profile(profile))
        except Exception as e:
            self.logger.warning(f"memory delete_profile failed for {profile}: {e}")
            return False

    def check_similarity(self, text: str, profile: str | None = None) -> float:
        """Closest similarity of ``text`` to any active fact (0.0–1.0)."""
        if not self.available:
            return 0.0
        try:
            entries = self.repo.list_entries(normalize_profile(profile), limit=500)
        except Exception as e:
            self.logger.warning(f"memory similarity failed: {e}")
            return 0.0
        if not entries:
            return 0.0
        query_vector = self._embed_text(text)
        best = 0.0
        for entry in entries:
            lexical = lexical_similarity(text, str(entry.get("content") or ""))
            if lexical > best:
                best = lexical
            if query_vector and entry.get("embedding"):
                semantic = _cosine(query_vector, entry.get("embedding"))
                if semantic > best:
                    best = semantic
        return round(min(1.0, max(0.0, best)), 4)
