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


def test_eligible_vectors_keep_hybrid_mode_even_when_none_score(tmp_path):
    store = open_store(tmp_path, embedder=Embedder())
    store.put_item("hoard://fixture/note/other", "note", "Other", "x=0.0")
    for granularity in ("document", "passage"):
        result = store.recall_details("unmatched", granularity=granularity)
        assert (result["hits"], result["mode"], result["vector_status"]) == ([], "hybrid", "available")
        excluded = store.recall_details("unmatched", granularity=granularity, kinds=["task"])
        assert (excluded["hits"], excluded["mode"], excluded["vector_status"]) == (
            [], "text", "no_compatible_vectors",
        )


def test_top_partition_keeps_exact_ties_in_both_granularities(tmp_path, monkeypatch):
    monkeypatch.setattr(_vector_index, "_HEADS", (3, 5))
    store = open_store(tmp_path, embedder=Embedder())
    for name in ("f", "e", "d", "c", "b", "a"):
        store.put_item(f"hoard://fixture/note/{name}", "note", name, "x=0.5")
    query = ("fixture", 2, [1.0, 0.0])
    for search, args in ((_vector_index.nearest, ()), (_vector_index.nearest_passages, (1,))):
        with store._transaction() as conn:
            limited, compatible = search(conn, store.path, query, "1", (), 2, *args)
            all_hits, _ = search(conn, store.path, query, "1", (), 6, *args)
        assert compatible
        assert list(limited) == list(all_hits)[:2]
        assert [key if isinstance(key, str) else key[0] for key in limited] == [
            "hoard://fixture/note/a", "hoard://fixture/note/b",
        ]


def test_rewrite_of_a_vector_row_preserves_the_previous_read_snapshot(tmp_path):
    from struct import pack

    store = open_store(tmp_path, embedder=Embedder())
    store.put_item("hoard://fixture/note/a", "note", "First", "x=0.9")
    store.put_item("hoard://fixture/note/b", "note", "Second", "x=0.5")
    query = ("fixture", 2, [1.0, 0.0])

    def nearest(conn):
        hits, _ = _vector_index.nearest(conn, store.path, query, "1", (), 2)
        return list(hits)

    a, b = "hoard://fixture/note/a", "hoard://fixture/note/b"
    with store._transaction() as reader:
        assert nearest(reader) == [a, b]
        with store._transaction(write=True) as writer:
            writer.execute("UPDATE item_vecs SET vector = ? WHERE item_uri = ?", (pack("<ff", 0.1, 0.9), a))
        with store._transaction() as fresh_reader:
            assert nearest(fresh_reader) == [b, a]
        assert nearest(reader) == [a, b]
    with store._transaction() as fresh_reader:
        assert nearest(fresh_reader) == [b, a]


def test_deletion_reads_only_the_changed_vector_page(tmp_path):
    store = open_store(tmp_path, embedder=Embedder())
    for i in range(10):
        store.put_item(f"hoard://fixture/note/n{i}", "note", str(i), "x=0.5")
    with store._transaction(write=True) as writer:
        writer.execute("UPDATE item_vecs SET rowid = rowid + 512 WHERE item_uri LIKE '%n9'")
    query = ("fixture", 2, [1.0, 0.0])
    with store._transaction() as reader:
        hits, _ = _vector_index.nearest(reader, store.path, query, "1", (), 20)
    assert len(hits) == 10
    with store._transaction(write=True) as writer:
        writer.execute("DELETE FROM item_vecs WHERE item_uri LIKE '%n9'")
    statements = []
    with store._transaction() as reader:
        reader.set_trace_callback(statements.append)
        hits, _ = _vector_index.nearest(reader, store.path, query, "1", (), 20)
    assert len(hits) == 9
    vector_reads = [sql for sql in statements if "v.vector FROM" in sql]
    assert len(vector_reads) == 1
    assert "BETWEEN 512 AND 767" in vector_reads[0]



def test_opening_a_legacy_store_initializes_marks_for_its_existing_vectors(tmp_path, monkeypatch):
    from mopple_hoard.store import _migrations

    with monkeypatch.context() as legacy:
        legacy.setattr(_migrations, "_VECTOR_INDEX", "")
        old = open_store(tmp_path, embedder=Embedder())
        old.put_item("hoard://fixture/note/a", "note", "Existing vector", "x=0.8")
        old.add_document("hoard://fixture/document/a", "Existing document", None,
                         [{"locator": "one", "text": "x=0.9"}])
    upgraded = open_store(tmp_path, embedder=Embedder())
    query = ("fixture", 2, [1.0, 0.0])
    with upgraded._transaction() as conn:
        hits, compatible = _vector_index.nearest(conn, upgraded.path, query, "1", (), 20)
    assert compatible
    assert list(hits) == ["hoard://fixture/document/a", "hoard://fixture/note/a"]


def test_an_index_refresh_does_not_hold_the_registry_lock(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    first = open_store(tmp_path / "first", embedder=Embedder())
    second = open_store(tmp_path / "second", embedder=Embedder())
    for store in (first, second):
        store.put_item("hoard://fixture/note/a", "note", "Fixture", "x=0.8")
    started, release = Event(), Event()
    refresh = _vector_index._Space.refresh
    blocked = _vector_index._cached_space(first.path, "fixture", 2)

    def pause(self, conn, model, dim):
        if self is blocked:
            started.set()
            assert release.wait(timeout=10)
        refresh(self, conn, model, dim)

    monkeypatch.setattr(_vector_index._Space, "refresh", pause)
    query = ("fixture", 2, [1.0, 0.0])

    def read(store):
        with store._transaction() as conn:
            return _vector_index.nearest(conn, store.path, query, "1", (), 1)

    with ThreadPoolExecutor(max_workers=2) as threads:
        pending = threads.submit(read, first)
        try:
            assert started.wait(timeout=5)
            assert threads.submit(read, second).result(timeout=5)[1]
        finally:
            release.set()
        assert pending.result(timeout=5)[1]
