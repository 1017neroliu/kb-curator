"""Knowledge entry CRUD and semantic search API routes."""

from __future__ import annotations

import json
import os
from typing import Annotated, Literal
from datetime import datetime
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from kb_curator.models.db_tables import EntryRevision, KnowledgeEntryTable
from kb_curator.services.tasks import enqueue
from uuid import uuid4

from fastapi import (
    APIRouter,
    Response,
    Depends,
    HTTPException,
    Query,
    UploadFile,
    File,
    Form,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from kb_curator.api.deps import SessionDep
from kb_curator.core.logging import get_logger
from kb_curator.models.schemas import (
    EntryStatus,
    KnowledgeEntryCreate,
    KnowledgeEntryRead,
    KnowledgeEntryUpdate,
    SearchRequest,
    SearchResult,
)
from kb_curator.services.processing import process_entry, remove_index_data
from kb_curator.services.crud import (
    PageInfo,
    count_entries,
    create_entry,
    delete_entry,
    get_entry,
    list_entries,
    update_entry,
)

log = get_logger(__name__)
router = APIRouter(prefix="/knowledge-bases/{kb_id}/entries", tags=["Knowledge Entries"])


# ============================================================
# Knowledge Entry CRUD
# ============================================================


@router.post("", response_model=KnowledgeEntryRead, status_code=status.HTTP_201_CREATED)
async def create_knowledge_entry(
    kb_id: str,
    body: KnowledgeEntryCreate,
    session: SessionDep,
) -> KnowledgeEntryRead:
    """Create a new knowledge entry."""
    if body.kb_id != kb_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="kb_id mismatch",
        )
    try:
        table = await create_entry(session, **body.model_dump())
        return _table_to_read(table)
    except Exception as e:
        log.error("create_entry_failed", error=str(e))
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@router.get("", response_model=list[KnowledgeEntryRead])
async def list_knowledge_entries(
    kb_id: str,
    response: Response,
    session: SessionDep,
    entry_status: EntryStatus | None = Query(None, alias="status"),
    keyword: str | None = None,
    source_id: str | None = None,
    processing: Literal["processed", "pending", "failed", "partial"] | None = None,
    updated_from: datetime | None = None,
    updated_to: datetime | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[KnowledgeEntryRead]:
    """List knowledge entries for a knowledge base."""
    page = PageInfo()
    entries = await list_entries(
        session=session,
        kb_id=kb_id,
        status=entry_status.value if entry_status else None,
        limit=limit,
        offset=offset,
        page=page,
        keyword=keyword,
        source_id=source_id,
        processing=processing,
        updated_from=updated_from,
        updated_to=updated_to,
    )
    response.headers["X-Total-Count"] = str(page.total)
    return [_table_to_read(e) for e in entries]


# ============================================================
# Fixed-path endpoints (MUST be before /{entry_id} routes)
# ============================================================


@router.get("/count")
async def count_knowledge_entries(
    kb_id: str,
    session: SessionDep,
    entry_status: EntryStatus | None = Query(None, alias="status"),
) -> dict:
    """Count knowledge entries for a knowledge base."""
    total = await count_entries(
        session=session,
        kb_id=kb_id,
        status=entry_status.value if entry_status else None,
    )
    return {"kb_id": kb_id, "count": total}


ALLOWED_EXTENSIONS = {".txt", ".md", ".json", ".yaml", ".yml", ".csv", ".html", ".xml", ".rst"}


@router.post("/upload", status_code=status.HTTP_201_CREATED)
async def upload_document(
    kb_id: str,
    session: SessionDep,
    file: UploadFile = File(...),
    source_id: str = Form("upload"),
    auto_process: bool = Form(True),
) -> dict:
    """Upload a document file, create a knowledge entry, and optionally process it.

    Supported file types: .txt, .md, .json, .yaml, .yml, .csv, .html, .xml, .rst
    """
    # Validate file extension
    filename = file.filename or "unknown.txt"
    _, ext = os.path.splitext(filename)
    if ext.lower() not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type: {ext}. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
        )

    # Read file content
    try:
        content_bytes = await file.read()
        content = content_bytes.decode("utf-8", errors="replace")
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to read file: {str(e)}",
        )

    if not content.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File is empty",
        )

    # Create knowledge entry
    title = os.path.splitext(filename)[0]
    entry_id = uuid4().hex
    try:
        entry = await create_entry(
            session,
            id=entry_id,
            kb_id=kb_id,
            title=title,
            content=content,
            source_id=source_id,
            source_url=f"upload://{filename}",
            tags=["uploaded"],
            metadata={"original_filename": filename, "file_extension": ext},
        )
    except Exception as e:
        log.error("upload_create_entry_failed", error=str(e))
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))

    result_summary = {
        "entry_id": entry.id,
        "title": title,
        "filename": filename,
        "content_length": len(content),
        "processed": False,
        "chunks": 0,
        "entities": 0,
        "relations": 0,
    }

    # Auto-process if requested
    if auto_process:
        try:
            result_summary.update(await process_entry(session, entry))
        except Exception as e:
            log.error("upload_process_failed", entry_id=entry.id, error=str(e))
            result_summary["processing_error"] = str(e)

    return result_summary


