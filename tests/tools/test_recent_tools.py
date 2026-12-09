"""mopple_recent, mopple_get and the dates option of mopple_recall, through the agent routes."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from mopple_hoard.store import open_store
from mopple_hoard.tools import install_agent_routes

WORK = {"sphere": "work", "project": "p1"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    store = open_store(tmp_path)
    store.put_item("hoard://writer/note/a", "note", "Harbour plan", "tide")
    store.put_item("hoard://kafka/document/d", "document", "Tide tables", "tide")
    store.put_item("hoard://kafka/document/w", "document", "Work file", "", scope=WORK)
    store.put_item("hoard://faustus/brain-record/x", "brain-record", "raw", "")
    app = FastAPI()
    install_agent_routes(app, data_dir=tmp_path, store=store)
    return TestClient(app)


def _call(client, name, **args):
    response = client.post(f"/api/agent/{name}", json=args)
    assert response.status_code == 200, response.text
    return response.json()


def test_recent_tool(client):
    found = _call(client, "mopple_recent", since="1d", group_by="kind")
    assert found["ok"] is True and found["total"] == 2
    assert {item["uri"] for item in found["items"]} == {"hoard://writer/note/a", "hoard://kafka/document/d"}
    assert {g["key"] for g in found["groups"]} == {"note", "document"}
    assert found["scope"] == {"sphere": "personal", "project": None, "world": None}
    one = _call(client, "mopple_recent", source_app="kafka", scope=WORK)
    assert [i["uri"] for i in one["items"]] == ["hoard://kafka/document/w"]
    many = _call(client, "mopple_recent", source_app=["kafka", "faustus"], include_operational=True, counts=False)
    assert {i["uri"] for i in many["items"]} == {"hoard://kafka/document/d", "hoard://faustus/brain-record/x"}
    assert many["total"] is None
    wrong = _call(client, "mopple_recent", since="later")
    assert wrong["ok"] is False and wrong["kind"] == "invalid_arguments"
    assert client.post("/api/agent/mopple_recent", json={"group_by": "week"}).status_code == 422


def test_get_tool_one_or_many(client):
    one = _call(client, "mopple_get", uri="hoard://writer/note/a")
    assert one["ok"] is True and [c["title"] for c in one["items"]] == ["Harbour plan"] and one["missing"] == []
    many = _call(client, "mopple_get", uris=["hoard://kafka/document/w", "hoard://kafka/document/d"])
    assert [c["uri"] for c in many["items"]] == ["hoard://kafka/document/d"]
    assert many["missing"] == ["hoard://kafka/document/w"]
    work = _call(client, "mopple_get", uris=["hoard://kafka/document/w"], scope=WORK)
    assert work["items"][0]["kind"] == "document" and work["items"][0]["change"] == "new"
    assert client.post("/api/agent/mopple_get", json={"uris": []}).status_code == 422


def test_recall_tool_dates(client):
    classic = _call(client, "mopple_recall", query="tide")
    assert classic["hits"] and all("recorded_from" not in h for h in classic["hits"])
    dated = _call(client, "mopple_recall", query="tide", dates=True)
    assert all(h["recorded_from"] and "valid_from" in h for h in dated["hits"])
    paged = _call(client, "mopple_recall", query="tide", match="text")
    assert all(h["recorded_from"] for h in paged["hits"])


def test_recent_tool_answers_the_hub_today_call(client):
    """The Hub's «Today» page calls {limit: 40, order_by: "recorded_from"} and reads a flat list of items."""
    found = _call(client, "mopple_recent", limit=40, order_by="recorded_from")
    assert found["ok"] is True and found["groups"] == []
    assert found["items"] and all({"uri", "title", "kind", "by_app", "recorded_from"} <= item.keys()
                                  for item in found["items"])
    stamps = [item["recorded_from"] for item in found["items"]]
    assert stamps == sorted(stamps, reverse=True)
    with_more = _call(client, "mopple_recent", limit=40, order_by="valid_from", since="1d", source_app="writer",
                      scope={"sphere": "personal"}, freshness=True)
    assert [i["uri"] for i in with_more["items"]] == ["hoard://writer/note/a"]
    assert set(with_more["freshness"]) == {"writer"}
    assert client.post("/api/agent/mopple_recent", json={"order_by": "title"}).status_code == 422
