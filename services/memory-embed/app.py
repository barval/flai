"""Lightweight CPU embedding sidecar for FLAI long-term memory.

Replaces the torch/SuperLocalMemory daemon: one small ONNX multilingual model
(FastEmbed) served over a tiny HTTP contract. FLAI stores the vectors in
PostgreSQL and computes cosine similarity itself; this service only turns text
into normalized embeddings.
"""

from __future__ import annotations

import os
import threading

from fastembed import TextEmbedding
from flask import Flask, jsonify, request

MODEL_NAME = os.environ.get("MEMORY_EMBED_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2")
CACHE_DIR = os.environ.get("FASTEMBED_CACHE_PATH", "/app/models")
MAX_TEXTS = 64
MAX_CHARS = 4000

app = Flask(__name__)
_model_lock = threading.Lock()
_model = TextEmbedding(model_name=MODEL_NAME, cache_dir=CACHE_DIR)


def _normalize(vector: list[float]) -> list[float]:
    norm = sum(float(x) * float(x) for x in vector) ** 0.5
    if norm == 0:
        return [float(x) for x in vector]
    return [float(x) / norm for x in vector]


@app.get("/health")
def health():
    return jsonify({"status": "ok", "model": MODEL_NAME})


@app.post("/embed")
def embed():
    payload = request.get_json(silent=True) or {}
    texts = payload.get("texts")
    if not isinstance(texts, list) or not texts or len(texts) > MAX_TEXTS:
        return jsonify({"error": "texts must be a non-empty list of at most 64 strings"}), 400
    cleaned: list[str] = []
    for text in texts:
        if not isinstance(text, str):
            return jsonify({"error": "every text must be a string"}), 400
        cleaned.append(text[:MAX_CHARS])
    try:
        with _model_lock:
            vectors = [_normalize(list(vec)) for vec in _model.embed(cleaned)]
    except Exception as e:
        app.logger.exception("embedding failed")
        return jsonify({"error": str(e)}), 500
    return jsonify({"model": MODEL_NAME, "embeddings": vectors})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("MEMORY_EMBED_PORT", "8767")))
