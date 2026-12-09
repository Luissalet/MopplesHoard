"""Rank text, vectors, and graph neighbors within one scope and valid time."""

from __future__ import annotations

import re

from ..hoard_link.docs.vecmath import rrf, topk, unpack_vec

from . import _vector_index
from ._records import VALID_SQL, keyed, payloads, record

_TERMS = re.compile(r"[^\W_]+", re.UNICODE)

#: A hit found only by meaning stays when it is close enough in itself and next to the best of its kind.
VECTOR_FLOOR, VECTOR_RATIO = 0.15, 0.35
#: Trust by use: (helpful + prior * weight) / (helpful + unhelpful + weight), mapped onto a multiplier.
TRUST_PRIOR, TRUST_WEIGHT, TRUST_SPAN = 0.5, 4.0, 0.3
#: Age lowers the order a little and never hides: the multiplier goes from 1 to 1 - DECAY_SPAN with this half-life.
DECAY_SPAN, DECAY_HALF_LIFE_DAYS = 0.1, 365.0
HELPFUL, UNHELPFUL = ("helpful",), ("unhelpful",)
#: The dates of the item a hit names. Every hit is built with them; ``recall_details`` takes them out unless the answer
#: asks for dates (the paged answer by default, the classic one with ``dates: true``), so the classic answer is unchanged.
DATE_FIELDS = ("valid_from", "valid_to", "recorded_from")


def dates(item):
    """The dates of the item a hit names (its document's for a passage)."""
    return {name: item[name] for name in DATE_FIELDS}


def _trust(conn, uris):
    """How each item did when it was used: 0..1, the prior when nobody said."""
    if not uris:
        return {}
    marks = ", ".join("?" for _ in uris)
    counts = {}
    for row in conn.execute(f"""SELECT item_uri, action, COUNT(*) AS n FROM usage
                                WHERE item_uri IN ({marks}) AND action IN ('helpful', 'unhelpful')
                                GROUP BY item_uri, action""", tuple(uris)):
        counts.setdefault(row["item_uri"], {})[row["action"]] = row["n"]
    out = {}
    for uri in uris:
        good, bad = counts.get(uri, {}).get("helpful", 0), counts.get(uri, {}).get("unhelpful", 0)
        out[uri] = {"value": (good + TRUST_PRIOR * TRUST_WEIGHT) / (good + bad + TRUST_WEIGHT), "helpful": good, "unhelpful": bad}
    return out


def _decay(valid_from, valid):
    """1 for something of today, falling towards 1 - DECAY_SPAN as it ages."""
    from datetime import datetime
    try:
        age = (datetime.fromisoformat(valid) - datetime.fromisoformat(valid_from)).total_seconds() / 86400.0
    except (TypeError, ValueError):
        return 1.0
    return 1.0 - DECAY_SPAN * (1.0 - 0.5 ** (max(age, 0.0) / DECAY_HALF_LIFE_DAYS))


def scope_predicate(scope, alias=""):
    """Match the selected prefix of (sphere, project, world); an empty prefix selects all."""
    columns = ("sphere", "project", "world")[:len(scope)]
    return " AND ".join(f"{alias}{column} = ?" for column in columns) or "1"


def _filters(scope, kinds, valid, source_app):
    sql = f"""{scope_predicate(scope, "i.")} AND i.silenced_at IS NULL
             AND i.valid_from <= ? AND (i.valid_to IS NULL OR ? < i.valid_to)"""
    params = [*scope, valid, valid]
    if kinds:
        sql += " AND i.kind IN (" + ", ".join("?" for _ in kinds) + ")"
        params.extend(kinds)
    if isinstance(source_app, (list, tuple)):
        sql += " AND i.origin_app IN (" + ", ".join("?" for _ in source_app) + ")"
        params.extend(source_app)
    elif source_app is not None:
        sql += " AND i.origin_app = ?"
        params.append(source_app)
    return sql, params


def _unique_hits(rows, count):
    hits = {}
    for row in rows:
        hits.setdefault(row["uri"], row)
        if len(hits) >= count:
            break
    return hits


