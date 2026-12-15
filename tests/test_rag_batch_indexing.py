"""Batched indexing: same vectors and points, bounded peak memory, error cleanup."""

from __future__ import annotations

import uuid
from unittest.mock import Mock, patch

import pytest


def _module(batch_size: int = 2):
    from modules.rag import RagModule

    module = RagModule.__new__(RagModule)
    module.logger = Mock()
    module.qdrant_client = Mock()
    module.collection_name_prefix = "user_"
    module.chunk_size = 500
    module.chunk_overlap = 50
    module.chunk_strategy = "fixed"
    module.embed_batch_size = batch_size
    module.check_availability = Mock(return_value=True)
    module._reuse_indexed_content = Mock(return_value=None)
    module._ensure_collection = Mock()
    module._store_chunks = Mock()
    module._store_centroid = Mock()
    return module


DOC_INFO = {"filename": "big.txt", "file_ext": ".txt"}
CHUNKS = ["chunk-0", "chunk-1", "chunk-2", "chunk-3", "chunk-4"]
VECTORS = [[0.0, 0.0], [2.0, 2.0], [4.0, 4.0], [6.0, 6.0], [8.0, 8.0]]


def _run_index(module, *, vectors=VECTORS, chunks=CHUNKS):
    by_chunk = dict(zip(chunks, vectors, strict=True))
    module._get_batch_embeddings = Mock(side_effect=lambda texts: [by_chunk[text] for text in texts])

    def _extract(_path):
        return "text"

    def _chunk(_text, _size, _overlap):
        return list(chunks)

    with (
        patch("modules.rag.get_document", return_value=DOC_INFO),
        patch("modules.rag.extract_text_from_file", side_effect=_extract),
        patch("modules.rag.chunk_text", side_effect=_chunk),
        patch("app.db.delete_kg_document"),
    ):
        return module.index_document("bob", "target", "/documents/big.txt")


@pytest.mark.unit
def test_index_document_embeds_and_upserts_in_batches():
    module = _module(batch_size=2)

    result = _run_index(module)

    assert result == (True, "Indexed 5 chunks")
    assert module._get_batch_embeddings.call_count == 3
    assert [call.args[0] for call in module._get_batch_embeddings.call_args_list] == [
        CHUNKS[0:2],
        CHUNKS[2:4],
        CHUNKS[4:5],
    ]
    assert module.qdrant_client.upsert.call_count == 3
    upserted = [point for call in module.qdrant_client.upsert.call_args_list for point in call.kwargs["points"]]
    assert [point.payload["chunk_index"] for point in upserted] == [0, 1, 2, 3, 4]
    assert [point.payload["text"] for point in upserted] == CHUNKS
    assert [point.payload["doc_id"] for point in upserted] == ["target"] * 5
    assert [point.payload["user_id"] for point in upserted] == ["bob"] * 5
    assert [point.id for point in upserted] == [
        str(uuid.uuid5(uuid.NAMESPACE_DNS, f"target_{index}")) for index in range(5)
    ]
    assert [point.vector for point in upserted] == VECTORS
    module._store_chunks.assert_called_once_with("bob", "target", "big.txt", CHUNKS, refresh=True)
    module._store_centroid.assert_called_once_with("bob", "target", [4.0, 4.0])


@pytest.mark.unit
def test_failed_embedding_midway_removes_partial_points():
    module = _module(batch_size=2)

    def _flaky(texts):
        if texts[0] == "chunk-2":
            return [None, [4.0, 4.0]]
        return [[0.0, 0.0], [2.0, 2.0]]

    module._get_batch_embeddings = Mock(side_effect=_flaky)
    with (
        patch("modules.rag.get_document", return_value=DOC_INFO),
        patch("modules.rag.extract_text_from_file", return_value="text"),
        patch("modules.rag.chunk_text", return_value=list(CHUNKS)),
        patch("app.db.delete_kg_document"),
    ):
        result = module.index_document("bob", "target", "/documents/big.txt")

    assert result == (False, "Failed to get embedding for a chunk")
    assert module.qdrant_client.upsert.call_count == 1
    # One delete at the start of a re-index, one cleanup of the partial batch.
    assert module.qdrant_client.delete.call_count == 2
    module._store_chunks.assert_not_called()
    module._store_centroid.assert_not_called()


@pytest.mark.unit
def test_failed_upsert_midway_removes_partial_points():
    module = _module(batch_size=2)
    module.qdrant_client.upsert.side_effect = [None, RuntimeError("collection gone")]

    result = _run_index(module)

    assert result == (False, "Qdrant error: collection gone")
    assert module.qdrant_client.delete.call_count == 2
    module._store_chunks.assert_not_called()
    module._store_centroid.assert_not_called()
