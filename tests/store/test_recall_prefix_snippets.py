"""The snippets of a prefix search are read with one text query per batch instead of one per row: the answer must be
the same as with the per-row reading it replaced.

The reference below is the previous ``_recall._snippets``; it reads a snippet with ``rowid IN (...)``, which makes
SQLite run the text query once per row.
"""
import pytest

from mopple_hoard.store import _recall
from test_recall_equivalence import AS_OF, build

PREFIX_CASES = [
    ("harb lig", "all"),
    ("harb lig", "text"),
    ("harbour li", "phrase"),
    ("tid", "all"),
    ("wint gard pla", "text"),
    ("the harb", "all"),
    ("ri sto", "text"),
    ("zzz unkn", "all"),
]


def _per_row(conn, index, column, match, rowids):
    found = {}
    for begin in range(0, len(rowids), 500):
        part = rowids[begin:begin + 500]
        found.update(conn.execute(f"""
            SELECT rowid, snippet({index}, {column}, '', '', ' … ', 24) FROM {index}
            WHERE {index} MATCH ? AND rowid IN ({','.join('?' * len(part))})
        """, (match, *part)).fetchall())
    return found


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return build(tmp_path_factory.mktemp("prefix-snippets"))


@pytest.mark.parametrize("index, column", [("items_fts", -1), ("chunks_fts", 0)])
@pytest.mark.parametrize("match", ['"harb"*', '"harb"* AND "lig"*', '"tid"* OR "riv"*', '"harbour" + "li"*', '"zzz"*',
                                   '"tide"', '"harbour" OR "light"'])
def test_snippets_are_the_same_as_row_by_row(store, index, column, match):
    with store._transaction() as conn:
        rowids = [row[0] for row in conn.execute(f"SELECT rowid FROM {index} ORDER BY rowid DESC")]
        # Unordered, with repeats and with rows the query does not match (more than one batch on a large index).
        rowids = rowids[::2] + rowids[1::7] + rowids[:5] + [10 ** 9]
        expected = _per_row(conn, index, column, match, rowids)
        assert _recall._snippets(conn, index, column, match, rowids) == expected
        assert _recall._snippets(conn, index, column, match, []) == {}


@pytest.mark.parametrize("granularity", ["document", "passage"])
@pytest.mark.parametrize("query, match", PREFIX_CASES)
def test_prefix_answers_are_the_same_as_row_by_row(store, monkeypatch, granularity, query, match):
    kw = dict(limit=500, as_of=AS_OF, offset=0, match=match, prefix=True, granularity=granularity)
    now = store.recall_details(query, **kw)
    monkeypatch.setattr(_recall, "_snippets", _per_row)
    before = store.recall_details(query, **kw)
    assert now == before
    assert [hit["snippet"] for hit in now["hits"]] == [hit["snippet"] for hit in before["hits"]]
