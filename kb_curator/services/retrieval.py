"""搜索和问答共用检索校验，独立维护曝光量和命中量。"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from kb_curator.models.db_tables import EntrySearchStats, KnowledgeBaseTable, KnowledgeEntryTable


async def search_total(session: AsyncSession, kb_id: str) -> int:
    return (
        await session.scalar(
            select(KnowledgeBaseTable.search_count).where(KnowledgeBaseTable.kb_id == kb_id)
        )
        or 0
    )


async def record_search(session: AsyncSession, kb_id: str, hits: set[str]) -> None:
    stmt = insert(KnowledgeBaseTable).values(kb_id=kb_id, search_count=1)
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=["kb_id"], set_={"search_count": KnowledgeBaseTable.search_count + 1}
        )
    )
    if hits:
        stmt = insert(EntrySearchStats).values(
            [dict(kb_id=kb_id, entry_id=eid, hits=1) for eid in hits]
        )
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=["entry_id"], set_={"hits": EntrySearchStats.hits + 1}
            )
        )
    await session.commit()


async def retrieve(
    session: AsyncSession,
    store: Any,
    kb_id: str,
    embedding: list[float],
    top_k: int,
    filters: dict | None = None,
) -> list[dict]:
    # 逐步扩大候选集，避免已归档分块占满前 K 个位置。
    limit = top_k
    while True:
        candidates = store.search(query_embedding=embedding, top_k=limit, kb_id=kb_id)
        ids = {
            r["metadata"]["entry_id"] for r in candidates if r.get("metadata", {}).get("entry_id")
        }
        if not ids and len(candidates) < limit:
            return []
        rows = await session.execute(
            select(KnowledgeEntryTable.id, KnowledgeEntryTable.version).where(
                KnowledgeEntryTable.kb_id == kb_id,
                KnowledgeEntryTable.status == "active",
                KnowledgeEntryTable.id.in_(ids),
            )
        )
        versions = dict(rows.all())
        results = []
        for row in candidates:
            meta = row.get("metadata", {})
            eid = meta.get("entry_id")
            if eid not in versions or versions[eid] != meta.get("entry_version", 1):
                continue
            if any(meta.get(k) != v for k, v in (filters or {}).items()):
                continue
            results.append(row)
            if len(results) == top_k:
                break
        if len(results) == top_k or len(candidates) < limit or limit >= 4096:
            break
        limit = min(limit * 2, 4096)
    missing = {r["metadata"]["entry_id"] for r in results if not r["metadata"].get("content")}
    if missing:
        contents = dict(
            (
                await session.execute(
                    select(KnowledgeEntryTable.id, KnowledgeEntryTable.content).where(
                        KnowledgeEntryTable.id.in_(missing), KnowledgeEntryTable.kb_id == kb_id
                    )
                )
            ).all()
        )
        results = [
            {
                **r,
                "metadata": {
                    **r["metadata"],
                    "content": r["metadata"].get("content")
                    or contents.get(r["metadata"]["entry_id"], ""),
                },
            }
            for r in results
        ]
    return results
