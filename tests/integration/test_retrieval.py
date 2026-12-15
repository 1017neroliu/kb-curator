from unittest.mock import AsyncMock, patch

from sqlalchemy import event

from kb_curator.api.routes.entries import (
    search_entries,
    delete_knowledge_entry,
    update_knowledge_entry,
)
from kb_curator.models.db_tables import EntrySearchStats, KnowledgeEntryTable
from kb_curator.models.schemas import SearchRequest, KnowledgeEntryUpdate, TextChunk
from kb_curator.services.crud import create_entry, update_entry
from kb_curator.services.db import get_engine, get_session_factory
from kb_curator.services.knowledge_extractor import ExtractionResult, KnowledgeExtractor
from kb_curator.services.processing import process_entry
from kb_curator.services.quality_inspector import QualityInspector
from kb_curator.services.retrieval import search_total
from kb_curator.services.vector_store import get_vector_store, reset_vector_stores
from kb_curator.core.config import get_settings


async def test_search_one_commit_and_valid_hits():
    async with get_session_factory()() as session:
        session.add_all(
            [
                KnowledgeEntryTable(id=str(i), kb_id="a", source_id="s", title="t", content="text")
                for i in range(1005)
            ]
        )
        await session.commit()
        entry = await session.get(KnowledgeEntryTable, "0")
        date = entry.updated_at
        await update_entry(session, "1", status="archived")
        await update_entry(session, "2", content="new")
        commits = []
        event.listen(get_engine().sync_engine, "commit", lambda conn: commits.append(1))
        with (
            patch(
                "kb_curator.services.embedding_service.get_embedding_service",
                return_value=AsyncMock(),
            ),
            patch("kb_curator.services.vector_store.get_vector_store") as store,
        ):
            store.return_value.search.return_value = [
                {"metadata": {"entry_id": eid, "content": "old"}}
                for eid in ["0", "1", "2", "deleted", "0"]
            ]
            rows = await search_entries("a", SearchRequest(query="q"), session)
        assert [row.entry_id for row in rows] == ["0", "0"]
        assert len(commits) == 1
        await session.refresh(entry)
        assert entry.updated_at == date and entry.metadata_json == "{}"
        assert await search_total(session, "a") == 1
        assert (await session.get(EntrySearchStats, "0")).hits == 1
        await update_entry(session, "1", status="active")
        await create_entry(session, kb_id="a", source_id="s", title="new", content="new")
        issues = await QualityInspector("a")._check_low_hit_rate()
        assert len(issues) == 1003


async def test_replace_reload_delete_vectors(monkeypatch):
    monkeypatch.setattr(get_settings().llm, "embedding_dimensions", 2)
    async with get_session_factory()() as session:
        entry = await create_entry(session, kb_id="a", source_id="s", title="t", content="text")

        def extract(self, text):
            return ExtractionResult(
                "a",
                "s",
                text_chunks=[
                    TextChunk(
                        kb_id="a", entry_id=entry.id, content=text, chunk_index=0, embedding=[1, 0]
                    )
                ],
            )

        with (
            patch.object(KnowledgeExtractor, "extract", autospec=True, side_effect=extract),
            patch("kb_curator.services.graph_store.get_graph_store", return_value=AsyncMock()),
        ):
            for _ in range(2):
                assert (await process_entry(session, entry))["processed"]
                reset_vector_stores()
                assert len(get_vector_store("a").get_chunk_ids_by_entry(entry.id)) == 1
            await update_knowledge_entry(
                "a", entry.id, KnowledgeEntryUpdate(content="new"), session
            )
            assert get_vector_store("a").total_vectors == 0
            await process_entry(session, entry)
            get_vector_store("a").remove_older_versions(entry.id, 2)
            assert get_vector_store("a").search([1, 0])[0]["metadata"]["entry_version"] == 2
            reset_vector_stores()
            await delete_knowledge_entry("a", entry.id, session)
            reset_vector_stores()
            assert not get_vector_store("a").search([1, 0])
