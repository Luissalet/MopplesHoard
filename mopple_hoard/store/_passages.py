"""Rank passages instead of documents: each fragment, and each item without fragments, is a unit of its own.

The document recall in ``_recall`` names every document once and cites one passage of it. Here the fragments
themselves are ranked, so two good passages of one document can both be listed, and the same passage repeated in
several documents is listed once, naming the other documents in ``also_in``. Filters, the pruning of hits found
only by weak meaning and the weighting by trust and age are the ones of the document recall, applied with the
trust and age of each passage's document. The graph signal is not used: links join items, not passages."""

from __future__ import annotations

import re

from ..hoard_link.docs.vecmath import rrf, topk, unpack_vec

from . import _vector_index
from ._recall import _TERMS, TRUST_PRIOR, TRUST_SPAN, VECTOR_FLOOR, VECTOR_RATIO, _decay, _filters, _trust
from ._records import keyed, payloads, record

GRANULARITIES = ("document", "passage")
#: Passages of one document a passage recall lists at most, unless the caller says otherwise.
PER_DOCUMENT = 2
_SPACES = re.compile(r"\s+")
#: An item stands for itself only when it has no fragments; otherwise its fragments stand for it.
_NO_FRAGMENTS = "NOT EXISTS (SELECT 1 FROM chunks AS own WHERE own.document_uri = i.uri)"


def _capped(rows, count, per_document):
    """The first ``count`` units of ``rows`` (best first), at most ``per_document`` of each document."""
    units, taken = {}, {}
    for row in rows:
        key = (row["uri"], row["chunk_uri"] or "")
        if key in units or taken.get(row["uri"], 0) >= per_document:
            continue
        units[key] = row
        taken[row["uri"]] = taken.get(row["uri"], 0) + 1
        if len(units) >= count:
            break
    return units


def _lexical(conn, query, where, params, count, per_document):
    terms = list(dict.fromkeys(_TERMS.findall(query)))[:64]
    if not terms:
        return {}, None
    match = " OR ".join(f'"{term}"' for term in terms)
    return _lexical_match(conn, match, where, params, count, per_document), match


def _lexical_match(conn, match, where, params, count, per_document):
    """``{(item uri, fragment uri or ''): row}``, the first ``count`` passages for a text index query ``match`` by
    rank, at most ``per_document`` of each document."""
    # As in the document recall: CROSS JOIN keeps the text index first, and snippets are read only for the
    # passages that are finally listed.
    items = _capped(conn.execute(f"""
        SELECT i.uri, NULL AS chunk_uri, items_fts.rowid AS fts_rowid, bm25(items_fts, 4.0, 1.0) AS rank
        FROM items_fts CROSS JOIN items AS i ON i.rowid = items_fts.rowid
        WHERE items_fts MATCH ? AND {where} AND {_NO_FRAGMENTS}
        ORDER BY rank, i.uri LIMIT ?
    """, (match, *params, count)), count, 1)
    chunks = _capped(conn.execute(f"""
        SELECT i.uri, c.uri AS chunk_uri, chunks_fts.rowid AS fts_rowid, bm25(chunks_fts) AS rank
        FROM chunks_fts CROSS JOIN chunks AS c ON c.rowid = chunks_fts.rowid
        CROSS JOIN items AS i ON i.uri = c.document_uri
        WHERE chunks_fts MATCH ? AND {where}
        ORDER BY rank, i.uri, c.ordinal
    """, (match, *params)), count, per_document)
    units = {**items, **chunks}
    ranking = sorted(units, key=lambda key: (units[key]["rank"], key))[:count]
    return {key: units[key] for key in ranking}


def _dense(conn, query_vector, where, params, count, per_document):
    if query_vector is None:
        return {}, False
    if _vector_index.available():
        path = conn.execute("PRAGMA database_list").fetchone()[2]
        return _vector_index.nearest_passages(conn, path, query_vector, where, params, count, per_document)
    model, dim, vector = query_vector
    rows = conn.execute(f"""
        SELECT i.uri AS uri, '' AS chunk_uri, v.vector
        FROM item_vecs AS v JOIN items AS i ON i.uri = v.item_uri
        WHERE v.model = ? AND v.dim = ? AND {where} AND {_NO_FRAGMENTS}
        UNION ALL
        SELECT i.uri AS uri, c.uri AS chunk_uri, v.vector
        FROM chunk_vecs AS v JOIN chunks AS c ON c.uri = v.item_uri
        JOIN items AS i ON i.uri = c.document_uri
        WHERE v.model = ? AND v.dim = ? AND {where}
        ORDER BY 1, 2
    """, (model, dim, *params, model, dim, *params)).fetchall()
    matrix = [unpack_vec(row["vector"], dim) for row in rows]
    dense, taken = {}, {}
    for pos, similarity in topk(matrix, vector, len(rows), min_score=1e-8):
        uri, chunk_uri = rows[pos]["uri"], rows[pos]["chunk_uri"]
        if taken.get(uri, 0) >= per_document:
            continue
        dense[(uri, chunk_uri)] = similarity
        taken[uri] = taken.get(uri, 0) + 1
        if len(dense) >= count:
            break
    return dense, bool(rows)


def _fragments(conn, uris):
    return {row["uri"]: row for row in keyed(conn, "chunks", uris)}


def _snippets(conn, index, column, match, rowids):
    found = {}
    for begin in range(0, len(rowids), 500):
        part = rowids[begin:begin + 500]
        found.update(conn.execute(f"""
            SELECT rowid, snippet({index}, {column}, '', '', ' \u2026 ', 24) FROM {index}
            WHERE {index} MATCH ? AND rowid IN ({','.join('?' * len(part))})
        """, (match, *part)).fetchall())
    return found


