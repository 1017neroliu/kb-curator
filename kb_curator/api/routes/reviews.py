"""Review task and decision API routes."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Response, Depends, HTTPException, Query, status
from sqlalchemy import update, select
from sqlalchemy.exc import IntegrityError
from kb_curator.models.db_tables import AnswerFeedback, ReviewTaskTable
from kb_curator.services.processing import remove_index_data
from kb_curator.services.tasks import enqueue
from kb_curator.services.crud import get_conflict, get_entry, update_entry, create_entry

from kb_curator.api.deps import SessionDep
from kb_curator.core.logging import get_logger
from kb_curator.models.schemas import (
    DecisionRead,
    DecisionRequest,
    ReviewTaskRead,
    ReviewTaskStatus,
    ReviewTaskType,
)
from pydantic import BaseModel

from kb_curator.services.crud import (
    PageInfo,
    create_decision,
    create_review_task,
    get_review_task,
    list_decisions_for_task,
    list_review_tasks,
    update_review_task,
)


class ReviewTaskUpdate(BaseModel):
    """Request body for updating a review task."""

    task_status: ReviewTaskStatus | None = None
    assigned_to: str | None = None


log = get_logger(__name__)
router = APIRouter(prefix="/knowledge-bases/{kb_id}/reviews", tags=["Reviews"])


# ============================================================
# ReviewTask CRUD
# ============================================================


@router.get("", response_model=list[ReviewTaskRead])
async def list_reviews(
    kb_id: str,
    response: Response,
    session: SessionDep,
    task_status: ReviewTaskStatus | None = Query(None, alias="status"),
    task_type: ReviewTaskType | None = Query(None, alias="type"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[ReviewTaskRead]:
    """List review tasks for a knowledge base, optionally filtered by status and type."""
    page = PageInfo()
    tasks = await list_review_tasks(
        session=session,
        kb_id=kb_id,
        status=task_status.value if task_status else None,
        limit=limit,
        offset=offset,
        page=page,
        task_type=task_type.value if task_type else None,
    )
    response.headers["X-Total-Count"] = str(page.total)
    return [_task_to_read(t) for t in tasks]


@router.get("/{task_id}", response_model=ReviewTaskRead)
async def get_review(
    kb_id: str,
    task_id: str,
    session: SessionDep,
) -> ReviewTaskRead:
    """Get a specific review task."""
    task = await get_review_task(session, task_id)
    if not task or task.kb_id != kb_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review task not found")
    return _task_to_read(task)


@router.post("", response_model=ReviewTaskRead, status_code=status.HTTP_201_CREATED)
async def create_review(
    kb_id: str,
    conflict_id: str | None = None,
    task_type: ReviewTaskType = ReviewTaskType.CONFLICT_RESOLUTION,
    title: str = "",
    description: str = "",
    assigned_to: str | None = None,
    session: SessionDep = None,
) -> ReviewTaskRead:
    """Create a new review task."""
    from kb_curator.core.config import get_settings

    s = get_settings()
    auto_resolve_at = datetime.utcnow() + timedelta(hours=s.schedule.review_timeout_hours)

    table = await create_review_task(
        session,
        kb_id=kb_id,
        conflict_id=conflict_id,
        task_type=task_type.value,
        title=title,
        description=description,
        assigned_to=assigned_to,
        auto_resolve_at=auto_resolve_at,
    )
    return _task_to_read(table)


@router.patch("/{task_id}", response_model=ReviewTaskRead)
async def update_review(
    kb_id: str,
    task_id: str,
    body: ReviewTaskUpdate,
    session: SessionDep = None,
) -> ReviewTaskRead:
    """Update a review task (status, assignment)."""
    task = await get_review_task(session, task_id)
    if not task or task.kb_id != kb_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review task not found")

    if (
        task.status in ("resolved", "expired")
        and body.task_status
        and body.task_status.value != task.status
    ):
        raise HTTPException(409, "已结束的审核不可重新打开")
    updates: dict = {}
    if body.task_status is not None:
        updates["status"] = body.task_status.value
        if body.task_status == ReviewTaskStatus.RESOLVED:
            updates["resolved_at"] = datetime.utcnow()
    if body.assigned_to is not None:
        updates["assigned_to"] = body.assigned_to

    if not updates:
        return _task_to_read(task)

    updated = await update_review_task(session, task_id, **updates)
    if not updated:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to update review task"
        )
    return _task_to_read(updated)


# ============================================================
# Decision Submission
# ============================================================


@router.post(
    "/{task_id}/decisions",
    response_model=DecisionRead,
    status_code=status.HTTP_201_CREATED,
)
async def submit_decision(
    kb_id: str,
    task_id: str,
    body: DecisionRequest,
    decided_by: str = Query(..., description="Username or ID of the decision maker"),
    session: SessionDep = None,
) -> DecisionRead:
    """Submit a decision for a review task.

    This also transitions the review task to 'resolved' status.
    """
    task = await get_review_task(session, task_id)
    if not task or task.kb_id != kb_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review task not found")

    if task.status in (ReviewTaskStatus.RESOLVED.value, ReviewTaskStatus.EXPIRED.value):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Review task is already {task.status}",
        )

    kind = body.decision_type.value
    if kind == "merge" and not (body.merge_content or "").strip():
        raise HTTPException(422, "请填写合并内容")
    if not decided_by.strip() or not body.rationale.strip():
        raise HTTPException(422, "请填写决策人和理由")
    claimed = await session.execute(
        update(ReviewTaskTable)
        .where(
            ReviewTaskTable.id == task_id,
            ReviewTaskTable.kb_id == kb_id,
            ReviewTaskTable.status.in_(["pending", "in_progress"]),
        )
        .values(status="resolved", resolved_at=datetime.utcnow())
    )
    if not claimed.rowcount:
        raise HTTPException(409, "审核已完成")
    conflict = await get_conflict(session, task.conflict_id) if task.conflict_id else None
    if conflict and conflict.kb_id != kb_id:
        raise HTTPException(404, "未找到关联冲突")
    feedback = await session.scalar(
        select(AnswerFeedback).where(
            AnswerFeedback.kb_id == kb_id, AnswerFeedback.review_id == task_id
        )
    )
    target = None
    try:
        if conflict and conflict.existing_entry_id and kind in ("accept_new", "merge", "archive"):
            entry = await get_entry(session, conflict.existing_entry_id)
            if not entry or entry.kb_id != kb_id:
                raise HTTPException(409, "原条目已不存在")
            if entry.content != conflict.existing_content:
                raise HTTPException(409, "原文已变化，请重新核对冲突")
            if kind == "archive":
                await update_entry(session, entry.id, status="archived", commit=False)
            else:
                content = body.merge_content if kind == "merge" else conflict.new_content
                if not content.strip():
                    raise HTTPException(422, "正文不能为空")
                target = await update_entry(
                    session,
                    entry.id,
                    content=content,
                    reason="审核合并" if kind == "merge" else "审核采纳",
                    commit=False,
                )
        elif feedback and feedback.candidate and kind in ("accept_new", "merge"):
            target = await create_entry(
                session,
                kb_id=kb_id,
                title=feedback.question[:512],
                content=body.merge_content if kind == "merge" else feedback.answer,
                source_id="qa",
                metadata={"review_id": task_id},
                tags=["问答"],
                commit=False,
            )
        if target and target.status == "active":
            await enqueue(session, target, commit=False)
        table = await create_decision(
            session,
            review_task_id=task_id,
            decision_type=kind,
            rationale=body.rationale,
            decided_by=decided_by,
            merge_content=body.merge_content if kind == "merge" else None,
            commit=False,
        )
        await session.commit()
        if target and conflict:
            await remove_index_data(kb_id, target.id, target.version)
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "知识版本已变化，请刷新后重试")
    return _decision_to_read(table)


@router.get("/{task_id}/decisions", response_model=list[DecisionRead])
async def list_decisions(
    kb_id: str,
    task_id: str,
    session: SessionDep,
) -> list[DecisionRead]:
    """List all decisions for a review task."""
    task = await get_review_task(session, task_id)
    if not task or task.kb_id != kb_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Review task not found")

    decisions = await list_decisions_for_task(session, task_id)
    return [_decision_to_read(d) for d in decisions]


# ============================================================
# Conversion helpers
# ============================================================


def _task_to_read(table) -> ReviewTaskRead:
    """Convert ReviewTaskTable to ReviewTaskRead."""
    return ReviewTaskRead(
        id=table.id,
        kb_id=table.kb_id,
        conflict_id=table.conflict_id,
        task_type=ReviewTaskType(table.task_type),
        title=table.title,
        description=table.description,
        status=ReviewTaskStatus(table.status),
        assigned_to=table.assigned_to,
        auto_resolve_at=table.auto_resolve_at,
        created_at=table.created_at,
        resolved_at=table.resolved_at,
    )


def _decision_to_read(table) -> DecisionRead:
    """Convert DecisionTable to DecisionRead."""
    from kb_curator.models.schemas import DecisionType

    return DecisionRead(
        id=table.id,
        review_task_id=table.review_task_id,
        decision_type=DecisionType(table.decision_type),
        rationale=table.rationale,
        decided_by=table.decided_by,
        merge_content=table.merge_content,
        decided_at=table.decided_at,
    )


@router.get("/{task_id}/context")
async def review_context(kb_id: str, task_id: str, session: SessionDep):
    task = await get_review_task(session, task_id)
    if not task or task.kb_id != kb_id:
        raise HTTPException(404, "审核任务不存在")
    if task.conflict_id:
        conflict = await get_conflict(session, task.conflict_id)
        if conflict and conflict.kb_id == kb_id:
            return dict(
                kind="conflict",
                old=conflict.existing_content,
                new=conflict.new_content,
                entry_id=conflict.existing_entry_id,
                summary=conflict.summary,
                severity=conflict.severity,
            )
    row = await session.scalar(
        select(AnswerFeedback).where(
            AnswerFeedback.kb_id == kb_id, AnswerFeedback.review_id == task_id
        )
    )
    if row:
        return dict(
            kind="candidate" if row.candidate else "feedback",
            old="",
            new=row.answer,
            summary=row.question,
        )
    return dict(kind="record")
