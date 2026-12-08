"""What was saved without a model gets its vector later, in batches."""
from mopple_hoard.store import open_store
from mopple_hoard.store._filler import Filler


CHUNKS = [{"locator": "p.1", "text": "waterflow on a chart"}, {"locator": "p.2", "text": "depths"}]


class Embedder:
    def __init__(self, model="fixture-v1"):
        self.model = model

    def embed_texts(self, texts, *, kind):
        return {"ok": True, "model": self.model, "dim": 2,
                "vectors": [[1.0, 0.0] if "waterflow" in text else [-1.0, 0.0] for text in texts]}

    def embed_query(self, text):
        return {"ok": True, "model": self.model, "dim": 2, "vector": [1.0, 0.0]}


def _loaded_without_a_model(tmp_path):
    plain = open_store(tmp_path)
    plain.put_item("hoard://mopple/note/tides", "note", "Ocean current", text="currents move water")
    plain.put_item("hoard://mopple/note/blank", "note", "", text="")
    plain.put_item("hoard://mopple/brain-record/1", "brain-record", "raw row", text="kept for the way back")
    plain.add_document("hoard://mopple/document/charts", "Charts", "fixture", CHUNKS)
    return plain


def test_items_and_fragments_saved_without_a_model_are_embedded_in_batches(tmp_path):
    plain = _loaded_without_a_model(tmp_path)
    assert plain.embed_missing() == {"status": "no_model", "embedded": 0}
    before = plain.vector_coverage()
    assert before["items"] == {"with_text": 3, "by_model": {}} and before["chunks"] == {"with_text": 2, "by_model": {}}

    store = open_store(tmp_path, embedder=Embedder())
    first = store.embed_missing(limit=3)
    assert first == {"status": "available", "model": "fixture-v1", "dim": 2, "embedded": 3}
    assert store.embed_missing(limit=3)["embedded"] == 2
    assert store.embed_missing(limit=3)["embedded"] == 0
    after = store.vector_coverage()
    assert after["items"]["by_model"] == {"fixture-v1:2": 3} and after["chunks"]["by_model"] == {"fixture-v1:2": 2}
    assert store.recall_details("waterflow")["hits"]


def test_a_new_model_gets_its_own_vectors_and_the_old_ones_stay(tmp_path):
    _loaded_without_a_model(tmp_path)
    open_store(tmp_path, embedder=Embedder()).embed_missing()
    newer = open_store(tmp_path, embedder=Embedder("fixture-v2"))
    assert newer.embed_missing()["embedded"] == 5
    assert newer.vector_coverage()["chunks"]["by_model"] == {"fixture-v1:2": 2, "fixture-v2:2": 2}


def test_the_filler_reports_when_everything_has_a_vector(tmp_path):
    _loaded_without_a_model(tmp_path)
    store = open_store(tmp_path, embedder=Embedder())
    filler = Filler(lambda: store, batch=10)
    assert filler.step()["embedded"] == 5 and filler.state["status"] == "available"
    assert filler.step()["embedded"] == 0 and filler.state == {"status": "complete", "embedded": 5, "model": "fixture-v1", "dim": 2, "error": None}
    broken = Filler(lambda: 1 / 0)
    assert broken.step() == {"status": "error", "embedded": 0} and "ZeroDivisionError" in broken.state["error"]
