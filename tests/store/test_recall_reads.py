"""Recall reads the rows it already knows by key, in one query, and an existing store gains the index for it."""
import sqlite3

from mopple_hoard.store import open_store
from mopple_hoard.store._recall import _filters
from mopple_hoard.store._records import keyed, payloads, record

A, B, C = "hoard://mopple/note/a", "hoard://darwin/source/b", "hoard://mopple/note/c"
VALID = "2026-12-01T00:00:00+00:00"


def _store(tmp_path):
    store = open_store(tmp_path)
    store.put_item(A, "note", "A", text="alpha", valid_from="2026-01-01")
    store.put_item(B, "source", "B", text="beta", valid_from="2026-01-01")
    store.put_item(C, "note", "C", text="gamma", scope={"world": "w1"}, valid_from="2026-01-01")
    return store


def test_keyed_reads_each_known_uri_once_and_applies_the_filter(tmp_path):
    store = _store(tmp_path)
    where, params = _filters(("personal", "", ""), ("note",), VALID, None)
    with store._transaction() as conn:
        found = keyed(conn, "items", [A, B, C, "hoard://mopple/note/missing"], where, params, "i.uri", "i")
        assert [row["uri"] for row in found] == [A]
        assert keyed(conn, "items", [], where, params, "i.uri", "i") == []
        rows = {row["uri"]: row for row in keyed(conn, "items", [B, A])}
        assert set(rows) == {A, B} and rows[A]["text"] == "alpha"
        # A record built from the batched sources is the one built row by row.
        sources = payloads(conn, rows.values())
        assert record(conn, rows[A], ("meta",), sources) == record(conn, rows[A], ("meta",))


def test_an_existing_store_gains_the_recall_index_when_opened(tmp_path):
    _store(tmp_path)
    with sqlite3.connect(tmp_path / "mopple.db") as conn:           # as a store written before the index existed
        conn.execute("DROP INDEX items_recall_filter")
        conn.execute("DELETE FROM store_migrations WHERE version = 4")
    conn.close()
    store = open_store(tmp_path)
    where, params = _filters(("personal", "", ""), ("source",), VALID, "darwin")
    with store._transaction() as conn:
        assert conn.execute("SELECT 1 FROM store_migrations WHERE version = 4").fetchone()
        plan = " ".join(row[-1] for row in conn.execute(
            f"EXPLAIN QUERY PLAN SELECT i.uri FROM json_each(?) AS k CROSS JOIN items AS i ON i.uri = k.value "
            f"WHERE {where}", ("[]", *params)))
        assert "COVERING INDEX items_recall_filter" in plan
    assert [hit["uri"] for hit in store.recall("beta", source_app="darwin")] == [B]

def test_the_bench_records_a_copy_and_finds_no_difference_with_itself(tmp_path, capsys):
    import json
    from mopple_hoard.store import bench
    _store(tmp_path / "data")
    (tmp_path / "queries.txt").write_text("alpha\nbeta gamma\n", encoding="utf-8")
    args = ["record", str(tmp_path / "data"), str(tmp_path / "run.json"), "--queries", str(tmp_path / "queries.txt"),
            "--app", "darwin", "--scope", '{"world": "w1"}']
    assert bench.main(args) == 0
    run = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    assert len(run["cases"]) == 2 * 3 * 3 * 2 and run["cases"]["document|10|filtered|beta gamma"]["hits"][0][0] == B
    assert bench.main(["compare", str(tmp_path / "run.json"), str(tmp_path / "run.json")]) == 0
    assert "hits or order differ in 0, whole answer differs in 0" in capsys.readouterr().out