"""Memory warm-up now only pre-loads the optional embedding sidecar.

The PostgreSQL store has no cold start; the warm-up remains for the ONNX
embedding model so the first chat after a restart does not pay model load.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.unit


def test_warmup_without_embedding_sidecar_is_a_noop_success():
    from modules.slm import SlmModule

    module = SlmModule(
        app=SimpleNamespace(config={"MEMORY_EMBED_URL": "", "SLM_RECALL_LIMIT": 7, "MEMORY_EMBED_TIMEOUT_S": 10}),
        repository=SimpleNamespace(),
    )
    assert module.warmup() is True


def test_warmup_embeds_a_tiny_probe():
    from modules.slm import SlmModule

    class Embedder:
        configured = True
        available = True

        def __init__(self):
            self.calls = []

        def embed(self, texts):
            self.calls.append(texts)
            return [[1.0, 0.0]]

        def warmup(self):
            self.calls.append(["warmup"])
            return True

    embedder = Embedder()
    module = SlmModule(
        app=SimpleNamespace(config={"MEMORY_EMBED_URL": "http://embed", "SLM_RECALL_LIMIT": 7, "MEMORY_EMBED_TIMEOUT_S": 10}),
        repository=SimpleNamespace(),
        embedder=embedder,
    )
    assert module.warmup() is True
    assert embedder.calls == [["warmup"]]
