"""The in-memory matrix behind the search by meaning follows what is written to the store."""
import pytest

from mopple_hoard.store import _vector_index, open_store

pytest.importorskip("numpy")


class Embedder:
    """Texts carry their own direction: ``x=0.9`` gives the vector [0.9, sqrt(1 - 0.81)]."""
    model = "fixture"

    def _vector(self, text):
        x = float(text.split("x=")[1].split()[0]) if "x=" in text else 0.0
        return [x, max(0.0, 1 - x * x) ** 0.5]

    def embed_texts(self, texts, *, kind):
        return {"ok": True, "model": self.model, "dim": 2, "vectors": [self._vector(t) for t in texts]}

    def embed_query(self, text):
        return {"ok": True, "model": self.model, "dim": 2, "vector": [1.0, 0.0]}


def _dense(store, **kw):
    return [h["uri"].rsplit("/", 1)[1] for h in store.recall_details("zzz", **kw)["hits"]]


def test_the_matrix_follows_new_changed_and_removed_vectors(tmp_path):
    store = open_store(tmp_path, embedder=Embedder())
    store.put_item("hoard://mopple/note/far", "note", "far", text="x=0.5")
    store.put_item("hoard://mopple/note/near", "note", "near", text="x=0.9")
    assert _dense(store) == ["near", "far"]
    store.put_item("hoard://mopple/note/nearest", "note", "nearest", text="x=1.0")
    assert _dense(store)[0] == "nearest"                                   # appended without a rebuild
    store.put_item("hoard://mopple/note/far", "note", "far", text="x=0.99")
    assert _dense(store)[:2] == ["nearest", "far"]                         # a rewritten vector replaces the old one
    store.silence("hoard://mopple/note/nearest")
    assert _dense(store)[0] == "far"


def test_a_narrow_filter_still_finds_its_items_past_the_first_window(tmp_path):
    store = open_store(tmp_path, embedder=Embedder())
    for n in range(300):
        store.put_item(f"hoard://mopple/note/n{n:03d}", "note", f"n{n}", text="x=0.9")
    store.put_item("hoard://mopple/task/only", "task", "only", text="x=0.2")
    assert _dense(store, kinds=["task"]) == ["only"]


def test_equal_scores_keep_the_order_of_the_uris(tmp_path):
    store = open_store(tmp_path, embedder=Embedder())
    for name in ("c", "a", "b"):
        store.put_item(f"hoard://mopple/note/{name}", "note", name, text="x=0.5")
    assert _dense(store) == ["a", "b", "c"]
    _vector_index.forget(store.path)
    assert _dense(store) == ["a", "b", "c"]
