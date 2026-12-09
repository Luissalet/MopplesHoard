"""What moves a hit besides matching: meaning alone has to be close, use raises or lowers, age lowers a little."""
from mopple_hoard.store import open_store
from mopple_hoard.store import _recall

A, B, FAR = "hoard://mopple/note/a", "hoard://mopple/note/b", "hoard://mopple/note/far"


class Embedder:
    """Texts with 'near' point with the query, 'far' ones almost across it."""

    def embed_texts(self, texts, *, kind):
        return {"ok": True, "model": "fixture", "dim": 2,
                "vectors": [[1.0, 0.0] if "near" in t else [0.1, 0.995] for t in texts]}

    def embed_query(self, text):
        return {"ok": True, "model": "fixture", "dim": 2, "vector": [1.0, 0.0]}


def test_a_hit_found_only_by_weak_meaning_is_left_out(tmp_path):
    store = open_store(tmp_path, embedder=Embedder())
    store.put_item(A, "note", "near thing", text="tide tables")
    store.put_item(FAR, "note", "far thing", text="unrelated")
    found = store.recall_details("tide")
    assert [h["uri"] for h in found["hits"]] == [A] and found["pruned"] == 1
    assert [h["uri"] for h in store.recall("unrelated")] == [FAR, A]          # the words match: it stays


def test_use_reorders_equal_matches_and_says_why(tmp_path):
    store = open_store(tmp_path)
    store.put_item(A, "note", "Tide tables", text="harbour", valid_from="2026-01-01")
    store.put_item(B, "note", "Tide tables", text="harbour", valid_from="2026-01-01")
    assert [h["uri"] for h in store.recall("tide")] == [A, B]
    for n in range(3):
        store.log_usage("agent", B, "helpful", idempotency_key=f"h{n}")
    store.log_usage("agent", A, "unhelpful", idempotency_key="u0")
    store.log_usage("agent", A, "opened", idempotency_key="o0")               # not a judgement
    hits = store.recall("tide")
    assert [h["uri"] for h in hits] == [B, A]
    assert hits[0]["why"]["trust"] == round((3 + 2) / (3 + 4), 3) and hits[1]["why"]["trust"] == round(2 / 5, 3)
    assert hits[0]["why"]["weight"] > 1 > hits[1]["why"]["weight"]


def test_age_lowers_a_little_and_never_hides(tmp_path):
    store = open_store(tmp_path)
    store.put_item(A, "note", "Tide tables", text="harbour", valid_from="2016-01-01")
    store.put_item(B, "note", "Tide tables", text="harbour", valid_from="2026-11-01")
    hits = store.recall("tide", as_of="2026-12-01")
    assert [h["uri"] for h in hits] == [B, A]
    assert 1 - _recall.DECAY_SPAN <= hits[1]["why"]["weight"] < hits[0]["why"]["weight"] <= 1

def test_a_document_cites_the_passage_of_the_signal_that_ranked_it_higher(tmp_path):
    doc = "hoard://mopple/document/tides"
    store = open_store(tmp_path, embedder=Embedder())
    store.put_item(A, "note", "tide tide tide", text="tide tide far words")
    store.add_document(doc, "Harbour book", None, [
        {"locator": "p1", "text": "tide far index of pages"},
        {"locator": "p2", "text": "near: when the water rises and falls"},
    ])
    hits = {h["uri"]: h for h in store.recall("tide")}
    # By words the note comes first and the book second; by meaning the book is first, for its second page.
    assert hits[doc]["locator"] == "p2" and hits[doc]["snippet"].startswith("near")
    assert [s["signal"] for s in hits[doc]["why"]["signals"]] == ["text", "vector"]
    plain = open_store(tmp_path / "plain")
    plain.add_document(doc, "Harbour book", None, [
        {"locator": "p1", "text": "tide far index of pages"},
        {"locator": "p2", "text": "near: when the water rises and falls"},
    ])
    assert plain.recall("tide")[0]["locator"] == "p1"
