"""运营趋势与问答反馈。"""

from datetime import datetime, timedelta
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.dialects.sqlite import insert

from kb_curator.api.deps import SessionDep
from kb_curator.models.db_tables import (
    AnswerFeedback,
    ChangeEventTable,
    DataSourceTable,
    KnowledgeEntryTable,
    QualityReportTable,
    ReviewTaskTable,
)

router = APIRouter(prefix="/knowledge-bases/{kb_id}", tags=["Operations"])


@router.get("/trends")
async def trends(kb_id: str, session: SessionDep, days: int = Query(7, ge=1, le=90)):
    start = datetime.utcnow().date() - timedelta(days=days - 1)
    series = {
        (start + timedelta(days=i)).isoformat(): dict(created=0, changes=0, score=None)
        for i in range(days)
    }
    for model, field, key in [
        (KnowledgeEntryTable, KnowledgeEntryTable.created_at, "created"),
        (ChangeEventTable, ChangeEventTable.detected_at, "changes"),
        (QualityReportTable, QualityReportTable.inspected_at, "score"),
    ]:
        day = func.date(field)
        agg = func.avg(model.score) if key == "score" else func.count()
        for date, value in await session.execute(
            select(day, agg).where(model.kb_id == kb_id, field >= start).group_by(day)
        ):
            if date in series:
                series[date][key] = round(value * 100, 1) if key == "score" else value
    src = DataSourceTable
    sources = (
        (
            await session.execute(
                select(src.id, src.name, src.enabled, src.scan_status, src.last_polled_at)
                .where(src.kb_id == kb_id)
                .order_by(src.last_polled_at.desc())
            )
        )
        .mappings()
        .all()
    )
    ratings = await session.execute(
        select(AnswerFeedback.rating, func.count())
        .where(
            AnswerFeedback.kb_id == kb_id,
            AnswerFeedback.created_at >= start,
            AnswerFeedback.rating.is_not(None),
        )
        .group_by(AnswerFeedback.rating)
    )
    return dict(
        series=[dict(date=date, **row) for date, row in series.items()],
        sources=sources,
        ratings=dict(ratings.all()),
    )


class Feedback(BaseModel):
    message_id: str = Field(min_length=1, max_length=64)
    question: str = Field(min_length=1, max_length=16000)
    answer: str = Field(min_length=1, max_length=100000)
    action: Literal["helpful", "incorrect", "submit"]
    note: str = Field("", max_length=2000)


@router.post("/feedback")
async def feedback(kb_id: str, body: Feedback, session: SessionDep):
    if not body.question.strip() or not body.answer.strip():
        raise HTTPException(422, "问题和回答不能为空")
    model = AnswerFeedback
    await session.execute(
        insert(model)
        .values(kb_id=kb_id, message_id=body.message_id, question=body.question, answer=body.answer)
        .on_conflict_do_nothing()
    )
    row = await session.get(model, (kb_id, body.message_id))
    if (row.question, row.answer) != (body.question, body.answer):
        raise HTTPException(409, "反馈对应的回答已经变化")
    if row.review_id and body.action != ("submit" if row.candidate else "incorrect"):
        raise HTTPException(409, "该回答已送审，请在审核任务中处理")
    if body.action != "submit":
        row.rating = body.action
        row.note = body.note
    if body.action in ("submit", "incorrect") and not row.review_id:
        row.candidate = body.action == "submit"
        row.review_id = uuid4().hex
        title = "问答入库" if row.candidate else "回答纠错"
        session.add(
            ReviewTaskTable(
                id=row.review_id,
                kb_id=kb_id,
                task_type="quality_action",
                title=f"{title} · {row.question[:80]}",
                description=f'问题　{row.question}\n\n回答　{row.answer}\n\n反馈　{body.note or "无"}',
            )
        )
    await session.commit()
    return dict(review_id=row.review_id, rating=row.rating)
