"""facets, source_app lists and matched_terms of mopple_recall, and the same options over HTTP."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mopple_hoard.store import open_store
from mopple_hoard.store.routes import router
from mopple_hoard.tools import install_agent_routes


def _app(tmp_path, monkeypatch):
    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    store = open_store(tmp_path)
    store.put_item("hoard://writer/note/1", "note", "Lamp", "a lamp by the door")
    store.put_item("hoard://kafka/invoice/2", "invoice", "Lamps", "two lamps")
    store.put_item("hoard://darwin/source/3", "source", "Lamp post", "lamp")
    app = FastAPI()
    app.state.store = store
    app.include_router(router)
    install_agent_routes(app, data_dir=tmp_path, store=store)
    return TestClient(app)


def test_tool_and_route_take_facets_lists_and_matched_terms(tmp_path, monkeypatch):
    client = _app(tmp_path, monkeypatch)
    args = {"query": "lamp", "match": "text", "prefix": True, "source_app": ["writer", "kafka"],
            "facets": ["origin_app", "kind"], "matched_terms": True}
    tool = client.post("/api/agent/mopple_recall", json=args).json()
    route = client.post("/api/store/recall", json=args).json()
    for answer in (tool, route):
        assert answer["total"] == 2
        assert answer["facets"] == {"origin_app": {"kafka": 1, "writer": 1}, "kind": {"invoice": 1, "note": 1}}
        words = {hit["uri"]: hit["matched_words"] for hit in answer["hits"]}
        assert words == {"hoard://writer/note/1": ["Lamp", "lamp"], "hoard://kafka/invoice/2": ["Lamps", "lamps"]}
    assert client.post("/api/agent/mopple_recall", json={"query": "lamp", "facets": ["app"]}).status_code == 422
    assert client.post("/api/store/recall", json={"query": "lamp", "facets": ["app"]}).status_code == 422
    # facets is a paged option: a limit above the classic one is accepted with it.
    assert client.post("/api/agent/mopple_recall", json={"query": "lamp", "facets": ["kind"], "limit": 200}).json()["ok"]
