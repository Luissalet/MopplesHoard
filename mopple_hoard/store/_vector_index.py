"""The stored vectors of one model, kept as a matrix in memory.

A search by meaning used to read every vector from disk and rebuild the matrix on each query. The matrix is now
built once per database, model and dimension, and brought up to date with the rows written since: new vectors are
appended, and anything else (a deletion, a rewritten vector) makes it rebuild. Rows keep the order the search has
always used for ties (document, then fragment). Without numpy the search reads from disk as before."""

from __future__ import annotations

import threading

try:
    import numpy as np
except ImportError:  # the store works without it; only the search by meaning is slower
    np = None

_TABLES = ("item_vecs", "chunk_vecs")
_ROWS = {
    "item_vecs": """SELECT v.rowid AS n, v.item_uri AS uri, '' AS chunk_uri, v.vector FROM item_vecs AS v
                    WHERE v.model = ? AND v.dim = ? AND v.rowid > ? ORDER BY v.rowid""",
    "chunk_vecs": """SELECT v.rowid AS n, c.document_uri AS uri, c.uri AS chunk_uri, v.vector FROM chunk_vecs AS v
                     JOIN chunks AS c ON c.uri = v.item_uri
                     WHERE v.model = ? AND v.dim = ? AND v.rowid > ? ORDER BY v.rowid""",
}
_MIN_SCORE = 1e-8
_WINDOW = 256


class _Space:
    def __init__(self, dim: int):
        self.keys: list[tuple[str, str]] = []
        self.matrix = np.zeros((0, dim), dtype=np.float32)
        self.counts = {table: 0 for table in _TABLES}
        self.high = {table: 0 for table in _TABLES}


_spaces: dict[tuple[str, str, int], _Space] = {}
_lock = threading.Lock()


def available() -> bool:
    return np is not None


def forget(path=None) -> None:
    """Drop the matrices of one database, or all of them."""
    with _lock:
        for key in [key for key in _spaces if path is None or key[0] == str(path)]:
            del _spaces[key]


def _marks(conn, model: str, dim: int) -> dict[str, tuple[int, int]]:
    return {table: tuple(conn.execute(
        f"SELECT COUNT(*), COALESCE(MAX(rowid), 0) FROM {table} WHERE model = ? AND dim = ?", (model, dim)).fetchone())
        for table in _TABLES}


def _append(conn, space: _Space, model: str, dim: int) -> None:
    keys, blobs = [], []
    for table in _TABLES:
        for row in conn.execute(_ROWS[table], (model, dim, space.high[table])):
            keys.append((row["uri"], row["chunk_uri"]))
            blobs.append(row["vector"])
            space.high[table] = row["n"]
            space.counts[table] += 1
    if not keys:
        return
    fresh = np.frombuffer(b"".join(blobs), dtype="<f4").reshape(len(keys), dim).astype(np.float32, copy=True)
    norms = np.linalg.norm(fresh, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    fresh /= norms
    keys = space.keys + keys
    matrix = np.vstack((space.matrix, fresh))
    order = sorted(range(len(keys)), key=keys.__getitem__)
    space.keys = [keys[i] for i in order]
    space.matrix = matrix[order]


def _space(conn, path, model: str, dim: int) -> _Space:
    key = (str(path), model, dim)
    marks = _marks(conn, model, dim)
    with _lock:
        space = _spaces.get(key)
        current = None if space is None else {t: (space.counts[t], space.high[t]) for t in _TABLES}
        if current == marks:
            return space
        if space is None or any(marks[t][0] < space.counts[t] or marks[t][1] < space.high[t] for t in _TABLES):
            space = _Space(dim)
        _append(conn, space, model, dim)
        if {t: (space.counts[t], space.high[t]) for t in _TABLES} != marks:      # a vector was replaced: start over
            space = _Space(dim)
            _append(conn, space, model, dim)
        _spaces[key] = space
        return space


def nearest(conn, path, query_vector, where: str, params, count: int):
    """``({item uri: (fragment uri or None, similarity)}, any eligible vector at all)`` for the best ``count`` items
    the filter lets through, best first."""
    model, dim, vector = query_vector
    space = _space(conn, path, model, dim)
    if not space.keys:
        return {}, False
    query = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(query))
    if not norm:
        return {}, _any_eligible(conn, model, dim, where, params)
    scores = space.matrix @ (query / norm)
    order = np.argsort(-scores, kind="stable")
    dense: dict[str, tuple[str | None, float]] = {}
    rejected: set[str] = set()
    start, window = 0, _WINDOW
    while start < len(order) and len(dense) < count:
        rows = [int(i) for i in order[start:start + window] if scores[i] >= _MIN_SCORE]
        if not rows:
            break
        unknown = list({space.keys[i][0] for i in rows} - dense.keys() - rejected)
        eligible = set()
        for begin in range(0, len(unknown), 500):
            part = unknown[begin:begin + 500]
            eligible.update(row[0] for row in conn.execute(
                f"SELECT i.uri FROM items AS i WHERE i.uri IN ({','.join('?' * len(part))}) AND {where}", (*part, *params)))
        rejected.update(set(unknown) - eligible)
        for i in rows:
            uri, chunk = space.keys[i]
            if uri in eligible and uri not in dense:
                dense[uri] = (chunk or None, float(scores[i]))
                if len(dense) >= count:
                    break
        start += window
        window = min(window * 4, 16384)
    return dense, bool(dense) or _any_eligible(conn, model, dim, where, params)