def _same_text(text):
    return _SPACES.sub(" ", text or "").strip()


def search(conn, query, scope, kinds, valid, limit, source_app, query_vector, status, per_document=PER_DOCUMENT):
    if not query.strip() or limit == 0 or kinds == ():
        return {"hits": [], "mode": "text", "pruned": 0, "granularity": "passage",
                "vector_status": "available" if query_vector is not None else status}
    where, params = _filters(scope, kinds, valid, source_app)
    candidates = max(40, 4 * limit)
    # Candidates may hold twice the cap of each document: some of them fold into a passage of another document.
    lexical, match = _lexical(conn, query, where, params, candidates, 2 * per_document)
    dense, compatible = _dense(conn, query_vector, where, params, candidates, 2 * per_document)
    if query_vector is not None and not compatible:
        status = "no_compatible_vectors"
    mode = "hybrid" if compatible else "text"
    ranking = rrf([list(lexical), list(dense)])

    best = max(dense.values(), default=0.0)
    floor = max(VECTOR_FLOOR, VECTOR_RATIO * best)
    kept = [(key, score) for key, score in ranking if key in lexical or dense.get(key, 0.0) >= floor]
    pruned = len(ranking) - len(kept)
    documents = list(dict.fromkeys(uri for (uri, _), _ in kept))
    trust = _trust(conn, documents)
    rows = {row["uri"]: row for row in keyed(conn, "items", documents)}
    weights = {uri: (1.0 + TRUST_SPAN * (trust[uri]["value"] - TRUST_PRIOR)) * _decay(rows[uri]["valid_from"], valid)
               for uri in documents}
    ranking = sorted(((key, score * weights[key[0]]) for key, score in kept), key=lambda pair: (-pair[1], pair[0]))
    fragments = _fragments(conn, {chunk_uri for (_, chunk_uri), _ in ranking if chunk_uri})
    sources = payloads(conn, [*rows.values(), *fragments.values()])

    # Passages with the same text are one group, placed where its best member is. The member cited is the best
    # one whose document still has room under the cap; the other documents are named in also_in.
    groups, by_text = [], {}
    for key, score in ranking:
        uri, chunk_uri = key
        chunk = fragments.get(chunk_uri) if chunk_uri else None
        if chunk_uri and chunk is None:
            continue
        same = _same_text(chunk["text"] if chunk else rows[uri]["text"])
        if same and same in by_text:
            by_text[same]["members"].append((key, chunk))
            continue
        group = {"score": score, "members": [(key, chunk)]}
        groups.append(group)
        if same:
            by_text[same] = group

    hits, taken, keys = [], {}, []
    for group in groups:
        if len(hits) >= limit:
            break
        chosen = next(((key, chunk) for key, chunk in group["members"] if taken.get(key[0], 0) < per_document), None)
        if chosen is None:
            continue
        key, chunk = chosen
        taken[key[0]] = taken.get(key[0], 0) + 1
        hits.append(_hit(conn, key, chunk, group, rows, sources, lexical, dense, query_vector, mode, status,
                         trust, weights))
        keys.append(key)
    _worded_snippets(conn, match, hits, keys, lexical)
    return {"hits": hits, "mode": mode, "vector_status": status, "pruned": pruned, "granularity": "passage"}


def _hit(conn, key, chunk, group, rows, sources, lexical, dense, query_vector, mode, status, trust, weights):
    """The answer for passage ``key`` (fragment row ``chunk``, or None for an item) cited for ``group``."""
    uri, chunk_uri = key
    item = record(conn, rows[uri], ("meta",), sources)
    citation = record(conn, chunk, (), sources) if chunk else item
    signals = []
    if key in lexical:
        signals.append({"signal": "text"})
    if key in dense:
        signals.append({"signal": "vector", "similarity": dense[key],
                        "model": query_vector[0], "dim": query_vector[1]})
    also_in = []
    for (other, other_chunk_uri), other_chunk in group["members"]:
        if other != uri and all(seen["uri"] != other for seen in also_in):
            also_in.append({"uri": other, "title": rows[other]["title"], "chunk_uri": other_chunk_uri or None,
                            "locator": other_chunk["locator"] if other_chunk else None})
    text = chunk["text"] if chunk else item["text"]
    return {
        **{name: item[name] for name in ("uri", "kind", "title", "scope")},
        "chunk_uri": chunk_uri or None,
        "source": citation["source"], "by_app": citation["by_app"],
        "locator": chunk["locator"] if chunk else None,
        "snippet": text[:240] or item["title"], "score": group["score"], "also_in": also_in,
        "why": {"mode": mode, "vector_status": status, "signals": signals,
                "trust": round(trust[uri]["value"], 3), "weight": round(weights[uri], 4)},
    }


def _worded_snippets(conn, match, hits, keys, lexical):
    """Give each hit found by words the snippet of its passage around those words."""
    if match is None:
        return
    worded = [(hit, lexical[key]) for hit, key in zip(hits, keys) if key in lexical]
    for index, column, fragment in (("chunks_fts", 0, True), ("items_fts", -1, False)):
        own = [(hit, row) for hit, row in worded if bool(row["chunk_uri"]) == fragment]
        found = _snippets(conn, index, column, match, [row["fts_rowid"] for _, row in own])
        for hit, row in own:
            hit["snippet"] = found.get(row["fts_rowid"]) or hit["snippet"]