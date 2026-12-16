"""Maintain a model's normalized vectors in key order for dense recall."""

from __future__ import annotations

from bisect import bisect_left
import threading

from ._records import keyed

try:
    import numpy as np
except ImportError:  # SQLite recall still works without NumPy.
    np = None

_TABLES = ("item_vecs", "chunk_vecs")
_PAGE_SIZE = 256
_MIN_SCORE = 1e-8
#: Best scored rows checked against the filter before walking every item it lets through. A document with many
#: fragments, or a filter that leaves out part of the store, takes the second step.
_HEADS = (512, 4096)
_ROWS = {
    "item_vecs": """SELECT v.item_uri, '', v.vector FROM item_vecs AS v NOT INDEXED
                    WHERE v.rowid BETWEEN ? AND ? AND v.model = ? AND v.dim = ?""",
    "chunk_vecs": """SELECT c.document_uri, c.uri, v.vector FROM chunk_vecs AS v NOT INDEXED
                     JOIN chunks AS c ON c.uri = v.item_uri
                     WHERE v.rowid BETWEEN ? AND ? AND v.model = ? AND v.dim = ?""",
}


class _Space:
    def __init__(self, dim: int):
        self.lock = threading.Lock()
        self.keys: tuple[tuple[str, str], ...] = ()
        self.matrix = np.empty((0, dim), dtype=np.float32)
        self.pages: dict[tuple[str, int], tuple[int, set[tuple[str, str]]]] = {}

    def refresh(self, conn, model: str, dim: int) -> None:
        marks = {(table, page): revision for table, page, revision in conn.execute(
            "SELECT vector_table, page, revision FROM vector_index_pages WHERE model = ? AND dim = ?",
            (model, dim),
        )}
        changed = {key for key, revision in marks.items() if key not in self.pages or self.pages[key][0] != revision}
        removed_pages = self.pages.keys() - marks.keys()
        if not changed and not removed_pages:
            return

        obsolete = set()
        vectors = {}
        pages = self.pages.copy()
        for key in changed | removed_pages:
            if key in pages:
                obsolete.update(pages.pop(key)[1])
            if key in marks:
                table, page = key
                start = page * _PAGE_SIZE
                rows = {(uri, chunk): blob for uri, chunk, blob in conn.execute(
                    _ROWS[table], (start, start + _PAGE_SIZE - 1, model, dim),
                )}
                pages[key] = marks[key], set(rows)
                vectors.update(rows)

        new_keys = sorted(vectors)
        fresh = np.frombuffer(b"".join(vectors[key] for key in new_keys), dtype="<f4").reshape(-1, dim)
        fresh = fresh.astype(np.float32, copy=True)
        norms = np.linalg.norm(fresh, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        fresh /= norms

        additions = [key for key in new_keys if key not in obsolete]
        deletions = sorted(obsolete - vectors.keys())
        old_size = len(self.keys)
        new_size = old_size + len(additions) - len(deletions)
        if len(additions) + len(deletions) > 4 or new_size > len(self.matrix):
            # For a bulk change, move each surviving row at most once.
            surviving = [(key, index) for index, key in enumerate(self.keys) if key not in obsolete]
            combined = [(key, index, False) for key, index in surviving]
            combined.extend((key, index, True) for index, key in enumerate(new_keys))
            combined.sort()
            matrix = np.empty((max(new_size, 8, new_size * 5 // 4), dim), dtype=np.float32)
            for index, (_, source, is_fresh) in enumerate(combined):
                matrix[index] = (fresh if is_fresh else self.matrix)[source]
            keys = tuple(row[0] for row in combined)
        else:
            matrix = self.matrix
            keys = list(self.keys)
            for key in reversed(deletions):
                pos = bisect_left(keys, key)
                matrix[pos:len(keys) - 1] = matrix[pos + 1:len(keys)]
                del keys[pos]
            for key in additions:
                pos = bisect_left(keys, key)
                matrix[pos + 1:len(keys) + 1] = matrix[pos:len(keys)]
                keys.insert(pos, key)
            for key, vector in zip(new_keys, fresh):
                matrix[bisect_left(keys, key)] = vector
            keys = tuple(keys)
        self.matrix, self.keys, self.pages = matrix, keys, pages


_spaces: dict[tuple[str, str, int], _Space] = {}
_lock = threading.Lock()


def available() -> bool:
    return np is not None


def forget(path=None) -> None:
    """Drop the matrices of one database, or all of them."""
    with _lock:
        if path is None:
            _spaces.clear()
        else:
            for key in [key for key in _spaces if key[0] == str(path)]:
                del _spaces[key]


def _cached_space(path, model: str, dim: int) -> _Space:
    key = (str(path), model, dim)
    with _lock:
        space = _spaces.get(key)
        if space is None:
            space = _spaces[key] = _Space(dim)
    return space


def _space(conn, path, model: str, dim: int) -> _Space:
    space = _cached_space(path, model, dim)
    with space.lock:
        space.refresh(conn, model, dim)
    return space


def _scores(conn, path, query_vector):
    model, dim, vector = query_vector
    query = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(query))
    space = _cached_space(path, model, dim)
    with space.lock:
        space.refresh(conn, model, dim)
        keys = space.keys
        scores = space.matrix[:len(keys)] @ (query / norm) if keys and norm else None
    return keys, scores


def _head(scores, size):
    """The best ``size`` rows in order, and whether they are every row with a score."""
    indices = np.flatnonzero(scores >= _MIN_SCORE)
    whole = len(indices) <= size
    if not whole:
        positive = scores[indices]
        boundary = np.partition(positive, -size)[-size]
        indices = indices[positive >= boundary]
    return indices[np.argsort(-scores[indices], kind="stable")][:size], whole


def _eligible(conn, where, params, columns):
    return conn.execute(f"SELECT {columns} FROM items AS i INDEXED BY items_recall_filter WHERE {where}", params)


def _take(keys, scores, order, eligible, count, per_document):
    dense = {}
    taken = {}
    for i in order:
        uri, chunk = keys[i]
        if uri not in eligible:
            continue
        if per_document is None:
            dense.setdefault(uri, (chunk or None, float(scores[i])))
        elif (chunk or not eligible[uri]) and taken.get(uri, 0) < per_document:
            dense[uri, chunk] = float(scores[i])
            taken[uri] = taken.get(uri, 0) + 1
        if len(dense) == count:
            break
    return dense


def _nearest(conn, path, query_vector, where, params, count, per_document=None):
    keys, scores = _scores(conn, path, query_vector)
    if not keys:
        return {}, False
    columns = "i.uri"
    if per_document is not None:
        columns += ", EXISTS (SELECT 1 FROM chunks AS own WHERE own.document_uri = i.uri)"
    if scores is not None and 0 < count <= _HEADS[0]:
        found, checked = {}, set()
        for size in _HEADS:
            top, whole = _head(scores, size)
            uris = {keys[i][0] for i in top} - checked
            checked |= uris
            found.update((row[0], row[-1]) for row in keyed(conn, "items", uris, where, params, columns, "i"))
            dense = _take(keys, scores, top, found, count, per_document)
            if len(dense) == count or (whole and dense):
                return dense, True

    candidates = {row[0]: row[-1] for row in _eligible(conn, where, params, columns)}
    mask = np.fromiter((uri in candidates for uri, _ in keys), dtype=bool, count=len(keys))
    if not mask.any():
        return {}, False
    if scores is None or count <= 0:
        return {}, True
    order = np.flatnonzero(mask & (scores >= _MIN_SCORE))
    order = order[np.argsort(-scores[order], kind="stable")]
    return _take(keys, scores, order, candidates, count, per_document), True


def nearest(conn, path, query_vector, where: str, params, count: int):
    """Return the best scored items in order, and whether any eligible vector exists."""
    return _nearest(conn, path, query_vector, where, params, count)


def nearest_passages(conn, path, query_vector, where: str, params, count: int, per_document: int):
    """Return the best scored passages in order, and whether any eligible vector exists."""
    return _nearest(conn, path, query_vector, where, params, count, per_document)
