"""上传、手动处理、数据源同步共用处理状态。"""

import asyncio
import json
from datetime import datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from kb_curator.core.logging import get_logger
from kb_curator.models.db_tables import KnowledgeEntryTable


log = get_logger(__name__)


def _strip_html(text: str) -> str:
    """Remove HTML markup and return clean text.

    Uses BeautifulSoup to extract visible text, then normalizes whitespace.
    If the content does not look like HTML, returns it unchanged.
    """
    if "<" not in text or ">" not in text:
        return text
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(text, "html.parser")
        # Remove script/style elements
        for tag in soup(["script", "style", "nav", "footer", "header"]):
            tag.decompose()
        clean = soup.get_text(separator="\n")
        # Collapse multiple blank lines
        lines = [ln.strip() for ln in clean.splitlines()]
        lines = [ln for ln in lines if ln]
        return "\n".join(lines)
    except Exception:
        return text


async def remove_index_data(kb_id: str, entry_id: str, before_version: int | None = None) -> None:
    """SQLite 已提交，外部索引不可用时仍由检索版本校验兜底。"""
    from kb_curator.services.vector_store import get_vector_store
    from kb_curator.services.graph_store import get_graph_store

    try:
        store = get_vector_store(kb_id)
        if before_version is None:
            await asyncio.to_thread(store.replace_entry, entry_id, [], [], [])
        else:
            await asyncio.to_thread(store.remove_older_versions, entry_id, before_version)
    except Exception as exc:
        log.warning("vector_cleanup_failed", entry_id=entry_id, error=str(exc))
    # 更新时由抽取器替换图谱，避免在新任务完成后误删新节点。
    if before_version is not None:
        return
    try:
        await get_graph_store().detach_entry(kb_id, entry_id)
    except Exception as exc:
        log.warning("graph_cleanup_failed", entry_id=entry_id, error=str(exc))


async def process_entry(session: AsyncSession, entry: KnowledgeEntryTable) -> dict:
    from kb_curator.services.knowledge_extractor import create_extractor

    version = entry.version
    summary = dict(chunks=0, entities=0, relations=0)
    status = "failed"
    try:
        extractor = create_extractor(kb_id=entry.kb_id, source_id=entry.source_id)
        result = await extractor.extract_and_store(
            text=_strip_html(entry.content), entry_id=entry.id, entry_version=version
        )
        summary = dict(
            chunks=len(result.text_chunks),
            entities=len(result.entities),
            relations=len(result.relations),
        )
        errors = result.errors
        if not errors and result.metadata.get("stored"):
            status = "processed"
        elif result.metadata.get("vectors_stored"):
            status = "partial"
    except Exception as exc:
        log.error("extraction_failed", entry_id=entry.id, error=str(exc))
        errors = [str(exc)]
    await session.refresh(entry)
    if entry.version != version:
        raise ValueError("条目已更新，请重新处理")
    meta = json.loads(entry.metadata_json or "{}") or {}
    meta.update(
        processed=status == "processed",
        processing_status=status,
        extraction_summary=summary,
        processed_at=datetime.utcnow().isoformat(),
    )
    result_update = await session.execute(
        update(KnowledgeEntryTable)
        .where(KnowledgeEntryTable.id == entry.id, KnowledgeEntryTable.version == version)
        .values(metadata_json=json.dumps(meta), updated_at=KnowledgeEntryTable.updated_at)
    )
    if not result_update.rowcount:
        raise ValueError("条目已更新，请重新处理")
    await session.commit()
    return {
        "entry_id": entry.id,
        "status": status,
        "processed": meta["processed"],
        "errors": errors,
        **summary,
    }
