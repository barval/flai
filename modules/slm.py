# modules/slm.py
"""
Long-term memory module via SuperLocalMemory (SLM).

Provides persistent, cross-session memory for AI conversations using
local-only zero-LLM retrieval (Fisher-Rao metric, SQLite-backed).
Each user gets their own isolated database via SLM_DATA_DIR.
"""

import logging
from typing import Any

import requests

from app.mixins import TranslationMixin


class SlmModule(TranslationMixin):
    """Interface to SuperLocalMemory for long-term cross-session memory."""

    def __init__(self, app=None):
        self.logger = logging.getLogger(__name__)
        self.url = None
        self.available = False
        self.recall_limit = 3

        if app:
            self.init_app(app)

    def init_app(self, app):
        """Initialize with Flask app config."""
        self.url = app.config.get("SLM_URL", "http://flai-slm:8766").rstrip("/")
        self.recall_limit = app.config.get("SLM_RECALL_LIMIT", 3)
        self.check_availability()

    def check_availability(self) -> bool:
        """Check if SLM MCP server is reachable."""
        if not self.url:
            self.available = False
            return False
        try:
            resp = requests.get(f"{self.url}/health", timeout=5)
            self.available = resp.status_code == 200
            if self.available:
                self.logger.info(f"SuperLocalMemory available at {self.url}")
            else:
                self.logger.warning(f"SuperLocalMemory health failed: {resp.status_code}")
            return self.available  # type: ignore[no-any-return]
        except Exception as e:
            self.logger.warning(f"SuperLocalMemory not available: {e}")
            self.available = False
            return False

    def remember(self, text: str, metadata: dict[str, Any] | None = None, profile: str | None = None) -> bool:
        """Save a fact to long-term memory.

        Args:
            text: The fact string to store.
            metadata: Optional dict with session_id, type, etc.
            profile: User ID for per-user database isolation.

        Returns:
            True if saved successfully.
        """
        if not self.available and not self.check_availability():
            return False
        payload: dict[str, Any] = {"text": text}
        if metadata:
            payload["metadata"] = metadata
        if profile:
            payload["profile"] = profile
        try:
            resp = requests.post(f"{self.url}/remember", json=payload, timeout=300)
            if resp.status_code != 200:
                return False
            # The wrapper answers 200 even when the daemon refused the write; the
            # body is the only place that says so. Checking the status code alone
            # reported every fact as saved while the daemon was down, and the
            # store quietly stopped growing for days.
            try:
                body = resp.json()
            except ValueError:
                return True
            return bool(body.get("success", True))
        except Exception as e:
            self.logger.warning(f"SLM remember failed: {e}")
            return False

    def recall(
        self, query: str, limit: int | None = None, profile: str | None = None, semantic: bool = False
    ) -> list[dict[str, Any]]:
        """Retrieve relevant facts from long-term memory.

        Args:
            query: Search query string.
            limit: Max results to return.
            profile: User ID for per-user database isolation.
            semantic: If True, use full semantic search (subprocess, slower).
                      If False, read latest facts via direct SQLite (fast).

        Returns:
            List of dicts with 'text', 'score' keys.
        """
        if not self.available and not self.check_availability():
            return []
        limit = limit or self.recall_limit
        payload: dict[str, Any] = {"query": query, "limit": limit, "semantic": semantic}
        if profile:
            payload["profile"] = profile
        try:
            resp = requests.post(
                f"{self.url}/recall",
                json=payload,
                timeout=15,
            )
            if resp.status_code == 200:
                data = resp.json()
                return data.get("data", {}).get("results", [])  # type: ignore[no-any-return]
            return []
        except Exception as e:
            self.logger.warning(f"SLM recall failed: {e}")
            return []

    def warmup(self) -> bool:
        """One recall to load the daemon's index before the first real question.

        Measured 2026-12-13: the first recall after a restart took longer than
        the 15 s request timeout, so that one answer ran without long-term
        memory. The warm-up runs in the background with a generous timeout.
        """
        if not self.available and not self.check_availability():
            return False
        try:
            resp = requests.post(
                f"{self.url}/recall",
                json={"query": "warmup", "limit": 1, "profile": "__warmup__"},
                timeout=90,
            )
            return resp.status_code == 200
        except Exception as e:
            self.logger.debug(f"SLM warm-up failed: {e}")
            return False

    def forget(self, query: str, profile: str | None = None) -> bool:
        """Delete memories matching a query (fuzzy delete).

        Args:
            query: Query to match memories for deletion.
            profile: User ID for per-user database isolation.

        Returns:
            True if forgotten successfully.
        """
        if not self.available:
            return False
        payload: dict[str, Any] = {"query": query}
        if profile:
            payload["profile"] = profile
        try:
            resp = requests.post(f"{self.url}/forget", json=payload, timeout=30)
            return resp.status_code == 200
        except Exception as e:
            self.logger.warning(f"SLM forget failed: {e}")
            return False

    def list_facts(self, limit: int = 20, profile: str | None = None) -> list[dict[str, Any]]:
        """List recent memories chronologically.

        Args:
            limit: Max number of facts to return.
            profile: User ID for per-user database isolation.

        Returns:
            List of dicts with fact details.
        """
        if not self.available:
            return []
        payload: dict[str, Any] = {"limit": limit}
        if profile:
            payload["profile"] = profile
        try:
            resp = requests.post(f"{self.url}/list", json=payload, timeout=10)
            if resp.status_code == 200:
                data = resp.json()
                return data.get("data", {}).get("results", [])  # type: ignore[no-any-return]
            return []
        except Exception as e:
            self.logger.warning(f"SLM list failed: {e}")
            return []

    def fact_meta_ids(self, profile: str, source: str) -> list[str]:
        """Ids of facts written by one source, from the wrapper's metadata store."""
        if not self.available and not self.check_availability():
            return []
        try:
            resp = requests.post(
                f"{self.url}/facts-by-source",
                json={"profile": profile, "source": source},
                timeout=10,
            )
            if resp.status_code == 200:
                return resp.json().get("fact_ids", [])  # type: ignore[no-any-return]
        except Exception as e:
            self.logger.warning(f"SLM facts-by-source failed: {e}")
        return []

    def delete_fact(
        self,
        fact_id: str,
        profile: str | None = None,
        reason: str | None = None,
        merged_into: str | None = None,
    ) -> bool:
        """Retire a fact: the daemon archives it rather than dropping the row.

        Args:
            fact_id: The ID of the fact to retire.
            profile: User ID for per-user database isolation.
            reason: Why it was retired (duplicate, decayed, model_response, superseded).
            merged_into: The id of the fact that replaced it, when one did.

        Returns:
            True if archived successfully.
        """
        if not self.available:
            return False
        payload: dict[str, Any] = {"id": fact_id}
        if profile:
            payload["profile"] = profile
        if reason:
            payload["reason"] = reason
        if merged_into:
            payload["merged_into"] = merged_into
        try:
            resp = requests.post(f"{self.url}/delete", json=payload, timeout=30)
            return resp.status_code == 200
        except Exception as e:
            self.logger.warning(f"SLM delete_fact failed: {e}")
            return False

    def delete_profile(self, profile: str) -> bool:
        """Permanently delete a user's SLM profile and all its facts.

        Routes through the HTTP proxy which performs a daemon-side GDPR
        erasure (facts, embeddings, indexes) and removes the profile row.
        Non-existent profiles are reported as a failure, never an error.

        Args:
            profile: User ID (profile name) to delete.

        Returns:
            True if the profile was fully removed.
        """
        if not profile:
            return False
        if not self.available and not self.check_availability():
            return False
        try:
            resp = requests.post(f"{self.url}/delete-profile", json={"profile": profile}, timeout=60)
            if resp.status_code == 200:
                return bool(resp.json().get("success", False))
            return False
        except Exception as e:
            self.logger.warning(f"SLM delete_profile failed for {profile}: {e}")
            return False

    def check_similarity(self, text: str, profile: str | None = None) -> float:
        """Check semantic similarity of text against existing facts.

        Uses the SLM daemon's embedding model to find the closest fact
        and returns its similarity score (0.0–1.0).

        Args:
            text: Candidate text to check.
            profile: User ID for per-user database isolation.

        Returns:
            Similarity score (0.0 = no match, 1.0 = identical).
        """
        if not self.available and not self.check_availability():
            return 0.0
        payload: dict[str, Any] = {"text": text}
        if profile:
            payload["profile"] = profile
        try:
            resp = requests.post(f"{self.url}/similarity", json=payload, timeout=10)
            if resp.status_code == 200:
                data = resp.json()
                return data.get("max_similarity", 0.0)  # type: ignore[no-any-return]
            return 0.0
        except Exception as e:
            self.logger.warning(f"SLM check_similarity failed: {e}")
            return 0.0
