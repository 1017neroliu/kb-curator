import json
import os
from unittest.mock import AsyncMock, patch

from kb_curator.models.db_tables import EntryRevision
from kb_curator.adapters.webpage_adapter import WebpageAdapter
from kb_curator.services.crud import create_data_source, list_change_events, list_entries
from kb_curator.services.db import get_session_factory
from kb_curator.services.knowledge_extractor import ExtractionResult, KnowledgeExtractor
from kb_curator.services.polling import poll_data_source


async def test_poll_failure_retry_and_new_version(tmp_path):
    path = tmp_path / "sample.md"
    path.write_text("first")
    async with get_session_factory()() as session:
        source = await create_data_source(
            session,
            kb_id="kb",
            name="test",
            source_type="file",
            connection_config={"base_path": str(tmp_path)},
        )

        async def poll():
            return await poll_data_source(session, source, create_entries=True)

        failed = ExtractionResult("kb", source.id, errors=["embedding failed"])
        ok = ExtractionResult("kb", source.id, metadata={"stored": True})
        with patch.object(
            KnowledgeExtractor, "extract_and_store", side_effect=[failed, ok, ok]
        ) as extract:
            result = await poll()
            assert result.created == 1 and result.errors and source.scan_status == "partial"
            (entry,) = await list_entries(session, "kb")
            assert json.loads(entry.metadata_json)["processed"] is False
            assert not (await poll()).changes
            assert source.scan_status == "completed"
            assert json.loads(entry.metadata_json)["processed"] is True
            assert not (await poll()).changes
            path.write_text("second")
            os.utime(path, (2000000000, 2000000000))
            result = await poll()
            assert result.created == 0 and result.updated == 1
            (latest,) = await list_entries(session, "kb")
            assert latest.id == entry.id and latest.version == 2 and latest.content == "second"
            snapshot = await session.get(EntryRevision, ("kb", entry.id, 1))
            assert snapshot.content == "first" and snapshot.replaced_by == "数据源同步"
            assert extract.await_count == 3
            events = await list_change_events(session, "kb")
            assert len(events) == 2 and any(e.content_before == "first" for e in events)


async def test_unhealthy_and_unreadable_sources(tmp_path):
    async with get_session_factory()() as session:
        source = await create_data_source(
            session,
            kb_id="kb",
            name="test",
            source_type="file",
            connection_config={"base_path": str(tmp_path / "missing")},
        )
        result = await poll_data_source(session, source)
        assert source.scan_status == "failed" and result.errors and source.last_polled_at is None
        adapter = WebpageAdapter(source.id, "kb", {"urls": ["https://example.org"]})
        with (
            patch("kb_curator.services.polling.create_adapter", return_value=adapter),
            patch.object(adapter, "health_check", return_value=True),
            patch.object(adapter, "_fetch_page", new=AsyncMock(return_value=None)) as fetch,
        ):
            result = await poll_data_source(session, source)
            assert (
                source.scan_status == "failed" and result.errors and source.last_polled_at is None
            )
            fetch.assert_awaited_once()


async def test_overlapping_scans_do_not_duplicate_entries(tmp_path):
    import asyncio

    (tmp_path / "sample.md").write_text("one")
    factory = get_session_factory()
    async with factory() as session:
        source = await create_data_source(
            session,
            kb_id="kb",
            name="test",
            source_type="file",
            connection_config={"base_path": str(tmp_path)},
        )

        async def scan():
            from kb_curator.services.crud import get_data_source

            async with factory() as reader:
                current = await get_data_source(reader, source.id)
                return await poll_data_source(reader, current, create_entries=True)

        with patch.object(
            KnowledgeExtractor,
            "extract_and_store",
            return_value=ExtractionResult("kb", source.id, metadata={"stored": True}),
        ):
            results = await asyncio.gather(scan(), scan())
        assert sum(result.created for result in results) == 1
        assert all(not result.errors for result in results)
        assert len(await list_entries(session, "kb")) == 1
        assert len(await list_change_events(session, "kb")) == 1