def _any_eligible(conn, model: str, dim: int, where: str, params) -> bool:
    return conn.execute(f"""
        SELECT 1 FROM item_vecs AS v JOIN items AS i ON i.uri = v.item_uri
        WHERE v.model = ? AND v.dim = ? AND {where}
        UNION ALL
        SELECT 1 FROM chunk_vecs AS v JOIN chunks AS c ON c.uri = v.item_uri JOIN items AS i ON i.uri = c.document_uri
        WHERE v.model = ? AND v.dim = ? AND {where} LIMIT 1""", (model, dim, *params, model, dim, *params)).fetchone() is not None


def nearest_passages(conn, path, query_vector, where: str, params, count: int, per_document: int):
    """``({(item uri, fragment uri or ''): similarity}, any eligible vector at all)`` for the best ``count`` passages
    the filter lets through, best first: fragments, and items without fragments of their own, at most
    ``per_document`` of each item."""
    model, dim, vector = query_vector
    space = _space(conn, path, model, dim)
    if not space.keys:
        return {}, False
    query = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(query))
    if not norm:
        return {}, _any_eligible(conn, model, dim, where, params)
    scores = space.matrix @ (query / norm)
    order = np.argsort(-scores, kind="stable")
    dense: dict[tuple[str, str], float] = {}
    taken: dict[str, int] = {}
    known: dict[str, bool | None] = {}          # eligible item -> whether it has fragments; None: filtered out
    start, window = 0, _WINDOW
    while start < len(order) and len(dense) < count:
        rows = [int(i) for i in order[start:start + window] if scores[i] >= _MIN_SCORE]
        if not rows:
            break
        unknown = list({space.keys[i][0] for i in rows} - known.keys())
        for begin in range(0, len(unknown), 500):
            part = unknown[begin:begin + 500]
            known.update((row[0], bool(row[1])) for row in conn.execute(
                f"""SELECT i.uri, EXISTS (SELECT 1 FROM chunks AS own WHERE own.document_uri = i.uri) FROM items AS i
                    WHERE i.uri IN ({','.join('?' * len(part))}) AND {where}""", (*part, *params)))
        for uri in unknown:
            known.setdefault(uri, None)
        for i in rows:
            uri, chunk = space.keys[i]
            fragments = known[uri]
            if fragments is None or (fragments and not chunk) or taken.get(uri, 0) >= per_document:
                continue
            dense[(uri, chunk)] = float(scores[i])
            taken[uri] = taken.get(uri, 0) + 1
            if len(dense) >= count:
                break
        start += window
        window = min(window * 4, 16384)
    return dense, bool(dense) or _any_eligible(conn, model, dim, where, params)
