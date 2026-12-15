from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

from kb_curator.main import app
from kb_curator.models.db_tables import ProcessingTask
from kb_curator.services.db import get_session_factory
from kb_curator.services.tasks import recover_interrupted, run_next


@pytest.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test/api/v1/knowledge-bases/"
    ) as http:
        yield http


async def test_entry_retry_history_and_scope(client):
    entry = (
        await client.post("a/entries", json=dict(kb_id="a", source_id="s", title="t", content="x"))
    ).json()
    payload = dict(kind="entry", target_id=entry["id"])
    assert (await client.post("b/tasks", json=payload)).status_code == 404
    response = await client.post("a/tasks", json=payload)
    assert response.status_code == 202
    first = response.json()["id"]
    assert (await client.get(f"a/tasks/{first}")).json()["status"] == "queued"
    assert (await client.get(f"b/tasks/{first}")).status_code == 404
    assert (await client.post("a/tasks", json=payload)).json()["id"] == first
    assert (await client.post(f"a/tasks/{first}/retry")).status_code == 409
    with patch("kb_curator.services.tasks.process_entry", side_effect=ValueError("test")):
        assert await run_next()
    assert (await client.get("a/tasks/summary")).json() == {"failed": 1}
    assert (await client.get("b/tasks")).json() == []
    assert (await client.post(f"b/tasks/{first}/retry")).status_code == 404
    second = (await client.post(f"a/tasks/{first}/retry")).json()
    assert second["retry_of"] == first and second["id"] != first
    with patch(
        "kb_curator.services.tasks.process_entry",
        return_value=dict(processed=True, chunks=1, entities=0, relations=0),
    ):
        assert await run_next()
        assert not await run_next()
    history = await client.get("a/tasks?limit=1")
    assert history.headers["X-Total-Count"] == "2"
    assert history.json()[0]["done"] == 1 and history.json()[0]["status"] == "completed"


async def test_initial_scan_dedup_recovery_and_retry(client, tmp_path):
    source = dict(
        kb_id="a", name="docs", source_type="file", connection_config={"base_path": str(tmp_path)}
    )
    await client.post("a/sources", json=source)
    await client.post("a/sources", json={**source, "enabled": False})
    tasks = (await client.post("a/tasks/sources")).json()
    assert len(tasks) == 1
    task_id = tasks[0]["id"]
    async with get_session_factory()() as session:
        task = await session.get(ProcessingTask, task_id)
        task.status = "running"
        await session.commit()
    await recover_interrupted()
    assert (await client.get("a/tasks?status=failed")).json()[0]["errors"]
    assert (await client.post(f"a/tasks/{task_id}/retry")).status_code == 202
    assert await run_next()
    assert (await client.get("a/tasks/summary")).json() == {"failed": 1, "completed": 1}
    assert not await run_next()


async def test_document_progress_and_partial_result(client, tmp_path):
    from kb_curator.services.knowledge_extractor import ExtractionResult, KnowledgeExtractor

    for name in ("alpha", "beta"):
        (tmp_path / f"{name}.md").write_text(name)
    source = dict(
        kb_id="a", name="docs", source_type="file", connection_config={"base_path": str(tmp_path)}
    )
    response = await client.post("a/sources", json=source)
    source_id = response.json()["id"]
    observed = []

    async def extract(**kwargs):
        rows = (await client.get("a/tasks?status=running")).json()
        observed.append((rows[0]["done"], rows[0]["total"]))
        if len(observed) == 2:
            return ExtractionResult("a", source_id, errors=["failed"])
        return ExtractionResult("a", source_id, metadata={"stored": True})

    with (
        patch("kb_curator.services.polling.get_change_classifier", return_value=None),
        patch.object(KnowledgeExtractor, "extract_and_store", side_effect=extract),
    ):
        assert await run_next()
        task = (await client.get("a/tasks")).json()[0]
        assert task["status"] == "partial" and task["done"] == task["total"] == 2
        assert "新增 2 条" in task["summary"] and len(task["errors"]) == 1
        assert (await client.post(f"a/tasks/{task['id']}/retry")).status_code == 202
        assert await run_next()
    assert observed == [(0, 2), (1, 2), (0, 1)]
    assert len((await client.get("a/entries")).json()) == 2
    assert (await client.get("a/tasks/summary")).json() == {"completed": 1, "partial": 1}


async def test_edit_during_extraction_queues_latest(client):
    entry = (
        await client.post(
            "a/entries", json=dict(kb_id="a", title="t", source_id="s", content="one")
        )
    ).json()
    await client.post("a/tasks", json=dict(kind="entry", target_id=entry["id"]))

    async def edit(session, item):
        response = await client.patch("a/entries/" + item.id, json={"content": "two"})
        assert response.status_code == 200
        raise ValueError("旧版已过期")

    with patch("kb_curator.services.tasks.process_entry", side_effect=edit):
        assert await run_next()
    assert (await client.get("a/tasks/summary")).json() == {"failed": 1, "queued": 1}