def _snippets(conn, index, column, match, rowids):
    """``{text index row: snippet}`` for the given rows of a text index."""
    found = {}
    # ``rowid IN (...)`` makes SQLite run the text query once per row. That is a seek for plain words, but a prefix
    # (``word*``) merges the lists of every word it stands for on each run: 500 rows took seconds. With a prefix,
    # the query runs once per batch over the rowid range of the batch and the rows are picked as it goes (``+rowid``
    # keeps the list away from the text index). The snippet of a row depends only on the row and the query, so the
    # answer is the same either way.
    rowids = sorted(set(rowids)) if "*" in (match or "") else rowids
    for begin in range(0, len(rowids), 500):
        part = rowids[begin:begin + 500]
        marks = ",".join("?" * len(part))
        if "*" in (match or ""):
            found.update(conn.execute(f"""
                SELECT rowid, snippet({index}, {column}, '', '', ' \u2026 ', 24) FROM {index}
                WHERE {index} MATCH ? AND rowid BETWEEN ? AND ? AND +rowid IN ({marks})
            """, (match, part[0], part[-1], *part)).fetchall())
        else:
            found.update(conn.execute(f"""
                SELECT rowid, snippet({index}, {column}, '', '', ' \u2026 ', 24) FROM {index}
                WHERE {index} MATCH ? AND rowid IN ({marks})
            """, (match, *part)).fetchall())
    return found


def _lexical(conn, query, where, params, count):
    """``(best rows by words, best fragment row of each document, match)``; snippets are read by ``search``."""
    terms = list(dict.fromkeys(_TERMS.findall(query)))[:64]
    if not terms:
        return {}, {}, None
    match = " OR ".join(f'"{term}"' for term in terms)
    lexical, chunks = _lexical_match(conn, match, where, params, count)
    return lexical, chunks, match


def _lexical_match(conn, match, where, params, count):
    """``(best rows by words, best fragment row of each document)`` for a text index query ``match``: the first
    ``count`` documents by their best rank, of their own text or of any of their fragments, then uri."""
    # CROSS JOIN keeps the text index first: left to choose, the planner walks the items of the scope and probes
    # the index for each one, which takes tens of seconds on a large store.
    # Ranking first, snippets after: a snippet re-reads the whole text of a row, and a common word matches
    # tens of thousands of rows, of which only the ones finally listed need one.
    # One text row is one item, so the first rows of the items are its first distinct items: the LIMIT lets the
    # sorter keep only those instead of ordering every match.
    items = _unique_hits(conn.execute(f"""
        SELECT i.uri, items_fts.rowid AS fts_rowid, bm25(items_fts, 4.0, 1.0) AS rank
        FROM items_fts CROSS JOIN items AS i ON i.rowid = items_fts.rowid
        WHERE items_fts MATCH ? AND {where}
        ORDER BY rank, i.uri LIMIT ?
    """, (match, *params, count)), count)
    chunks = _unique_hits(conn.execute(f"""
        SELECT i.uri, c.uri AS chunk_uri, chunks_fts.rowid AS fts_rowid, bm25(chunks_fts) AS rank
        FROM chunks_fts CROSS JOIN chunks AS c ON c.rowid = chunks_fts.rowid
        CROSS JOIN items AS i ON i.uri = c.document_uri
        WHERE chunks_fts MATCH ? AND {where}
        ORDER BY rank, i.uri, c.ordinal
    """, (match, *params)), count)
    lexical = dict(items)
    for uri, row in chunks.items():
        if uri not in lexical or row["rank"] < lexical[uri]["rank"]:
            lexical[uri] = row
    ranking = sorted(lexical, key=lambda uri: (lexical[uri]["rank"], uri))[:count]
    return {uri: lexical[uri] for uri in ranking}, chunks


