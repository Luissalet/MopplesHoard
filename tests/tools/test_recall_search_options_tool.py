"""The search options of mopple_recall: the count alone, larger paged pages, phrase, prefix, substring, with_title,
meta, locator prefixes, order_by, terms and freshness."""
import importlib
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from mopple_hoard.tools import install_agent_routes

NOTE = "hoard://mopple/note/lamp"
DOC = "hoard://mopple/document/manual"


@pytest.fixture
def client(tmp_path, monkeypatch):
    store = importlib.import_module("mopple_hoard.store")
    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    opened = store.open_store(tmp_path)
    for n in range(120):
        opened.put_item(f"{NOTE}{n:03d}", "note", "Note", text="brass lamp" if n % 2 else "multilamp oil",
                        valid_from=f"20{10 + n % 15}-01-01", meta={"shelf": "a" if n % 3 else "b"})
    opened.add_document(DOC, "Lamp manual", None, [{"locator": "layer:1", "text": "brass wick"},
                                                   {"locator": "a#2", "text": "wick trimming"}])
    app = FastAPI()
    install_agent_routes(app, data_dir=tmp_path, store=opened)
    test_client = TestClient(app)
    test_client.store = opened
    return test_client


def _recall(client, status=200, **args):
    response = client.post("/api/agent/mopple_recall", json={"query": "lamp", **args})
    assert response.status_code == status, response.text
    return response.json()


def test_limit_zero_counts_and_paged_pages_go_up_to_500(client):
    counted = _recall(client, limit=0, match="text")
    assert counted["ok"] and counted["hits"] == [] and counted["total"] == 61 and counted["has_more"]
    assert _recall(client, limit=0)["hits"] == []                       # classic: nothing listed, no count
    assert len(_recall(client, query="note", limit=500, order="recent")["hits"]) == 120
    assert len(_recall(client, query="note", limit=100)["hits"]) == 100
    _recall(client, 422, limit=101)                                     # the classic recall keeps its 100
    _recall(client, 422, limit=501, match="text")
    _recall(client, 422, limit=-1, match="text")


def test_the_tool_takes_every_search_option(client):
    assert _recall(client, query="brass lamp", match="phrase", limit=0)["total"] == 60
    assert _recall(client, query="lamp brass", match="phrase", limit=0)["total"] == 0
    assert _recall(client, query="lam", match="all", prefix=True, limit=0)["total"] == 61
    assert _recall(client, query="note", match="text", meta={"shelf": "b"}, limit=0)["total"] == 40
    assert _recall(client, query="note", match="text", meta={"shelf": ["a", "b"]}, limit=0)["total"] == 120
    assert _recall(client, query="manual trimming", match="all", with_title=True)["hits"][0]["uri"] == DOC
    cited = _recall(client, query="wick", match="text", locator_prefix=["a#"], granularity="passage")
    assert [hit["locator"] for hit in cited["hits"]] == ["a#2"]
    assert _recall(client, query="wick", match="text", locator_prefix_not=["a#", "layer:"])["total"] == 0
    newest = _recall(client, query="note", order="recent", order_by="recorded_from", limit=1)
    assert newest["hits"][0]["uri"] == f"{NOTE}119"
    answer = _recall(client, query="the brass of lamp", match="all")
    assert answer["terms"] == {"used": ["brass", "lamp"], "dropped": ["the", "of"], "too_short": []}
    assert answer["freshness"]["mopple"]["last_recorded"]
    assert "freshness" not in _recall(client, match="all", freshness=False)
    assert "freshness" in _recall(client, freshness=True)


def test_substring_says_not_available_until_its_index_is_built(client):
    waiting = _recall(client, query="lamp", match="substring")
    assert waiting == {"ok": False, "kind": "not_available", "error": waiting["error"]}
    assert "substring index" in waiting["error"]
    client.store.build_substring_index()
    assert _recall(client, query="ultilam", match="substring", limit=0)["total"] == 60
    for wrong in ({"match": "substring", "query": "go"}, ):
        assert _recall(client, **wrong)["kind"] == "invalid_arguments"


def test_the_tool_refuses_wrong_option_values(client):
    for wrong in ({"match": "words"}, {"prefix": "maybe"}, {"meta": {"k": None}}, {"meta": {"k": {"x": 1}}},
                  {"locator_prefix": "a#"}, {"locator_prefix": [""]}, {"freshness": "no"}):
        _recall(client, 422, **wrong)
    for wrong in ({"match": "any", "prefix": True}, {"match": "text", "with_title": True},
                  {"order_by": "valid_from"}, {"order": "recent", "order_by": "title"}):
        assert _recall(client, **wrong)["kind"] == "invalid_arguments", wrong


def test_the_schema_describes_the_new_options():
    from mopple_hoard.tools import arguments
    schema = arguments.Recall.model_json_schema()["properties"]
    enums = [value for option in schema["match"]["anyOf"] for value in option.get("enum", [])]
    assert enums == ["any", "all", "text", "phrase", "substring"]
    assert (schema["limit"]["minimum"], schema["limit"]["maximum"]) == (0, 500)
    for name in ("prefix", "with_title", "meta", "locator_prefix", "locator_prefix_not", "order_by", "freshness"):
        assert schema[name]["default"] is None and schema[name]["description"], name
