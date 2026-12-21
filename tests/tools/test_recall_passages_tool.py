"""The passage mode of mopple_recall: argument, schema and result."""
import importlib
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from mopple_hoard.tools import install_agent_routes

BOOK, COPY = "hoard://mopple/document/book", "hoard://mopple/document/copy"


@pytest.fixture
def client(tmp_path, monkeypatch):
    store = importlib.import_module("mopple_hoard.store")
    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    opened = store.open_store(tmp_path)
    opened.add_document(BOOK, "Book", None, [{"locator": f"p{n}", "text": f"orchid page {n}"} for n in range(4)]
                        + [{"locator": "shared", "text": "the orchid blooms at dusk"}])
    opened.add_document(COPY, "Copy", None, [{"locator": "c1", "text": "the  orchid blooms at dusk"}])
    app = FastAPI()
    install_agent_routes(app, data_dir=tmp_path, store=opened)
    return TestClient(app)


def _recall(client, **args):
    response = client.post("/api/agent/mopple_recall", json={"query": "orchid", **args})
    assert response.status_code == 200, response.text
    return response.json()


def test_the_tool_lists_passages_with_a_cap_and_folded_copies(client):
    found = _recall(client, granularity="passage", per_document=3)
    assert found["ok"] and found["granularity"] == "passage"
    hits = found["hits"]
    assert [h["uri"] for h in hits].count(BOOK) <= 3 and all(h["chunk_uri"] for h in hits)
    shared = [h for h in hits if h["also_in"]]
    assert len(shared) == 1 and {shared[0]["uri"], shared[0]["also_in"][0]["uri"]} == {BOOK, COPY}
    assert len(_recall(client, granularity="passage")["hits"]) <= 3


def test_the_tool_keeps_documents_by_default_and_refuses_unknown_modes(client):
    found = _recall(client)
    assert "granularity" not in found and sorted(h["uri"] for h in found["hits"]) == [BOOK, COPY]
    assert client.post("/api/agent/mopple_recall", json={"query": "orchid", "granularity": "word"}).status_code == 422
    assert client.post("/api/agent/mopple_recall", json={"query": "orchid", "per_document": 0}).status_code == 422


def test_the_schema_describes_the_mode():
    from mopple_hoard.tools import arguments
    schema = arguments.Recall.model_json_schema()["properties"]
    assert schema["granularity"]["enum"] == ["document", "passage"] and schema["granularity"]["default"] == "document"
    assert "passage" in schema["granularity"]["description"]
    assert schema["per_document"]["default"] == 2 and schema["per_document"]["minimum"] == 1
    assert schema["compact_source"]["default"] is False


@pytest.mark.parametrize("route", ["/api/agent/mopple_recall", "/api/store/recall"])
@pytest.mark.parametrize("options", [{}, {"match": "text", "offset": 0}])
def test_compact_chroma_passages_keep_each_original_id(tmp_path, monkeypatch, route, options):
    from mopple_hoard.store import open_store
    from mopple_hoard.store.routes import router

    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    app = FastAPI()
    store = app.state.store = open_store(tmp_path)
    chunks = {f"p{i}": {"id": f"chunk-{i}", "metadata": {"page": i}} for i in range(3)}
    origin = {"store": "chroma", "database": "sample", "chunks": chunks}
    store.add_document(BOOK, "Book", origin, [{"locator": p, "text": f"orchid {p}"} for p in chunks])
    app.include_router(router)
    install_agent_routes(app, data_dir=tmp_path, store=store)
    client = TestClient(app)
    args = {"query": "orchid", "granularity": "passage", "per_document": 3, **options}
    compact = client.post(route, json={**args, "compact_source": True}).json()["hits"]
    full = client.post(route, json=args).json()["hits"]
    assert len(compact) == len(full) == 3
    for hit, original in zip(compact, full):
        loc = original["locator"]
        assert original["source"] == origin
        assert hit == {**original, "score": pytest.approx(original["score"]),
                       "source": {**origin, "chunks": {loc: chunks[loc]}}}