@router.post("/search", response_model=list[SearchResult])
async def search_entries(
    kb_id: str,
    body: SearchRequest,
    session: SessionDep,
) -> list[SearchResult]:
    """Semantic search across knowledge entries.

    Uses the FAISS vector store to find the most similar entries to the query.
    """
    try:
        from kb_curator.services.embedding_service import get_embedding_service
        from kb_curator.services.vector_store import get_vector_store

        embedding_svc = get_embedding_service()
        query_embedding = await embedding_svc.embed(body.query)

        vector_store = get_vector_store(kb_id)
        from kb_curator.services.retrieval import record_search, retrieve

        rows = await retrieve(
            session, vector_store, kb_id, query_embedding, body.top_k, body.filters
        )
        results = [
            SearchResult(
                entry_id=r["metadata"]["entry_id"],
                content=r["metadata"]["content"],
                score=r.get("score", 0.0),
                metadata=r["metadata"],
            )
            for r in rows
        ]
        try:
            await record_search(session, kb_id, {r.entry_id for r in results})
        except Exception as e:
            await session.rollback()
            log.warning("search_stats_update_failed", error=str(e))

        return results
    except Exception as e:
        log.error("search_failed", error=str(e))
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


# ============================================================
# Dynamic path endpoints (after fixed paths)
# ============================================================


@router.get("/{entry_id}", response_model=KnowledgeEntryRead)
async def get_knowledge_entry(
    kb_id: str,
    entry_id: str,
    session: SessionDep,
) -> KnowledgeEntryRead:
    """Get a specific knowledge entry."""
    entry = await get_entry(session, entry_id)
    if not entry or entry.kb_id != kb_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entry not found")
    return _table_to_read(entry)


@router.patch("/{entry_id}", response_model=KnowledgeEntryRead)
async def update_knowledge_entry(
    kb_id: str,
    entry_id: str,
    body: KnowledgeEntryUpdate,
    session: SessionDep,
) -> KnowledgeEntryRead:
    """Update a knowledge entry."""
    entry = await get_entry(session, entry_id)
    if not entry or entry.kb_id != kb_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entry not found")

    update_data = body.model_dump(exclude_unset=True)
    if "metadata" in update_data and update_data["metadata"] is None:
        update_data["metadata"] = {}
    if any(key in update_data and update_data[key] is None for key in ("status", "tags")):
        raise HTTPException(422, "状态及标签不能为 null")
    expected = update_data.pop("expected_version", None)
    if expected is not None and expected != entry.version:
        raise HTTPException(409, "条目已更新，请刷新后重新编辑")
    if any(
        not str(update_data.get(key) or "").strip()
        for key in ("title", "content")
        if key in update_data
    ):
        raise HTTPException(422, "标题与正文不能为空")
    if not update_data:
        return _table_to_read(entry)
    try:
        old_version = entry.version
        updated = await update_entry(session, entry_id, commit=False, **update_data)
        if updated and updated.version != old_version and updated.status == "active":
            await enqueue(session, updated, commit=False)
        await session.commit()
        if updated and updated.version != old_version:
            await remove_index_data(kb_id, entry_id, updated.version)
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "版本冲突，请刷新后重试")
    if not updated:
        raise HTTPException(404, "条目不存在")
    return _table_to_read(updated)


@router.delete("/{entry_id}", status_code=status.HTTP_200_OK)
async def delete_knowledge_entry(
    kb_id: str,
    entry_id: str,
    session: SessionDep,
) -> dict:
    """Delete a knowledge entry."""
    entry = await get_entry(session, entry_id)
    if not entry or entry.kb_id != kb_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entry not found")
    await delete_entry(session, entry_id)
    await remove_index_data(kb_id, entry_id)
    return {"status": "deleted", "entry_id": entry_id}


@router.post("/{entry_id}/process")
async def process_knowledge_entry(
    kb_id: str,
    entry_id: str,
    session: SessionDep,
) -> dict:
    """Process a knowledge entry: extract chunks, embeddings, entities, and relations.

    This triggers the full knowledge extraction pipeline for an existing entry,
    storing results in FAISS (vector store) and Neo4j (knowledge graph).
    """
    entry = await get_entry(session, entry_id)
    if not entry or entry.kb_id != kb_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entry not found")

    try:
        return await process_entry(session, entry)
    except Exception as e:
        log.error("process_entry_failed", entry_id=entry_id, error=str(e))
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


# ============================================================
# Conversion helper
# ============================================================


