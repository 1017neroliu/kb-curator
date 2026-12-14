import multiprocessing
from unittest.mock import patch

import numpy as np
import pytest

from kb_curator.services.vector_store import FAISSVectorStore


def write_vectors(path, key, barrier):
    store = FAISSVectorStore(2, path)
    assert store.total_vectors == 1
    barrier.wait(timeout=15)
    store.add(key, [1, 0], {"entry_id": key})
    store.save_index()


def test_concurrent_writers_and_cached_reader(tmp_path):
    store = FAISSVectorStore(2, tmp_path)
    store.add("seed", [0, 1])
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    writers = [
        ctx.Process(target=write_vectors, args=(tmp_path, key, barrier)) for key in ("a", "b")
    ]
    for p in writers:
        p.start()
    for p in writers:
        p.join(20)
        assert p.exitcode == 0
    assert store.total_vectors == 3
    assert {r["chunk_id"] for r in store.search([1, 0])} == {"seed", "a", "b"}


def test_failed_replace_retains_snapshot(tmp_path):
    store = FAISSVectorStore(2, tmp_path)
    meta = [{"entry_id": "a", "entry_version": 2}]
    store.replace_entry("a", ["old"], [[1, 0]], meta)
    with patch("os.replace", side_effect=OSError("disk full")), pytest.raises(OSError):
        store.replace_entry("a", ["new"], [[0, 1]], meta)
    with pytest.raises(ValueError):
        store.replace_entry("a", ["stale"], [[0, 1]], [{"entry_id": "a"}])
    for reader in (store, FAISSVectorStore(2, tmp_path)):
        assert reader.get_chunk_ids_by_entry("a") == ["old"]
    assert not list(tmp_path.glob(".snapshot-*"))


def test_legacy_index_migration(tmp_path):
    import faiss

    index = faiss.IndexFlatIP(2)
    index.add(np.array([[1, 0]], dtype=np.float32))
    faiss.write_index(index, str(tmp_path / "faiss.index"))
    np.savez(tmp_path / "metadata.npz", id_map={0: "old"}, metadata={"old": {"entry_id": "a"}})
    store = FAISSVectorStore(2, tmp_path)
    store.add("new", [0, 1])
    assert FAISSVectorStore(2, tmp_path).total_vectors == 2


async def test_update_plan_replaces_vectors(tmp_path):
    from kb_curator.models.schemas import UpdateOperation, UpdatePlan
    from kb_curator.services.knowledge_updater import KnowledgeUpdater

    store = FAISSVectorStore(2, tmp_path)
    store.add("old", [1, 0], {"entry_id": "e"})
    op = UpdateOperation(
        target="vector_store",
        entry_id="e",
        strategy="replace",
        data={"chunk_ids": ["new"], "embeddings": [[0, 1]], "metadatas": [{"entry_id": "e"}]},
    )
    result = await KnowledgeUpdater("kb", vector_store=store).execute_plan(
        UpdatePlan(kb_id="kb", operations=[op])
    )
    assert result.success and store.get_chunk_ids_by_entry("e") == ["new"]
