from contextlib import closing
import sqlite3

import pytest

from mopple_hoard.store import open_store

NOTE = "hoard://mopple/note/tides"
DOC = "hoard://mopple/document/charts"
RELATED = "hoard://mopple/note/related"


class Embedder:
    def __init__(self, model="fixture-v1"):
        self.model = model
        self.batches = []

    def embed_texts(self, texts, *, kind):
        assert kind == "document"
        self.batches.append(len(texts))
        vectors = [[1.0, 0.0] if "current" in s or "waterflow" in s else [-1.0, 0.0] for s in texts]
        return {"ok": True, "model": self.model, "dim": 2, "vectors": vectors}

    def embed_query(self, text):
        return {"ok": True, "model": self.model, "dim": 2, "vector": [1.0, 0.0]}


def test_hybrid_fusion_with_chunk_and_graph_evidence(tmp_path):
    embedder = Embedder()
    store = open_store(tmp_path, embedder=embedder)
    store.put_item(NOTE, "note", "Ocean current", text="currents")
    store.add_document(DOC, "Chart", {"url": "fixture"}, [
        {"locator": "p.1", "text": "adjacent land"},
        {"locator": "p.2", "text": "waterflow at sea"},
    ])
    store.put_item(RELATED, "note", "Wind table")
    store.link(NOTE, RELATED, "derived_from")
    store.put_item("hoard://mopple/note/hidden", "note", "Ocean current", scope={"world": "novel"})
    response = store.recall_details("current")
    assert response["mode"] == "hybrid" and response["vector_status"] == "available"
    assert [hit["uri"] for hit in response["hits"]] == [NOTE, DOC, RELATED]
    hits = {hit["uri"]: hit for hit in response["hits"]}
    assert {signal["signal"] for signal in hits[NOTE]["why"]["signals"]} == {"text", "vector"}
    assert hits[DOC]["locator"] == "p.2"
    assert hits[DOC]["source"] == {"url": "fixture"}
    assert hits[DOC]["snippet"] == "waterflow at sea"
    assert hits[DOC]["why"]["signals"][0]["model"] == "fixture-v1"
    assert hits[RELATED]["why"]["signals"][0]["via"] == NOTE
    assert hits[RELATED]["why"]["signals"][0]["rel"] == "derived_from"
    assert store.recall("current", kinds=["document"])[0]["uri"] == DOC
    store.silence(RELATED)
    assert RELATED not in [hit["uri"] for hit in store.recall("current")]


def test_model_dimension_matching_batches_and_content_invalidation(tmp_path):
    embedder = Embedder()
    store = open_store(tmp_path, embedder=embedder)
    store.add_document(DOC, "Chart", "fixture", [
        {"locator": str(i), "text": "waterflow"} for i in range(129)
    ])
    assert embedder.batches == [64, 64, 2]
    with closing(sqlite3.connect(store.path)) as conn:
        assert conn.execute(
            "SELECT DISTINCT model, dim, typeof(vector), length(vector) FROM chunk_vecs"
        ).fetchone() == ("fixture-v1", 2, "blob", 8)

    other_model = open_store(tmp_path, embedder=Embedder("fixture-v2"))
    assert other_model.recall_details("waterflow")["vector_status"] == "no_compatible_vectors"
    assert other_model.recall("waterflow")[0]["why"]["mode"] == "text"

    class DifferentDimension(Embedder):
        def embed_query(self, text):
            return {"ok": True, "model": self.model, "dim": 3, "vector": [1, 0, 0]}

    mismatched_dim = open_store(tmp_path, embedder=DifferentDimension())
    assert mismatched_dim.recall_details("waterflow")["vector_status"] == "no_compatible_vectors"
    store.put_item(NOTE, "note", "Ocean current")
    assert NOTE in [hit["uri"] for hit in store.recall("waterflow")]
    no_embedder = open_store(tmp_path)
    no_embedder.put_item(NOTE, "note", "Updated title")
    no_embedder.add_document(DOC, "Chart", "fixture", [{"locator": "new", "text": "silt"}])
    assert store.recall("waterflow") == []


@pytest.mark.parametrize("outcome, status", [
    ({"ok": False, "kind": "no_model"}, "no_model"),
    ({"ok": True, "model": "fixture-v1", "dim": 2, "vector": [float("inf"), 0]},
     "embedding_unavailable"),
    (RuntimeError("offline"), "embedding_unavailable"),
])
def test_unavailable_embeddings_keep_fts(outcome, status, tmp_path):
    class Unavailable(Embedder):
        def embed_query(self, text):
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    store = open_store(tmp_path, embedder=Unavailable())
    store.put_item(NOTE, "note", "Ocean current")
    response = store.recall_details("current")
    assert response["mode"] == "text" and response["vector_status"] == status
    assert response["hits"][0]["why"]["signals"] == [{"signal": "text"}]
