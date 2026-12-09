"""The passage mode of mopple_recall: argument, schema and result."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from mopple_hoard.tools import install_agent_routes

BOOK, COPY = "hoard://mopple/document/book", "hoard://mopple/document/copy"


@pytest.fixture
def client(tmp_path, monkeypatch):
    store = pytest.importorskip("mopple_hoard.store")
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