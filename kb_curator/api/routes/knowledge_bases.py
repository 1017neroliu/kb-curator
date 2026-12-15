"""Knowledge base management API routes.

Provides endpoints for managing knowledge bases (logical namespaces).
Each knowledge base is identified by a kb_id and is isolated from others.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import func, select, union
from sqlalchemy.dialects.sqlite import insert

from kb_curator.api.deps import SessionDep
from kb_curator.core.logging import get_logger
from kb_curator.models.db_tables import (
    DataSourceTable,
    EntrySearchStats,
    EntryRevision,
    AnswerFeedback,
    KnowledgeBaseTable,
    ProcessingTask,
    KnowledgeEntryTable,
    ReviewTaskTable,
)

log = get_logger(__name__)
router = APIRouter(prefix="/knowledge-bases", tags=["Knowledge Bases"])


@router.get("/{kb_id}")
async def get_knowledge_base(
    kb_id: str,
    session: SessionDep,
) -> dict:
    """Get summary information about a knowledge base."""
    try:
        entry = KnowledgeEntryTable
        counts = await session.execute(
            select(
                func.count().label("total_entries"),
                func.count().filter(entry.status == "active").label("active_entries"),
                func.count().filter(entry.status == "archived").label("archived_entries"),
                func.count().filter(entry.status == "deprecated").label("deprecated_entries"),
                select(func.count())
                .select_from(DataSourceTable)
                .where(DataSourceTable.kb_id == kb_id)
                .scalar_subquery()
                .label("data_sources_count"),
                select(func.count())
                .select_from(ReviewTaskTable)
                .where(ReviewTaskTable.kb_id == kb_id, ReviewTaskTable.status == "pending")
                .scalar_subquery()
                .label("pending_reviews"),
            ).where(entry.kb_id == kb_id)
        )
        return {"kb_id": kb_id, **counts.mappings().one()}
    except Exception as e:
        log.error("get_kb_failed", error=str(e))
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.get("")
async def list_knowledge_bases(
    session: SessionDep,
) -> dict:
    """兼容尚未注册的已有知识条目及数据源。"""
    try:
        ids = union(
            select(KnowledgeBaseTable.kb_id),
            select(KnowledgeEntryTable.kb_id),
            select(DataSourceTable.kb_id),
        ).order_by("kb_id")
        return {"knowledge_bases": list(await session.scalars(ids))}
    except Exception as e:
        log.error("list_kbs_failed", error=str(e))
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.post("/{kb_id}", status_code=status.HTTP_201_CREATED)
async def create_knowledge_base(kb_id: str, session: SessionDep) -> dict:
    """注册知识库，向量目录在首次保存索引时创建。"""
    try:
        await session.execute(
            insert(KnowledgeBaseTable).values(kb_id=kb_id).on_conflict_do_nothing()
        )
        await session.commit()
        return {"kb_id": kb_id, "status": "created"}
    except Exception as e:
        log.error("create_kb_failed", error=str(e))
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.delete("/{kb_id}", status_code=status.HTTP_200_OK)
async def delete_knowledge_base(
    kb_id: str,
    session: SessionDep,
    confirm: bool = Query(False, description="Must be true to confirm deletion"),
) -> dict:
    """Delete a knowledge base and all its data.

    This is a destructive operation that removes all entries, events,
    conflicts, review tasks, and vector store data for the given kb_id.
    """
    if not confirm:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Set confirm=true to acknowledge destructive deletion",
        )

    try:
        from sqlalchemy import delete as sa_delete, select as sa_select
        from kb_curator.models.db_tables import (
            ChangeEventTable,
            ConflictTable,
            DecisionTable,
            QualityReportTable,
        )
        from kb_curator.services.vector_store import reset_vector_stores

        active = await session.scalar(
            select(ProcessingTask.id).where(
                ProcessingTask.kb_id == kb_id, ProcessingTask.status == "running"
            )
        )
        if active:
            raise HTTPException(status_code=409, detail="请等待运行中的任务完成")
        # Get review task IDs for this kb_id (needed to delete decisions)
        result = await session.execute(
            sa_select(ReviewTaskTable.id).where(ReviewTaskTable.kb_id == kb_id)
        )
        task_ids = [row[0] for row in result.all()]

        # Delete all associated data in order (respecting FK-like dependencies)
        # Decisions first (reference review tasks)
        if task_ids:
            await session.execute(
                sa_delete(DecisionTable).where(DecisionTable.review_task_id.in_(task_ids))
            )
        # Review tasks
        await session.execute(sa_delete(ReviewTaskTable).where(ReviewTaskTable.kb_id == kb_id))
        # Conflicts
        await session.execute(sa_delete(ConflictTable).where(ConflictTable.kb_id == kb_id))
        # Change events
        await session.execute(sa_delete(ChangeEventTable).where(ChangeEventTable.kb_id == kb_id))
        for model in (ProcessingTask, EntrySearchStats, EntryRevision, AnswerFeedback, KnowledgeBaseTable):
            await session.execute(sa_delete(model).where(model.kb_id == kb_id))
        # Knowledge entries
        await session.execute(
            sa_delete(KnowledgeEntryTable).where(KnowledgeEntryTable.kb_id == kb_id)
        )
        # Quality reports
        await session.execute(
            sa_delete(QualityReportTable).where(QualityReportTable.kb_id == kb_id)
        )
        # Data sources
        await session.execute(sa_delete(DataSourceTable).where(DataSourceTable.kb_id == kb_id))

        await session.commit()

        # Clean up vector store
        try:
            reset_vector_stores()
        except Exception:
            pass

        log.info("kb_deleted", kb_id=kb_id)
        return {"status": "deleted", "kb_id": kb_id}
    except HTTPException:
        raise
    except Exception as e:
        log.error("delete_kb_failed", error=str(e))
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))
