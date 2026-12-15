"""本地 SQLite 队列。每个数据库仅一个后台执行器，排队记录在重启后继续执行。"""

import asyncio
import fcntl
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from kb_curator.core.logging import get_logger
from kb_curator.models.db_tables import DataSourceTable, KnowledgeEntryTable, ProcessingTask
from kb_curator.services.db import get_engine, get_session_factory
from kb_curator.services.processing import process_entry

log = get_logger(__name__)


async def enqueue(
    session: AsyncSession,
    target: DataSourceTable | KnowledgeEntryTable,
    retry_of: str | None = None,
    *,
    commit: bool = True,
) -> ProcessingTask:
    source = isinstance(target, DataSourceTable)
    kind = "source" if source else "entry"
    key = dict(kb_id=target.kb_id, kind=kind, target_id=target.id)
    stmt = insert(ProcessingTask).values(
        **key,
        id=uuid4().hex,
        title=target.name if source else target.title,
        retry_of=retry_of,
        total=0 if source else 1,
    )
    inserted = await session.execute(stmt.on_conflict_do_nothing())
    if source and inserted.rowcount:
        target.scan_status = "scanning"
    task = (
        await session.scalars(
            select(ProcessingTask)
            .filter_by(**key)
            .where(ProcessingTask.status.in_(["queued", "running"]))
        )
    ).one()
    if commit:
        await session.commit()
    return task


async def _run(session: AsyncSession, task: ProcessingTask):
    if task.kind == "entry":
        entry = await session.get(KnowledgeEntryTable, task.target_id)
        if not entry or entry.kb_id != task.kb_id or entry.status != "active":
            task.errors = ["条目已删除或不再活跃"]
            return "failed"
        result = await process_entry(session, entry)
        task.done = 1
        task.summary = f"{result['chunks']} 个分块 · {result['entities']} 个实体 · {result['relations']} 条关系"
        if result["processed"]:
            return "completed"
        partial = result["status"] == "partial"
        task.errors = [
            "向量已保存，请检查图谱服务后重试"
            if partial
            else "抽取未完成，请检查模型和索引服务后重试"
        ]
        return "partial" if partial else "failed"

    from kb_curator.services.polling import poll_data_source, get_change_classifier

    source = await session.get(DataSourceTable, task.target_id)
    if not source or source.kb_id != task.kb_id or not source.enabled:
        task.errors = ["数据源已删除或已禁用"]
        return "failed"

    async def progress(done, total):
        task.done, task.total = done, total
        await session.commit()

    result = await poll_data_source(
        session, source, get_change_classifier(), create_entries=True, progress=progress
    )
    # 扫描异常可能导致会话回滚，重新取得任务对象状态。
    await session.refresh(task)
    task.summary = f"新增 {result.created} 条 · 更新 {result.updated} 条"
    task.errors = result.errors
    return source.scan_status


async def run_next() -> bool:
    async with get_session_factory()() as session:
        task = await session.scalar(
            select(ProcessingTask)
            .where(ProcessingTask.status == "queued")
            .order_by(ProcessingTask.created_at, ProcessingTask.id)
            .limit(1)
        )
        if not task:
            return False
        task_id = task.id
        task.status = "running"
        task.started_at = datetime.utcnow()
        entry = None
        if task.kind == "entry":
            entry = await session.get(KnowledgeEntryTable, task.target_id)
        started_version = entry.version if entry else None
        await session.commit()
        try:
            status = await _run(session, task)
        except Exception:
            log.exception("task_failed", task_id=task_id)
            await session.rollback()
            task = await session.get(ProcessingTask, task_id)
            if not task:
                return True
            status = "failed"
            task.errors = ["执行异常，请检查服务日志后重试"]
        if status == "failed" and task.kind == "source":
            await session.execute(
                update(DataSourceTable)
                .where(DataSourceTable.id == task.target_id, DataSourceTable.kb_id == task.kb_id)
                .values(scan_status="failed")
            )
        task.status = status
        task.finished_at = datetime.utcnow()
        if started_version is not None:
            # 先释放活动任务唯一键，在同一写事务内核对处理中被合并的新版请求。
            await session.flush()
            latest = await session.get(KnowledgeEntryTable, task.target_id, populate_existing=True)
            if (
                latest
                and latest.kb_id == task.kb_id
                and latest.status == "active"
                and latest.version != started_version
            ):
                task.status = "failed"
                task.errors = ["处理期间正文已更新，已自动排队处理最新版本"]
                await enqueue(session, latest, commit=False)
        await session.commit()
        return True


async def recover_interrupted():
    async with get_session_factory()() as session:
        interrupted = select(ProcessingTask.target_id).where(
            ProcessingTask.kind == "source", ProcessingTask.status == "running"
        )
        await session.execute(
            update(DataSourceTable)
            .where(DataSourceTable.id.in_(interrupted))
            .values(scan_status="failed")
        )
        await session.execute(
            update(ProcessingTask)
            .where(ProcessingTask.status == "running")
            .values(
                status="failed", errors=["服务中断，请重新提交任务"], finished_at=datetime.utcnow()
            )
        )
        await session.commit()


async def run_worker():
    db = get_engine().url.database
    while True:
        try:
            lock_file = (
                Path(db + ".tasks.lock").open("a") if db and db != ":memory:" else nullcontext()
            )
            with lock_file as lock:
                if lock:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        await asyncio.sleep(3)
                        continue
                await recover_interrupted()
                while True:
                    if not await run_next():
                        await asyncio.sleep(2)
        except Exception:
            log.exception("task_worker_error")
            await asyncio.sleep(5)
