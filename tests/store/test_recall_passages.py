"""Passage recall: the fragments themselves are ranked, capped per document, and repeated text is listed once."""
import pytest

from mopple_hoard.store import open_store

TIDES, MANUAL, COPY = "hoard://mopple/document/tides", "hoard://mopple/document/manual", "hoard://mopple/document/copy"
NOTE = "hoard://mopple/note/a"


class Embedder:
    """Texts with 'near' point with the query, the rest almost across it."""

    def embed_texts(self, texts, *, kind):
        return {"ok": True, "model": "fixture", "dim": 2,
                "vectors": [[1.0, 0.0] if "near" in t else [0.1, 0.995] for t in texts]}

    def embed_query(self, text):
        return {"ok": True, "model": "fixture", "dim": 2, "vector": [1.0, 0.0]}


def _book(store, uri, title, pages, **kw):
    store.add_document(uri, title, None, [{"locator": f"p{n}", "text": text} for n, text in enumerate(pages, 1)], **kw)


def test_two_passages_of_one_document_are_both_listed(tmp_path):
    store = open_store(tmp_path)
    _book(store, TIDES, "Harbour book", ["tide tables of the north", "nothing here", "spring tide and neap tide"])
    found = store.recall_details("tide", granularity="passage")
    assert found["granularity"] == "passage"
    assert [(h["uri"], h["locator"]) for h in found["hits"]] == [(TIDES, "p3"), (TIDES, "p1")]
    assert all(h["chunk_uri"] and h["also_in"] == [] for h in found["hits"])
    assert "tide" in found["hits"][0]["snippet"]
    # The document recall still names the document once.
    assert [h["uri"] for h in store.recall("tide")] == [TIDES]


def test_a_document_lists_no_more_than_its_cap(tmp_path):
    store = open_store(tmp_path)
    _book(store, TIDES, "Harbour book", [f"tide page {n}" for n in range(6)])
    _book(store, MANUAL, "Manual", ["one tide only"])
    hits = store.recall("tide", granularity="passage")
    assert [h["uri"] for h in hits].count(TIDES) == 2 and MANUAL in [h["uri"] for h in hits]
    assert [h["uri"] for h in store.recall("tide", granularity="passage", per_document=4)].count(TIDES) == 4
    assert len(store.recall("tide", granularity="passage", per_document=4, limit=3)) == 3


def test_the_same_passage_in_two_documents_is_one_hit(tmp_path):
    store = open_store(tmp_path)
    _book(store, TIDES, "Harbour book", ["The  tide\nrises twice a day", "other words"])
    _book(store, COPY, "Copied book", ["The tide rises   twice a day"])
    hits = store.recall("tide", granularity="passage")
    assert len(hits) == 1
    other = hits[0]["also_in"]
    assert len(other) == 1 and {hits[0]["uri"], other[0]["uri"]} == {TIDES, COPY}
    assert other[0]["locator"] == "p1" and other[0]["chunk_uri"] and other[0]["title"]


def test_items_without_fragments_are_units_and_documents_speak_through_fragments(tmp_path):
    store = open_store(tmp_path)
    store.put_item(NOTE, "note", "Tide note", text="the tide comes in")
    _book(store, TIDES, "Tide book", ["water rises at the moon", "tide charts"])
    hits = store.recall("tide", granularity="passage")
    assert {(h["uri"], h["chunk_uri"] is None) for h in hits} == {(NOTE, True), (TIDES, False)}
    assert [h["locator"] for h in hits if h["uri"] == TIDES] == ["p2"]       # not the title: a passage


def test_scope_kind_and_app_filters_hold(tmp_path):
    store = open_store(tmp_path)
    _book(store, TIDES, "Harbour book", ["tide tables"])
    _book(store, MANUAL, "Work manual", ["tide tables"], scope={"sphere": "work"})
    assert [h["uri"] for h in store.recall("tide", granularity="passage")] == [TIDES]
    assert [h["uri"] for h in store.recall("tide", {"sphere": "work"}, granularity="passage")] == [MANUAL]
    assert store.recall("tide", kinds=["note"], granularity="passage") == []
    assert store.recall("tide", granularity="passage", source_app="other") == []


def test_meaning_finds_the_passage_and_weak_meaning_is_pruned(tmp_path):
    store = open_store(tmp_path, embedder=Embedder())
    _book(store, TIDES, "Harbour book", ["index of pages", "near: when the water rises and falls", "far away"])
    found = store.recall_details("sea level", granularity="passage")
    assert found["mode"] == "hybrid"
    assert [(h["uri"], h["locator"]) for h in found["hits"]] == [(TIDES, "p2")]
    assert found["hits"][0]["snippet"].startswith("near")
    assert [s["signal"] for s in found["hits"][0]["why"]["signals"]] == ["vector"]
    assert found["pruned"] >= 1


def test_without_numpy_the_passage_search_by_meaning_agrees(tmp_path, monkeypatch):
    from mopple_hoard.store import _vector_index
    store = open_store(tmp_path, embedder=Embedder())
    _book(store, TIDES, "Harbour book", ["index of pages", "near: when the water rises", "near: and falls again"])
    fast = store.recall("water level", granularity="passage")
    monkeypatch.setattr(_vector_index, "available", lambda: False)
    slow = store.recall("water level", granularity="passage")
    assert [(h["uri"], h["locator"]) for h in slow] == [(h["uri"], h["locator"]) for h in fast]
    assert len(fast) == 2


def test_document_mode_is_the_default_and_unchanged(tmp_path):
    store = open_store(tmp_path)
    _book(store, TIDES, "Harbour book", ["tide tables", "tide charts"])
    default = store.recall_details("tide", as_of="2030-01-01")
    assert default == store.recall_details("tide", as_of="2030-01-01", granularity="document", per_document=5)
    assert "granularity" not in default and "chunk_uri" not in default["hits"][0]


def test_bad_arguments_are_refused(tmp_path):
    store = open_store(tmp_path)
    with pytest.raises(ValueError):
        store.recall("tide", granularity="sentence")
    with pytest.raises(ValueError):
        store.recall("tide", granularity="passage", per_document=0)
    assert store.recall_details("   ", granularity="passage")["hits"] == []

def test_the_http_route_takes_the_mode(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from mopple_hoard.store.routes import router
    app = FastAPI()
    app.state.store = open_store(tmp_path)
    app.include_router(router)
    _book(app.state.store, TIDES, "Harbour book", ["tide tables", "tide charts", "tide clocks"])
    with TestClient(app) as client:
        found = client.post("/api/store/recall", json={"query": "tide", "granularity": "passage", "per_document": 3})
        assert found.status_code == 200 and found.json()["granularity"] == "passage"
        assert len(found.json()["hits"]) == 3
        assert len(client.post("/api/store/recall", json={"query": "tide"}).json()["hits"]) == 1
        assert client.post("/api/store/recall", json={"query": "tide", "granularity": "x"}).status_code == 422
