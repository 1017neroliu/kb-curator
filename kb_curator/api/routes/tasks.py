"""知识库处理任务与重试记录。"""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from kb_curator.api.deps import SessionDep
from kb_curator.models.db_tables import DataSourceTable, KnowledgeEntryTable, ProcessingTask
from kb_curator.services.tasks import enqueue

router = APIRouter(prefix="/knowledge-bases/{kb_id}/tasks", tags=["Processing Tasks"])
State = Literal["queued", "running", "completed", "partial", "failed"]


class TaskCreate(BaseModel):
    kind: Literal["entry", "source"]
    target_id: str


class TaskRead(TaskCreate):
    model_config = ConfigDict(from_attributes=True)
    id: str
    title: str
    status: State
    done: int
    total: int
    summary: str
    errors: list[str]
    retry_of: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


@router.get("", response_model=list[TaskRead])
async def list_tasks(
    kb_id: str,
    session: SessionDep,
    response: Response,
    status: State | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    stmt = select(ProcessingTask).where(ProcessingTask.kb_id == kb_id)
    if status:
        stmt = stmt.where(ProcessingTask.status == status)
    response.headers["X-Total-Count"] = str(
        await session.scalar(stmt.with_only_columns(func.count()))
    )
    return list(
        await session.scalars(
            stmt.order_by(ProcessingTask.created_at.desc(), ProcessingTask.id.desc())
            .offset(offset)
            .limit(limit)
        )
    )


async def _submit(session, kb_id, body, retry_of=None):
    model = DataSourceTable if body.kind == "source" else KnowledgeEntryTable
    target = await session.get(model, body.target_id)
    if not target or target.kb_id != kb_id:
        raise HTTPException(404, "未找到处理对象")
    if (body.kind == "source" and not target.enabled) or (
        body.kind == "entry" and target.status != "active"
    ):
        raise HTTPException(409, "请先启用数据源或恢复条目")
    return await enqueue(session, target, retry_of)


@router.post("", response_model=TaskRead, status_code=202)
async def create_task(kb_id: str, body: TaskCreate, session: SessionDep):
    return await _submit(session, kb_id, body)


@router.post("/{task_id}/retry", response_model=TaskRead, status_code=202)
async def retry_task(kb_id: str, task_id: str, session: SessionDep):
    task = await get_task(kb_id, task_id, session)
    if task.status not in ("failed", "partial"):
        raise HTTPException(409, "仅失败或部分失败的任务可重试")
    return await _submit(session, kb_id, task, task_id)


@router.get("/summary", response_model=dict[str, int])
async def task_summary(kb_id: str, session: SessionDep):
    rows = await session.execute(
        select(ProcessingTask.status, func.count())
        .where(ProcessingTask.kb_id == kb_id)
        .group_by(ProcessingTask.status)
    )
    return dict(rows.all())


@router.post("/sources", response_model=list[TaskRead], status_code=202)
async def scan_enabled(kb_id: str, session: SessionDep):
    targets = list(
        await session.scalars(
            select(DataSourceTable).where(
                DataSourceTable.kb_id == kb_id, DataSourceTable.enabled.is_(True)
            )
        )
    )
    tasks = [await enqueue(session, target, commit=False) for target in targets]
    await session.commit()
    return tasks


@router.get("/{task_id}", response_model=TaskRead)
async def get_task(kb_id: str, task_id: str, session: SessionDep):
    task = await session.get(ProcessingTask, task_id)
    if not task or task.kb_id != kb_id:
        raise HTTPException(404, "任务不存在")
    return task
