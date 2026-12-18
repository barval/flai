"""Client for the lightweight CPU embedding sidecar used by long-term memory.

The sidecar (``services/memory-embed``) runs a small ONNX multilingual model
through FastEmbed and exposes ``POST /embed``. It is optional: when no URL is
configured or the service is down, memory recall falls back to lexical matching
instead of blocking a chat request on a cold container.

A failed call opens a short circuit breaker (``_FAILURE_BACKOFF_S``) so a down
sidecar costs at most one short connect timeout, not one per message.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import requests

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT_S = 10.0
_FAILURE_BACKOFF_S = 60.0


class MemoryEmbedder:
    """Thin HTTP client with a per-instance failure circuit breaker."""

    def __init__(self, url: str | None, timeout_s: float = _DEFAULT_TIMEOUT_S):
        self.url = (url or "").strip().rstrip("/")
        self.timeout_s = float(timeout_s or _DEFAULT_TIMEOUT_S)
        self._down_until = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.url)

    @property
    def available(self) -> bool:
        return self.configured and time.monotonic() >= self._down_until

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        """Return one normalized vector per text, or None when unavailable."""
        if not texts or not self.configured:
            return None
        if time.monotonic() < self._down_until:
            return None
        cleaned = [str(text or "")[:4000] for text in texts]
        try:
            response = requests.post(
                f"{self.url}/embed",
                json={"texts": cleaned},
                timeout=(1.0, self.timeout_s),
            )
            response.raise_for_status()
            payload: Any = response.json()
            embeddings = payload.get("embeddings") if isinstance(payload, dict) else None
            if not isinstance(embeddings, list) or len(embeddings) != len(cleaned):
                raise ValueError("embedding count mismatch")
            normalized: list[list[float]] = []
            for vector in embeddings:
                if not isinstance(vector, list) or not vector:
                    raise ValueError("empty embedding")
                normalized.append([float(x) for x in vector])
            return normalized
        except Exception as e:
            self._down_until = time.monotonic() + _FAILURE_BACKOFF_S
            logger.warning(f"Memory embedding sidecar unavailable: {e}")
            return None

    def warmup(self) -> bool:
        """Ask the sidecar for one tiny embedding to load its model."""
        if not self.configured:
            return False
        result = self.embed(["warmup"])
        return bool(result)
