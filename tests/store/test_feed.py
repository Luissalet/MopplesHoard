"""The feed the Hub's search index reads: the whole store backwards, then only what is new, with the text of each item."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mopple_hoard.store import open_store
from mopple_hoard.store.routes import router

WORK = {"sphere": "work", "project": "p1"}


@pytest.fixture
def client(tmp_path):
    app = FastAPI()
    app.state.store = open_store(tmp_path)
    app.include_router(router)
    with TestClient(app) as test_client:
        yield test_client


def _walk(client):
    got, cursor = [], None
    for _ in range(20):
        page = client.get("/api/store/feed", params={"limit": 2, **({"before": cursor} if cursor else {})}).json()
        got += page["items"]
        if not page["more"]:
            return got
        cursor = page["next"]
    raise AssertionError("the feed does not end")


def test_the_whole_store_then_what_is_new(client):
    store = client.app.state.store
    for i in range(5):
        store.put_item(f"hoard://links/link/{i}", "link", f"Página {i}", f"Texto de la página {i}", scope=WORK if i == 1 else None)
    store.put_item("hoard://mopple/refresh/kafka", "refresh-status", "Refresh status: kafka", "")
    got = _walk(client)
    assert [i["title"] for i in got] == [f"Página {i}" for i in (4, 3, 2, 1, 0)] and got[0]["text"] == "Texto de la página 4" and got[0]["app"] == "links"
    assert got[3]["project"] == "p1"                                       # every scope: the index answers only the person
    cursor = client.get("/api/store/feed", params={"limit": 1}).json()["newest"]
    assert client.get("/api/store/feed", params={"after": cursor}).json() == {"items": [], "more": False, "next": None, "gone": []}
    store.add_document("hoard://kafka/document/d", "Tablas", None, [{"locator": "page:3", "text": "Marea a mediodía"}, {"locator": "page:4", "text": "Marea baja"}])
    store.silence("hoard://links/link/0")
    news = client.get("/api/store/feed", params={"after": cursor}).json()
    assert [(i["title"], i["text"]) for i in news["items"]] == [("Tablas", "Marea a mediodía\nMarea baja")] and news["gone"] == ["hoard://links/link/0"] and not news["more"]
    assert len(client.get("/api/store/feed", params={"only": "uris"}).json()["uris"]) == 5
    assert client.get("/api/store/feed", params={"after": "|"}).status_code == 422