def _table_to_read(table) -> KnowledgeEntryRead:
    """Convert KnowledgeEntryTable to KnowledgeEntryRead."""
    tags = table.tags
    if isinstance(tags, str):
        tags = json.loads(tags)
    metadata = table.metadata_json
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    return KnowledgeEntryRead(
        id=table.id,
        kb_id=table.kb_id,
        title=table.title,
        content=table.content,
        source_id=table.source_id,
        source_url=table.source_url,
        version=table.version,
        status=EntryStatus(table.status),
        tags=tags,
        created_at=table.created_at,
        updated_at=table.updated_at,
        expires_at=table.expires_at,
        metadata=metadata,
    )


class BatchRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=200)
    action: Literal["archive", "activate", "process"]


@router.post("/batch")
async def batch_entries(kb_id: str, body: BatchRequest, session: SessionDep):
    ids = set(body.ids)
    entries = list(
        await session.scalars(
            select(KnowledgeEntryTable).where(
                KnowledgeEntryTable.kb_id == kb_id, KnowledgeEntryTable.id.in_(ids)
            )
        )
    )
    if len(entries) != len(ids):
        raise HTTPException(404, "所选条目已变化，请刷新后重试")
    if body.action == "process" and any(e.status != "active" for e in entries):
        raise HTTPException(409, "仅可处理活跃条目")
    for entry in entries:
        if body.action == "process":
            await enqueue(session, entry, commit=False)
        else:
            await update_entry(
                session,
                entry.id,
                status="active" if body.action == "activate" else "archived",
                commit=False,
            )
    await session.commit()
    return {"count": len(entries)}


@router.get("/{entry_id}/versions")
async def versions(kb_id: str, entry_id: str, session: SessionDep):
    entry = await get_entry(session, entry_id)
    if not entry or entry.kb_id != kb_id:
        raise HTTPException(404, "条目不存在")
    rows = await session.execute(
        select(EntryRevision.version, EntryRevision.saved_at, EntryRevision.replaced_by)
        .where(EntryRevision.kb_id == kb_id, EntryRevision.entry_id == entry_id)
        .order_by(EntryRevision.version.desc())
    )
    return rows.mappings().all()


@router.get("/{entry_id}/versions/{version}")
async def revision_detail(kb_id: str, entry_id: str, version: int, session: SessionDep):
    snapshot = await session.get(EntryRevision, (kb_id, entry_id, version))
    if not snapshot:
        raise HTTPException(404, "版本不存在")
    return snapshot


@router.post("/{entry_id}/versions/{version}/restore", response_model=KnowledgeEntryRead)
async def restore(
    kb_id: str, entry_id: str, version: int, expected_version: int, session: SessionDep
):
    entry = await get_entry(session, entry_id)
    snap = await session.get(EntryRevision, (kb_id, entry_id, version))
    if not snap or not entry or entry.kb_id != kb_id:
        raise HTTPException(404, "版本不存在")
    if entry.content == snap.content:
        raise HTTPException(409, "正文与当前版本相同")
    if entry.version != expected_version:
        raise HTTPException(409, "条目已更新，请重新对比")
    try:
        await update_entry(
            session,
            entry_id,
            title=snap.title,
            content=snap.content,
            tags=snap.tags,
            reason=f"恢复 v{version}",
            commit=False,
        )
        if entry.status == "active":
            await enqueue(session, entry, commit=False)
        await session.commit()
        await remove_index_data(kb_id, entry_id, entry.version)
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "版本已变化，请刷新")
    return _table_to_read(entry)


class Proposal(BaseModel):
    content: str = Field(min_length=1)
    expected_version: int


@router.post("/{entry_id}/proposals", status_code=201)
async def propose(kb_id: str, entry_id: str, body: Proposal, session: SessionDep):
    from kb_curator.models.db_tables import ConflictTable, ReviewTaskTable, ChangeEventTable

    entry = await get_entry(session, entry_id)
    if not entry or entry.kb_id != kb_id:
        raise HTTPException(404, "条目不存在")
    if entry.version != body.expected_version:
        raise HTTPException(409, "版本已变化，请刷新")
    if not body.content.strip() or body.content == entry.content:
        raise HTTPException(422, "请填写不同于原文的修订内容")
    event = ChangeEventTable(
        id=uuid4().hex,
        kb_id=kb_id,
        source_id=entry.source_id,
        title=entry.title,
        change_type="correction",
        content_before=entry.content,
        content_after=body.content,
    )
    conflict = ConflictTable(
        id=uuid4().hex,
        kb_id=kb_id,
        change_event_id=event.id,
        existing_entry_id=entry.id,
        existing_content=entry.content,
        new_content=body.content,
        conflict_type="semantic",
        summary=f"知识修订 · v{entry.version}",
    )
    task = ReviewTaskTable(
        id=uuid4().hex,
        kb_id=kb_id,
        conflict_id=conflict.id,
        task_type="conflict_resolution",
        title=entry.title,
        description=f"人工提交修订 · 来源 {entry.source_id}",
    )
    session.add_all([event, conflict, task])
    await session.commit()
    return {"review_id": task.id}