def _dense(conn, query_vector, where, params, count):
    if query_vector is None:
        return {}, False
    if _vector_index.available():
        path = conn.execute("PRAGMA database_list").fetchone()[2]
        return _vector_index.nearest(conn, path, query_vector, where, params, count)
    model, dim, vector = query_vector
    rows = conn.execute(f"""
        SELECT i.uri AS uri, NULL AS chunk_uri, v.vector
        FROM item_vecs AS v JOIN items AS i ON i.uri = v.item_uri
        WHERE v.model = ? AND v.dim = ? AND {where}
        UNION ALL
        SELECT i.uri AS uri, c.uri AS chunk_uri, v.vector
        FROM chunk_vecs AS v JOIN chunks AS c ON c.uri = v.item_uri
        JOIN items AS i ON i.uri = c.document_uri
        WHERE v.model = ? AND v.dim = ? AND {where}
        ORDER BY 1, 2
    """, (model, dim, *params, model, dim, *params)).fetchall()
    matrix = [unpack_vec(row["vector"], dim) for row in rows]
    dense = {}
    for pos, similarity in topk(matrix, vector, len(rows), min_score=1e-8):
        row = rows[pos]
        dense.setdefault(row["uri"], (row["chunk_uri"], similarity))
        if len(dense) >= count:
            break
    return dense, bool(rows)


#: Seeds whose links are read before the items at their other end are checked, all of them in one query.
_GRAPH_BLOCK = 64


def _graph(conn, seeds, scope, valid, where, params, count):
    """Items linked to the seeds, in the order of the seeds and of their links, that the filter lets through.

    The filter holds the visibility of an item (scope, silencing, valid time), so an item it lets through is also
    one a walk of the scoped graph would show, and an item it rejects, or an external reference, is never listed."""
    edges_of = f"""
        SELECT * FROM edges WHERE (from_uri = ? OR to_uri = ?) AND {scope_predicate(scope)} AND {VALID_SQL}
        ORDER BY from_uri, to_uri, rel
    """
    seeds = [seed for seed, _ in seeds[:count]]
    neighbors, eligible = {}, {}
    for begin in range(0, len(seeds), _GRAPH_BLOCK):
        block = [(seed, conn.execute(edges_of, (seed, seed, *scope, valid, valid)).fetchall())
                 for seed in seeds[begin:begin + _GRAPH_BLOCK]]
        unknown = {edge["to_uri"] if edge["from_uri"] == seed else edge["from_uri"]
                   for seed, edges in block for edge in edges} - eligible.keys()
        found = {row[0] for row in keyed(conn, "items", unknown, where, params, "i.uri", "i")}
        eligible.update((uri, uri in found) for uri in unknown)
        for seed, edges in block:
            for edge in edges:
                other = edge["to_uri"] if edge["from_uri"] == seed else edge["from_uri"]
                if other == seed or other in neighbors:
                    continue
                if eligible[other]:
                    neighbors[other] = {"signal": "graph", "via": seed, "rel": edge["rel"],
                                        "edge_uri": edge["uri"]}
                    if len(neighbors) >= count:
                        return neighbors
    return neighbors


def _cited(uri, lexical, lexical_chunks, dense, lexical_place, dense_place):
    """The fragment uri (or None) of the passage a document hit cites, as ``search`` chooses it."""
    chunk_uri = lexical_chunks[uri]["chunk_uri"] if uri in lexical and uri in lexical_chunks else None
    if uri in dense:
        vector_chunk, _ = dense[uri]
        if vector_chunk is not None and (chunk_uri is None or dense_place[uri] < lexical_place.get(uri, len(lexical))):
            return vector_chunk
    return chunk_uri


def search(conn, query, scope, kinds, valid, limit, source_app, query_vector, status):
    if not query.strip() or limit == 0 or kinds == ():
        return {"hits": [], "mode": "text", "pruned": 0,
                "vector_status": "available" if query_vector is not None else status}
    where, params = _filters(scope, kinds, valid, source_app)
    candidates = max(40, 4 * limit)
    lexical, lexical_chunks, match = _lexical(conn, query, where, params, candidates)
    dense, compatible = _dense(conn, query_vector, where, params, candidates)
    if query_vector is not None and not compatible:
        status = "no_compatible_vectors"
    mode = "hybrid" if compatible else "text"
    seeds = rrf([list(lexical), list(dense)])
    graph = _graph(conn, seeds, scope, valid, where, params, candidates) if compatible else {}
    ranking = rrf([list(lexical), list(dense), list(graph)], weights=[1.0, 1.0, 0.5])

    # Meaning alone is weak evidence: keep such a hit only when it is close in itself and next to the best one.
    best = max((similarity for _, similarity in dense.values()), default=0.0)
    floor = max(VECTOR_FLOOR, VECTOR_RATIO * best)
    kept = [(uri, score) for uri, score in ranking
            if uri in lexical or uri in graph or dense.get(uri, (None, 0.0))[1] >= floor]
    pruned = len(ranking) - len(kept)
    pool = kept[:max(limit, min(len(kept), 3 * limit))]
    trust = _trust(conn, [uri for uri, _ in pool])
    rows = {row["uri"]: row for row in keyed(conn, "items", [uri for uri, _ in pool])}
    weights = {uri: (1.0 + TRUST_SPAN * (trust[uri]["value"] - TRUST_PRIOR)) * _decay(rows[uri]["valid_from"], valid)
               for uri, _ in pool}
    ranking = sorted(((uri, score * weights[uri]) for uri, score in pool), key=lambda pair: (-pair[1], pair[0]))
    hits = _hits(conn, ranking[:limit], lexical, lexical_chunks, dense, graph, match, rows, trust, weights,
                 mode, status, query_vector)
    return {"hits": hits, "mode": mode, "vector_status": status, "pruned": pruned}


