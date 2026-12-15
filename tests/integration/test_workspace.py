import pytest
from httpx import ASGITransport, AsyncClient
from kb_curator.main import app


@pytest.fixture
async def http():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test/api/v1/knowledge-bases/"
    ) as client:
        yield client


async def add(http, kb="a"):
    return (
        await http.post(
            f"{kb}/entries",
            json=dict(kb_id=kb, title="说明", content="old", source_id="manual", tags=["x"]),
        )
    ).json()["id"]


async def test_versions_and_batch(http):
    eid = await add(http)
    url = "a/entries/" + eid
    other = await add(http, "b")
    assert (await http.patch(url, json={"content": "100% ready", "expected_version": 1})).json()[
        "version"
    ] == 2
    assert (
        await http.patch(url, json={"content": "oops", "expected_version": 1})
    ).status_code == 409
    listing = (await http.get(url + "/versions")).json()
    assert listing[0]["version"] == 1 and "content" not in listing[0]
    assert (await http.get(url + "/versions/1")).json()["content"] == "old"
    assert (await http.get("b/entries/" + eid + "/versions/1")).status_code == 404
    assert (await http.get("b/entries/" + eid + "/versions")).status_code == 404
    assert (
        await http.get(
            "a/entries", params={"keyword": "%", "source_id": "manual", "processing": "pending"}
        )
    ).headers["x-total-count"] == "1"
    assert (await http.post(url + "/versions/1/restore?expected_version=2")).json()["version"] == 3
    assert (await http.get(url + "/versions/2")).json()["content"] == "100% ready"
    assert (
        await http.post("a/entries/batch", json=dict(ids=[eid, other], action="archive"))
    ).status_code == 404
    assert (await http.get(url)).json()["status"] == "active"
    assert (await http.post("a/entries/batch", json=dict(ids=[eid], action="archive"))).json()[
        "count"
    ] == 1
    assert (await http.get(url)).json()["status"] == "archived"
    assert (
        await http.post("a/entries/batch", json=dict(ids=[eid], action="process"))
    ).status_code == 409
    assert (await http.get("a/trends")).json()["series"][-1]["created"] == 1


async def test_merge_and_stale_review(http):
    url = "a/entries/" + await add(http)

    async def propose():
        rid = (
            await http.post(url + "/proposals", json=dict(content="new", expected_version=1))
        ).json()["review_id"]
        return "a/reviews/" + rid

    one, two = await propose(), await propose()
    assert (await http.get(one + "/context")).json()["old"] == "old"
    data = dict(decision_type="merge", rationale="verified", merge_content="both")
    assert (await http.post(one + "/decisions?decided_by=test", json=data)).status_code == 201
    assert (await http.get(url)).json()["content"] == "both"
    assert (await http.post(two + "/decisions?decided_by=test", json=data)).status_code == 409
    assert (await http.get(two)).json()["status"] == "pending"
    assert not (await http.get(two + "/decisions")).json()


async def test_feedback_to_knowledge(http):
    body = dict(message_id="m", question="why", answer="answer", action="submit")
    result = (await http.post("a/feedback", json=body)).json()
    assert (await http.post("a/feedback", json=body)).json() == result
    assert not (await http.get("a/entries")).json()
    url = "a/reviews/" + result["review_id"]
    assert (await http.get(url + "/context")).json()["kind"] == "candidate"
    assert (
        await http.post(
            url + "/decisions?decided_by=user",
            json=dict(decision_type="accept_new", rationale="ok"),
        )
    ).status_code == 201
    assert (await http.get("a/entries")).json()[0]["content"] == "answer"
    assert (await http.get("a/tasks/summary")).json() == {"queued": 1}
    assert not (await http.get("b/reviews")).json()


async def test_correction_and_rating_scope(http):
    body = dict(message_id="rating", question="q", answer="a", action="helpful")
    assert (await http.post("a/feedback", json=body)).json()["review_id"] is None
    body.update(action="incorrect", note="请核对")
    rid = (await http.post("a/feedback", json=body)).json()["review_id"]
    assert (await http.get(f"a/reviews/{rid}/context")).json()["kind"] == "feedback"
    assert (await http.get("a/trends")).json()["ratings"] == {"incorrect": 1}
    assert (await http.get("b/trends")).json()["ratings"] == {}
    assert (await http.post("a/feedback", json={**body, "action": "submit"})).status_code == 409
    assert not (await http.get("a/entries")).json()
