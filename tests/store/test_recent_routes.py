"""HTTP routes of the feed, the short cards, the item page, the open relay and recall dates."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from mopple_hoard.store import _open, open_store
from mopple_hoard.store.routes import router

WORK = {"sphere": "work", "project": "p1"}


@pytest.fixture
def client(tmp_path):
    app = FastAPI()
    store = app.state.store = open_store(tmp_path)
    app.include_router(router)
    store.put_item("hoard://writer/note/a", "note", "Harbour plan", "tide")
    store.add_document("hoard://kafka/document/d", "Tide tables", None, [{"locator": "page:3", "text": "tide at noon"}])
    store.put_item("hoard://kafka/document/w", "document", "Work file", "", scope=WORK)
    store.put_item("hoard://mopple/refresh/kafka", "refresh-status", "Refresh status: kafka", "")
    with TestClient(app) as test_client:
        yield test_client


def test_recent_post_and_get_agree(client):
    posted = client.post("/api/store/recent", json={"since": "1d", "group_by": "app"})
    assert posted.status_code == 200, posted.text
    body = posted.json()
    assert {item["uri"] for item in body["items"]} == {"hoard://writer/note/a", "hoard://kafka/document/d"}
    assert {g["key"] for g in body["groups"]} == {"writer", "kafka"} and body["total"] == 2
    got = client.get("/api/store/recent", params={"since": "1d", "group_by": "app", "source_app": ["kafka", "writer"]})
    assert got.status_code == 200 and {i["uri"] for i in got.json()["items"]} == {i["uri"] for i in body["items"]}
    work = client.get("/api/store/recent", params={"sphere": "work", "project": "p1"}).json()
    assert [i["uri"] for i in work["items"]] == ["hoard://kafka/document/w"]
    noisy = client.get("/api/store/recent", params={"include_operational": "true"}).json()
    assert "hoard://mopple/refresh/kafka" in {i["uri"] for i in noisy["items"]}
    assert client.post("/api/store/recent", json={"since": "whenever"}).status_code == 422
    assert client.post("/api/store/recent", json={"group_by": "week"}).status_code == 422
    assert client.get("/api/store/recent", params={"limit": 501}).status_code == 422


def test_cards_and_get_many(client):
    body = client.post("/api/store/get_many", json={"uris": ["hoard://kafka/document/d", "hoard://kafka/document/w"]})
    assert body.status_code == 200
    assert [c["title"] for c in body.json()["items"]] == ["Tide tables"]
    assert body.json()["missing"] == ["hoard://kafka/document/w"]
    got = client.get("/api/store/cards", params={"uri": ["hoard://kafka/document/w"], "sphere": "work",
                                                 "project": "p1"}).json()
    assert got["items"][0]["app"] == "kafka" and got["missing"] == []
    assert client.post("/api/store/get_many", json={"uris": []}).status_code == 422
    assert client.post("/api/store/get_many", json={"uris": ["not a uri"]}).status_code == 422


def test_item_page_route(client):
    page = client.get("/api/store/item_page", params={"uri": "hoard://kafka/document/d"})
    assert page.status_code == 200
    assert page.json()["chunks"] == [{"uri": page.json()["chunks"][0]["uri"], "ordinal": 0, "locator": "page:3",
                                      "text": "tide at noon"}]
    assert "scope_inferred" not in page.json()              # personal, the default: nothing to say
    assert client.get("/api/store/item_page", params={"uri": "hoard://kafka/document/w", "sphere": "personal"}).status_code == 404
    assert client.get("/api/store/item_page", params={"uri": "hoard://kafka/document/w", "sphere": "work",
                                                      "project": "p1"}).status_code == 200
    assert client.get("/api/store/item_page", params={"uri": "nonsense"}).status_code == 422


def test_item_page_without_scope_shows_the_one_scope_it_lives_in_and_says_so(client):
    """A URI opened from the hub carries no scope: the page shows it in the only scope where it is visible."""
    page = client.get("/api/store/item_page", params={"uri": "hoard://kafka/document/w"})
    assert page.status_code == 200, page.text
    body = page.json()
    assert body["item"]["title"] == "Work file"
    assert body["scope_inferred"] is True and body["scope"] == {"sphere": "work", "project": "p1", "world": None}


def test_item_page_with_a_scope_never_infers_another(client):
    asked = client.get("/api/store/item_page", params={"uri": "hoard://kafka/document/w", "sphere": "freelance"})
    assert asked.status_code == 404
    asked = client.get("/api/store/item_page", params={"uri": "hoard://kafka/document/w", "project": "p1"})
    assert asked.status_code == 404                         # a project alone is a scope too (personal + p1)


def test_item_page_infers_nothing_for_a_silenced_or_missing_item(client):
    store = client.app.state.store
    store.silence("hoard://kafka/document/w", scope=WORK)
    assert client.get("/api/store/item_page", params={"uri": "hoard://kafka/document/w"}).status_code == 404
    assert client.get("/api/store/item_page", params={"uri": "hoard://kafka/document/none"}).status_code == 404


def test_item_page_in_several_scopes_reveals_nothing(client, monkeypatch):
    """Visible in more than one scope: no scope is picked and the answer is the default scope's (here: missing), so
    nothing tells where else it lives; the page then shows its scope picker."""
    store = client.app.state.store
    monkeypatch.setattr(store, "item_scopes", lambda uri, as_of=None: [{"sphere": "work", "project": "p1", "world": None},
                                                                      {"sphere": "freelance", "project": None, "world": None}])
    answer = client.get("/api/store/item_page", params={"uri": "hoard://kafka/document/w"})
    assert answer.status_code == 404
    assert "work" not in answer.text and "freelance" not in answer.text and "p1" not in answer.text


def test_item_scopes_of_the_store(client):
    store = client.app.state.store
    assert store.item_scopes("hoard://kafka/document/w") == [{"sphere": "work", "project": "p1", "world": None}]
    assert store.item_scopes("hoard://kafka/document/d") == [{"sphere": "personal", "project": None, "world": None}]
    assert store.item_scopes("hoard://kafka/document/none") == []


def test_recall_route_dates(client):
    classic = client.post("/api/store/recall", json={"query": "tide"}).json()
    assert classic["hits"] and all("recorded_from" not in hit for hit in classic["hits"])
    dated = client.post("/api/store/recall", json={"query": "tide", "dates": True}).json()
    assert all(hit["recorded_from"] and "valid_from" in hit for hit in dated["hits"])
    paged = client.post("/api/store/recall", json={"query": "tide", "match": "text"}).json()
    assert all(hit["recorded_from"] for hit in paged["hits"])
    assert client.post("/api/store/recall", json={"query": "tide", "dates": "yes"}).status_code == 422


def test_open_relays_the_hub_answer(client, monkeypatch):
    asked = []

    def fake_fetch(url, body=None, *, method=None, timeout=5.0, headers=None):
        asked.append(url)
        return 200, {"ok": True, "url": "http://127.0.0.1:5200/#/documentos/d?p=3", "app": "kafka", "exact": True,
                     "state": "running", "action": "open", "secret": "not passed on"}

    monkeypatch.setattr("mopple_hoard.hoard_link._hubclient.fetch", fake_fetch)
    monkeypatch.setattr("mopple_hoard.hoard_link.family._hub", lambda: "http://hub.test")
    body = client.get("/api/store/open", params={"uri": "hoard://kafka/document/d", "locator": "page:3"}).json()
    assert asked == ["http://hub.test/api/open?uri=hoard%3A%2F%2Fkafka%2Fdocument%2Fd&locator=page%3A3"]
    assert body == {"ok": True, "url": "http://127.0.0.1:5200/#/documentos/d?p=3", "via": "hub", "app": "kafka",
                    "state": "running", "action": "open", "exact": True}


@pytest.mark.parametrize("answer,reason", [
    ((None, None), "hub_down"),
    ((404, {"ok": False, "error": "unknown_app"}), "unknown_app"),
    ((200, {"ok": True, "url": "javascript:alert(1)"}), "hub_status_200"),
])
def test_open_says_why_it_cannot(monkeypatch, answer, reason):
    monkeypatch.setattr("mopple_hoard.hoard_link._hubclient.fetch", lambda *a, **k: answer)
    assert _open.open_target("hoard://kafka/document/d") == {"ok": False, "reason": reason}
    assert _open.open_target("kafka/document/d") == {"ok": False, "reason": "bad_uri"}
