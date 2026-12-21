from fastapi import FastAPI
from fastapi.testclient import TestClient

from mopple_hoard.store import open_store
from mopple_hoard.store.routes import router

ITEM = "hoard://mopple/entity/headland"
DOC = "hoard://mopple/document/logbook"
WORK = {"sphere": "work", "project": "coast", "world": None}


def make_app(tmp_path):
    app = FastAPI()
    app.state.store = open_store(tmp_path)
    app.include_router(router)
    return app


def test_http_contract_and_idempotency(tmp_path):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        prefix = "/api/store"

        def call(operation, data, **kwargs):
            result = client.post(f"{prefix}/{operation}", json=data, **kwargs)
            assert result.status_code == 200, result.text
            return result.json()

        payload = {"uri": ITEM, "kind": "entity", "title": "Headland", "scope": WORK}
        head = call("put_item", payload, headers={"Idempotency-Key": "event-1"})
        assert call("put_item", {**payload, "idempotency_key": "event-1"}) == head
        assert client.post(f"{prefix}/put_item", json={**payload, "title": "Other"},
                           headers={"Idempotency-Key": "event-1"}).status_code == 409
        assert client.post(f"{prefix}/put_item", json={**payload, "idempotency_key": "event-1"},
                           headers={"Idempotency-Key": "event-2"}).status_code == 422
        assert call("get_item", {"uri": ITEM}) is None
        assert client.get(f"{prefix}/item", params={"uri": ITEM, "sphere": "work",
                                                     "project": "coast"}).json() == head

        fact = call("put_fact", {"entity_uri": ITEM, "attribute": "open", "value": True,
                                 "state": "ratified", "valid_from": "2023-01-01"})
        assert call("facts", {"entity_uri": ITEM, "scope": WORK, "as_of": "2023-06-30"}) == [fact]
        assert client.get(f"{prefix}/facts", params={
            "entity_uri": ITEM, "sphere": "work", "project": "coast",
            "as_of": "2023-06-30", "states": ["ratified"],
        }).json() == [fact]
        assert call("facts", {"entity_uri": ITEM, "scope": WORK, "as_of": "2022-12-31"}) == []

        origin = {"url": "https://example.test/fixture"}
        document = call("add_document", {"uri": DOC, "title": "Logbook", "origin": origin, "scope": WORK,
                                        "chunks": [{"locator": "2025-01-01", "text": "saltwater"}]})
        assert document["chunk_count"] == 1
        edge = call("link", {"from_uri": ITEM, "to_uri": DOC, "rel": "has_log"})
        assert call("around", {"uri": ITEM, "scope": WORK})["edges"] == [edge]
        assert client.get(f"{prefix}/around", params={"uri": ITEM, "sphere": "work",
                                                       "project": "coast"}).json()["edges"] == [edge]
        recall = {"query": "saltwater", "scope": WORK}
        results = call("recall", recall)
        assert results["mode"] == "text" and results["vector_status"] == "no_model"
        assert results["hits"][0]["source"] == origin
        assert results["hits"][0]["locator"] == "2025-01-01"
        assert call("silence", {"uri": DOC, "scope": WORK})["silenced_at"]
        assert call("recall", recall)["hits"] == []
        assert call("restore", {"uri": DOC, "scope": WORK})["silenced_at"] is None
        assert call("recall", recall)["hits"][0]["uri"] == DOC
        usage = call("log_usage", {"uri": DOC, "actor": "fixture", "action": "read"})
        assert usage["item_uri"] == DOC

        for operation, payload in (
            ("get_item", {"uri": "wrong"}),
            ("put_fact", {"entity_uri": ITEM, "attribute": "missing value"}),
            ("recall", {"query": "x", "scope": {"sphere": "wrong"}}),
            ("recall", {"query": "x", "as_of": "last year"}),
            ("around", {"uri": ITEM, "depth": -1}),
        ):
            assert client.post(f"{prefix}/{operation}", json=payload).status_code == 422


def test_router_uses_application_data_dir(tmp_path, monkeypatch):
    from mopple_hoard.store import routes

    monkeypatch.setattr(routes, "_configured_store", open_store)
    first, second = tmp_path / "first", tmp_path / "second"
    app1, app2 = FastAPI(), FastAPI()
    app1.state.data_dir = first
    app2.state.data_dir = second
    app1.include_router(router)
    app2.include_router(router)

    with TestClient(app1) as one, TestClient(app2) as two:
        assert one.post("/api/store/put_item", json={
            "uri": ITEM, "kind": "entity", "title": "Headland",
        }).status_code == 200
        assert two.get("/api/store/item", params={"uri": ITEM}).json() is None

    assert (first / "mopple.db").exists()
    assert (second / "mopple.db").exists()


def test_a_recall_page_has_a_ceiling_like_the_other_reads(tmp_path):
    """One call never asks for the whole memory; the count alone (0) and a page of 500 stay fine."""
    with TestClient(make_app(tmp_path)) as client:
        for limit, status in ((0, 200), (500, 200), (501, 422), (100_000, 422)):
            answer = client.post("/api/store/recall", json={"query": "lavender", "limit": limit, "offset": 0})
            assert answer.status_code == status, (limit, answer.text[:200])
