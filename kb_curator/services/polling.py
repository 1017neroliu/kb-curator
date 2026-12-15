"""Document source polling service with APScheduler integration."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from weakref import WeakValueDictionary

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kb_curator.adapters.base import BaseDocumentSource, DocumentChange
from kb_curator.adapters.confluence_adapter import ConfluenceAdapter
from kb_curator.adapters.file_adapter import FileAdapter
from kb_curator.adapters.jira_adapter import JiraAdapter
from kb_curator.adapters.webpage_adapter import WebpageAdapter
from kb_curator.adapters.wiki_adapter import WikiAdapter
from kb_curator.core.config import get_settings
from kb_curator.core.logging import get_logger
from kb_curator.models.db_tables import KnowledgeEntryTable
from kb_curator.models.schemas import ChangeType
from kb_curator.services.change_classifier import get_change_classifier
from kb_curator.services.crud import (
    create_change_event,
    create_entry,
    get_data_source,
    get_entry,
    list_data_sources,
    update_data_source,
    update_entry,
)
from kb_curator.services.db import get_session_factory
from kb_curator.services.processing import process_entry

log = get_logger(__name__)


def create_adapter(
    source_type: str,
    source_id: str,
    kb_id: str,
    connection_config: dict[str, Any],
) -> BaseDocumentSource:
    """Factory function to create document source adapters.

    Args:
        source_type: Type of source (file, wiki, confluence, etc.)
        source_id: Unique ID of the source.
        kb_id: Knowledge base ID.
        connection_config: Source-specific configuration.

    Returns:
        Appropriate adapter instance.
    """
    if source_type == "file":
        return FileAdapter(source_id, kb_id, connection_config)
    elif source_type == "wiki":
        return WikiAdapter(source_id, kb_id, connection_config)
    elif source_type == "confluence":
        return ConfluenceAdapter(source_id, kb_id, connection_config)
    elif source_type == "jira":
        return JiraAdapter(source_id, kb_id, connection_config)
    elif source_type == "webpage":
        return WebpageAdapter(source_id, kb_id, connection_config)
    else:
        raise ValueError(f"Unsupported source type: {source_type}")


@dataclass
class PollResult:
    changes: list[DocumentChange] = field(default_factory=list)
    created: int = 0
    updated: int = 0
    errors: list[str] = field(default_factory=list)


async def _known_documents(session: AsyncSession, kb_id: str, source_id: str):
    """只读取同步所需字段。历史重复条目优先选最近创建的记录。"""
    model = KnowledgeEntryTable
    rows = await session.execute(
        select(model.id, model.title, model.metadata_json)
        .where(model.kb_id == kb_id, model.source_id == source_id)
        .order_by(model.created_at.desc(), model.id.desc())
    )
    ids, hashes, retry = {}, {}, set()
    for row in rows:
        try:
            meta = json.loads(row.metadata_json or "{}")
        except (ValueError, TypeError):
            continue
        if not isinstance(meta, dict):
            continue
        doc = meta.get("document_id") or row.title
        fingerprint = meta.get("fingerprint_after")
        if not doc or doc in ids or not fingerprint:
            continue
        ids[doc] = row.id
        hashes[doc] = fingerprint
        if meta.get("processing_status") in ("pending", "failed", "partial"):
            retry.add(doc)
    return ids, hashes, retry


_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


@asynccontextmanager
async def _source_lock(kb_id: str, source_id: str):
    # API 和调度进程共享同一把锁。等待期间不阻塞事件循环。
    directory = get_settings().data_dir / "poll-locks"
    directory.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(json.dumps([kb_id, source_id]).encode()).hexdigest()
    with (directory / key).open("a") as handle:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(0.25)
        yield


async def poll_data_source(
    session: AsyncSession,
    source: Any,
    classifier: Any | None = None,
    create_entries: bool = False,
    *,
    progress=None,
) -> PollResult:
    """按来源文档更新条目，抽取失败的条目下次直接重试。"""
    lock = _locks.setdefault(source.id, asyncio.Lock())
    async with lock, _source_lock(source.kb_id, source.id):
        await session.refresh(source)
        return await _poll(session, source, classifier, create_entries, progress)


async def _poll(session, source, classifier, create_entries, progress) -> PollResult:
    source_id, kb_id = source.id, source.kb_id
    started = datetime.utcnow()
    result = PollResult()
    adapter = None
    try:
        config = (
            json.loads(source.connection_config)
            if isinstance(source.connection_config, str)
            else source.connection_config
        )
        adapter = create_adapter(source.source_type, source_id, kb_id, config)
        if not await adapter.health_check():
            raise RuntimeError("数据源健康检查失败")
        ids, hashes, retry = await _known_documents(session, kb_id, source_id)
        result.changes = await adapter.poll(since=source.last_polled_at, known_documents=hashes)
        result.errors.extend(adapter.poll_errors)
        for change in result.changes:
            doc = change.document_id
            if change.fingerprint_after and hashes.get(doc) == change.fingerprint_after:
                continue
            entry = await get_entry(session, ids[doc]) if doc in ids else None
            if entry is not None:
                change.content_before = entry.content
            if classifier:
                try:
                    classification = await classifier.classify(
                        title=change.title,
                        content_before=change.content_before,
                        content_after=change.content_after or "",
                    )
                    change.change_type = classification.change_type
                except Exception as exc:
                    log.warning("classification_failed", error=str(exc))
            kind = (
                change.change_type.value
                if isinstance(change.change_type, ChangeType)
                else change.change_type
            )
            await create_change_event(
                session,
                kb_id=kb_id,
                source_id=source_id,
                change_type=kind,
                title=change.title,
                content_before=change.content_before,
                content_after=change.content_after,
                fingerprint_before=change.fingerprint_before,
                fingerprint_after=change.fingerprint_after,
                metadata=change.metadata,
            )
            if not create_entries or not change.content_after:
                continue
            change.fingerprint_after = (
                change.fingerprint_after or await adapter.compute_content_hash(change.content_after)
            )
            meta = (json.loads(entry.metadata_json or "{}") or {}) if entry else {}
            meta.update(
                document_id=doc,
                fingerprint_after=change.fingerprint_after,
                change_type=kind,
                processed=False,
                processing_status="pending",
                extraction_summary={},
            )
            meta.pop("processed_at", None)
            fields = dict(
                title=change.title,
                content=change.content_after,
                source_url=change.source_url,
                metadata=meta,
            )
            if entry:
                await update_entry(session, entry.id, reason="数据源同步", **fields)
                result.updated += 1
            else:
                entry = await create_entry(
                    session, kb_id=kb_id, source_id=source_id, tags=["polled"], **fields
                )
                result.created += 1
            ids[doc] = entry.id
            hashes[doc] = change.fingerprint_after
            retry.add(doc)

        if create_entries:
            if progress:
                await progress(0, len(retry))
            for done, doc in enumerate(sorted(retry), 1):
                entry = await get_entry(session, ids[doc])
                if entry and entry.status == "active":
                    summary = await process_entry(session, entry)
                    if not summary["processed"]:
                        result.errors.append(f"条目 {entry.id} 处理未完成")

                if progress:
                    await progress(done, len(retry))

        # 使用本次扫描结果生成指纹，避免重新下载整批文档。
        fingerprint = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()[:32]
        status = "partial" if result.errors else "completed"
        if adapter.poll_errors and not result.changes:
            status = "failed"
        checkpoint = (
            {}
            if adapter.poll_errors
            else dict(last_polled_at=started, last_fingerprint=fingerprint)
        )
        await update_data_source(session, source_id, scan_status=status, **checkpoint)
    except Exception as exc:
        await session.rollback()
        log.error("poll_data_source_failed", source_id=source_id, error=str(exc))
        await update_data_source(session, source_id, scan_status="failed")
        result.errors.append(f"数据源 {source_id} 扫描失败")
    finally:
        if adapter is not None and hasattr(adapter, "close"):
            try:
                await adapter.close()
            except Exception as exc:
                log.warning("adapter_close_failed", source_id=source_id, error=str(exc))
    return result


async def poll_enabled_sources(session: AsyncSession, kb_id: str | None = None) -> dict[str, Any]:
    sources = await list_data_sources(session, kb_id=kb_id, enabled_only=True)
    source_ids = [s.id for s in sources]
    stats = dict(
        total_sources=len(sources),
        polled_sources=0,
        total_changes=0,
        entries_created=0,
        entries_updated=0,
        errors=[],
    )
    classifier = get_change_classifier()
    for source_id in source_ids:
        source = await get_data_source(session, source_id)
        if not source or not source.enabled:
            continue
        result = await poll_data_source(session, source, classifier, create_entries=True)
        stats["polled_sources"] += 1
        stats["total_changes"] += len(result.changes)
        stats["entries_created"] += result.created
        stats["entries_updated"] += result.updated
        stats["errors"].extend(result.errors)
    return stats


async def poll_all_sources() -> dict[str, Any]:
    async with get_session_factory()() as session:
        return await poll_enabled_sources(session)


async def poll_kb_sources(kb_id: str) -> list[DocumentChange]:
    changes = []
    async with get_session_factory()() as session:
        sources = await list_data_sources(session, kb_id=kb_id, enabled_only=True)
        for source in sources:
            result = await poll_data_source(
                session, source, get_change_classifier(), create_entries=True
            )
            changes.extend(result.changes)
    return changes
