"""FAISS vector store service."""

from __future__ import annotations

import fcntl
import os
import tempfile
import threading
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any

import numpy as np

from kb_curator.core.config import get_settings
from kb_curator.core.logging import get_logger

log = get_logger(__name__)

# 旧版 NumPy 缺少 FAISS 自动检测 CPU 指令集所用的 numpy._core。
if np.lib.NumpyVersion(np.__version__) < "1.25.0":
    os.environ.setdefault("FAISS_OPT_LEVEL", "generic")


class FAISSVectorStore:
    """FAISS-based vector store for knowledge base embeddings."""

    def __init__(self, dimension: int = 1536, index_path: Path | None = None) -> None:
        self._dimension = dimension
        self._index_path = index_path
        self._index = None  # Lazily initialized
        self._id_map: dict[int, str] = {}  # faiss_index -> chunk_id
        self._reverse_map: dict[str, int] = {}  # chunk_id -> faiss_index
        self._metadata: dict[str, dict[str, Any]] = {}  # chunk_id -> metadata

        self._mutex = threading.RLock()
        self._revision = None

    def _snapshot_revision(self):
        if self._index_path is None:
            return None
        try:
            stat = (self._index_path / "snapshot.npz").stat()
        except FileNotFoundError:
            return None
        return stat.st_ino, stat.st_mtime_ns, stat.st_size

    def _ensure_index(self) -> None:
        import faiss

        revision = self._snapshot_revision()
        if self._index is not None and self._revision == revision:
            return
        index = faiss.IndexFlatIP(self._dimension)
        ids, metadata = {}, {}
        if self._index_path:
            legacy = self._index_path / "faiss.index"
            meta = self._index_path / "metadata.npz"
            if revision is not None:
                with np.load(self._index_path / "snapshot.npz", allow_pickle=True) as data:
                    index = faiss.deserialize_index(data["index"])
                    ids = data["id_map"].item()
                    metadata = data["metadata"].item()
            elif legacy.exists() or meta.exists():
                # 旧版双文件只读，首次成功写入后切换到完整快照。
                index = faiss.read_index(str(legacy))
                with np.load(meta, allow_pickle=True) as data:
                    ids = data["id_map"].item()
                    metadata = data["metadata"].item()
        if (
            index.d != self._dimension
            or set(ids) != set(range(index.ntotal))
            or set(ids.values()) != set(metadata)
        ):
            raise ValueError("FAISS 索引维度或分块映射不一致")
        self._index, self._id_map, self._metadata = index, ids, metadata
        self._reverse_map = {cid: i for i, cid in ids.items()}
        self._revision = revision

    def _publish(self):
        import faiss

        if self._index_path is None:
            return
        with tempfile.NamedTemporaryFile(
            dir=self._index_path, prefix=".snapshot-", delete=False
        ) as tmp:
            try:
                np.savez(
                    tmp,
                    index=faiss.serialize_index(self._index),
                    id_map=self._id_map,
                    metadata=self._metadata,
                )
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(tmp.name, self._index_path / "snapshot.npz")
                self._revision = self._snapshot_revision()
            finally:
                Path(tmp.name).unlink(missing_ok=True)

    @contextmanager
    def _write(self):
        # 锁覆盖重新加载、变更、发布全过程。读者只会打开原子替换前或后的完整文件。
        with self._mutex:
            if self._index_path:
                self._index_path.mkdir(parents=True, exist_ok=True)
            with (
                (self._index_path / ".write.lock").open("a") if self._index_path else nullcontext()
            ) as lock:
                if lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                self._ensure_index()
                try:
                    yield
                except BaseException:
                    if self._index_path:
                        self._index = None
                    raise

    def save_index(self) -> None:
        """保留旧调用接口。修改操作已自动发布，避免旧进程覆盖新快照。"""
        with self._write():
            if self._revision is None:
                self._publish()

    def add(self, chunk_id, embedding, metadata=None) -> None:
        self.add_batch([chunk_id], [embedding], [metadata])

    def add_batch(self, chunk_ids, embeddings, metadatas=None) -> None:
        self._change(chunk_ids, embeddings, metadatas)

    def replace_entry(self, entry_id: str, chunk_ids, embeddings, metadatas) -> bool:
        """一次提交同一条目的旧分块删除和新分块添加。"""
        if not entry_id:
            raise ValueError("缺少条目 ID")
        return self._change(chunk_ids, embeddings, metadatas, entry_id=entry_id)

    def remove_older_versions(self, entry_id: str, version: int) -> None:
        self._change([], [], [], entry_id=entry_id, before_version=version)

    def _change(
        self, chunk_ids, embeddings, metadatas, *, entry_id=None, remove_ids=(), before_version=None
    ) -> bool:
        import faiss

        if len(chunk_ids) != len(embeddings) or len(set(chunk_ids)) != len(chunk_ids):
            raise ValueError("分块 ID 重复或向量数量不匹配")
        if chunk_ids:
            mat = np.array(embeddings, dtype=np.float32)
            if mat.shape != (len(chunk_ids), self._dimension):
                raise ValueError("向量维度不匹配")
            faiss.normalize_L2(mat)
        with self._write():
            obsolete = set(remove_ids).intersection(self._reverse_map)
            if entry_id:
                obsolete.update(
                    cid
                    for cid, meta in self._metadata.items()
                    if meta.get("entry_id") == entry_id
                    and (before_version is None or meta.get("entry_version", 1) < before_version)
                )
                if obsolete and metadatas:
                    newest = max(self._metadata[cid].get("entry_version", 1) for cid in obsolete)
                    if newest > (metadatas[0] or {}).get("entry_version", 1):
                        raise ValueError("已有更新版本，跳过过期写入")
            if any(cid in self._reverse_map and cid not in obsolete for cid in chunk_ids):
                raise ValueError("分块 ID 已存在")
            if obsolete:
                indices = [idx for idx, cid in self._id_map.items() if cid in obsolete]
                self._index.remove_ids(np.asarray(indices, dtype=np.int64))
                kept = [cid for _, cid in sorted(self._id_map.items()) if cid not in obsolete]
                self._id_map = dict(enumerate(kept))
                self._reverse_map = {cid: i for i, cid in self._id_map.items()}
                for cid in obsolete:
                    self._metadata.pop(cid, None)
            if chunk_ids:
                start = self._index.ntotal
                self._index.add(mat)
                for i, cid in enumerate(chunk_ids):
                    self._id_map[start + i] = cid
                    self._reverse_map[cid] = start + i
                    self._metadata[cid] = (
                        (metadatas[i] or {}) if metadatas and i < len(metadatas) else {}
                    )
            if obsolete or chunk_ids:
                self._publish()
            return bool(obsolete)

    def search(
        self,
        query_embedding: list[float],
        top_k: int = 10,
        kb_id: str | None = None,
        threshold: float = 0.0,
    ) -> list[dict[str, Any]]:
        with self._mutex:
            return self._search(query_embedding, top_k, kb_id, threshold)

    def _search(
        self,
        query_embedding: list[float],
        top_k: int = 10,
        kb_id: str | None = None,
        threshold: float = 0.0,
    ) -> list[dict[str, Any]]:
        """Search for similar vectors, optionally filtered by kb_id."""
        import faiss

        self._ensure_index()
        assert self._index is not None

        if self._index.ntotal == 0:
            return []

        vec = np.array([query_embedding], dtype=np.float32)
        faiss.normalize_L2(vec)

        # Over-fetch to account for kb_id filtering
        fetch_k = min(top_k * 3, self._index.ntotal)
        scores, indices = self._index.search(vec, fetch_k)

        results = []
        for score, idx in zip(scores[0], indices[0]):
            if idx < 0:
                continue
            if score < threshold:
                continue
            chunk_id = self._id_map.get(int(idx))
            if chunk_id is None:
                continue
            meta = self._metadata.get(chunk_id, {})
            # Filter by kb_id if specified
            if kb_id and meta.get("kb_id") != kb_id:
                continue
            results.append(
                {
                    "chunk_id": chunk_id,
                    "score": float(score),
                    "metadata": meta,
                }
            )
            if len(results) >= top_k:
                break

        return results

    def remove(self, chunk_ids: list[str]) -> None:
        self._change([], [], [], remove_ids=chunk_ids)

    def get_chunk_ids_by_entry(self, entry_id: str) -> list[str]:
        with self._mutex:
            self._ensure_index()
            return [cid for cid, meta in self._metadata.items() if meta.get("entry_id") == entry_id]

    @property
    def total_vectors(self) -> int:
        with self._mutex:
            self._ensure_index()
            return self._index.ntotal


# ---- Singleton management per kb_id ----

_stores: dict[str, FAISSVectorStore] = {}


def get_vector_store(kb_id: str | None = None) -> FAISSVectorStore:
    """Get or create a FAISSVectorStore instance.

    If kb_id is provided, the store uses a subdirectory for that KB.
    """
    settings = get_settings()
    vs = settings.vector_store
    if kb_id:
        index_path = vs.faiss_index_path / kb_id
    else:
        index_path = vs.faiss_index_path

    key = kb_id or "__default__"
    if key not in _stores:
        store = FAISSVectorStore(
            dimension=settings.llm.embedding_dimensions,
            index_path=index_path,
        )
        _stores[key] = store
    return _stores[key]


def reset_vector_stores() -> None:
    """Reset all vector store instances — useful for testing."""
    global _stores
    _stores = {}