def _hits(conn, page, lexical, lexical_chunks, dense, graph, match, rows, trust, weights, mode, status, query_vector):
    """The answer of each ``(uri, score)`` of ``page``, in order, with the passage it cites and its reasons."""
    # A document found both ways cites the passage of the signal that placed it higher: with a question in another
    # language, or one that only shares common words, the best worded passage is not the one that answers it.
    lexical_place = {uri: place for place, uri in enumerate(lexical)}
    dense_place = {uri: place for place, uri in enumerate(dense)}
    # The fragments the hits cite, and the sources of hits and fragments, are read in one query each.
    cited = {uri: _cited(uri, lexical, lexical_chunks, dense, lexical_place, dense_place) for uri, _ in page}
    fragments = {row["uri"]: row for row in keyed(conn, "chunks", {c for c in cited.values() if c is not None})}
    sources = payloads(conn, [*(rows[uri] for uri in cited), *fragments.values()])
    # A hit found by words shows the snippet of its best fragment by words, or else of its own text.
    worded = [uri for uri in cited if uri in lexical]
    snippets = {
        "chunks": _snippets(conn, "chunks_fts", 0, match, [lexical_chunks[uri]["fts_rowid"] for uri in worded
                                                           if uri in lexical_chunks]),
        "items": _snippets(conn, "items_fts", -1, match, [lexical[uri]["fts_rowid"] for uri in worded
                                                          if uri not in lexical_chunks]),
    }
    hits = []
    for uri, score in page:
        item = record(conn, rows[uri], ("meta",), sources)
        signals = []
        chunk_uri = None
        snippet = item["text"][:240] or item["title"]
        if uri in lexical:
            text_hit = lexical_chunks.get(uri, lexical[uri])
            found = snippets["chunks" if uri in lexical_chunks else "items"]
            snippet = found.get(text_hit["fts_rowid"], "") or snippet
            if uri in lexical_chunks:
                chunk_uri = text_hit["chunk_uri"]
            signals.append({"signal": "text"})
        by_meaning = False
        if uri in dense:
            vector_chunk, similarity = dense[uri]
            if vector_chunk is not None and (chunk_uri is None or dense_place[uri] < lexical_place.get(uri, len(lexical))):
                chunk_uri, by_meaning = vector_chunk, True
            signals.append({"signal": "vector", "similarity": similarity,
                            "model": query_vector[0], "dim": query_vector[1]})
        if uri in graph:
            signals.append(graph[uri])
        if chunk_uri is not None:
            chunk = record(conn, fragments.get(chunk_uri), (), sources)
            if by_meaning or uri not in lexical_chunks:
                snippet = chunk["text"][:240] or snippet
        else:
            chunk = None
        citation = chunk or item
        hits.append({
            **{name: item[name] for name in ("uri", "kind", "title", "scope")},
            "source": citation["source"], "by_app": citation["by_app"],
            "locator": chunk["locator"] if chunk else None,
            "snippet": snippet, "score": score, **dates(item),
            "why": {"mode": mode, "vector_status": status, "signals": signals,
                    "trust": round(trust[uri]["value"], 3), "weight": round(weights[uri], 4)},
        })
    return hits
