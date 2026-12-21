"""The paging options of mopple_recall: match, order, offset, and the total they add."""
import importlib
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from mopple_hoard.tools import install_agent_routes

NOTE = "hoard://mopple/note/lamp"


@pytest.fixture
def client(tmp_path, monkeypatch):
    store = importlib.import_module("mopple_hoard.store")
    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    opened = store.open_store(tmp_path)
    for n in range(7):
        opened.put_item(f"{NOTE}{n}", "note", "Lamp", text="brass lamp" if n % 2 else "lamp",
                        valid_from=f"202{n}-01-01")
    app = FastAPI()
    install_agent_routes(app, data_dir=tmp_path, store=opened)
    return TestClient(app)


def _recall(client, **args):
    response = client.post("/api/agent/mopple_recall", json={"query": "lamp", **args})
    assert response.status_code == 200, response.text
    return response.json()


def test_the_tool_pages_newest_first_and_counts(client):
    classic = _recall(client)
    assert classic["ok"] and "total" not in classic and "has_more" not in classic
    first = _recall(client, limit=3, order="recent")
    rest = _recall(client, limit=10, order="recent", offset=3)
    assert (first["total"], first["has_more"], rest["has_more"]) == (7, True, False)
    assert [h["uri"] for h in first["hits"] + rest["hits"]] == [f"{NOTE}{n}" for n in range(6, -1, -1)]
    brass = _recall(client, query="brass lamp", match="all", limit=10)
    assert brass["total"] == 3 and {h["uri"] for h in brass["hits"]} == {f"{NOTE}{n}" for n in (1, 3, 5)}
    assert _recall(client, query="the zzz", match="text")["total"] == 0


def test_the_tool_refuses_wrong_values(client):
    for wrong in ({"match": "some"}, {"order": "old"}, {"offset": -1}):
        response = client.post("/api/agent/mopple_recall", json={"query": "lamp", **wrong})
        assert response.status_code == 422, wrong


def test_the_schema_describes_the_options():
    from mopple_hoard.tools import arguments
    schema = arguments.Recall.model_json_schema()["properties"]
    enums = {name: [option.get("enum") for option in schema[name]["anyOf"] if "enum" in option][0]
             for name in ("match", "order")}
    assert enums == {"match": ["any", "all", "text", "phrase", "substring"], "order": ["relevance", "recent"]}
    assert all(schema[name]["default"] is None and schema[name]["description"] for name in ("match", "order", "offset"))
    assert [option.get("minimum") for option in schema["offset"]["anyOf"] if option.get("type") == "integer"] == [0]
