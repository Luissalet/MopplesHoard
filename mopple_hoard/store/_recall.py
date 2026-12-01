"""Rank text, vectors, and graph neighbors within one scope and valid time."""

from __future__ import annotations

import re

from ..hoard_link.docs.vecmath import rrf, topk, unpack_vec

from ._graph import Neighborhood, raw_item
from ._records import record

_TERMS = re.compile(r"[^\W_]+", re.UNICODE)


def _filters(scope, kinds, valid, source_app):
    sql = """i.sphere = ? AND i.project = ? AND i.world = ? AND i.silenced_at IS NULL
             AND i.valid_from <= ? AND (i.valid_to IS NULL OR ? < i.valid_to)"""
    params = [*scope, valid, valid]
    if kinds:
        sql += " AND i.kind IN (" + ", ".join("?" for _ in kinds) + ")"
        params.extend(kinds)
    if source_app is not None:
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


def _lexical(conn, query, where, params, count):
    terms = list(dict.fromkeys(_TERMS.findall(query)))[:64]
    if not terms:
        return {}, {}
    match = " OR ".join(f'"{term}"' for term in terms)
    items = _unique_hits(conn.execute(f"""
        SELECT i.uri, snippet(items_fts, -1, '', '', ' … ', 24) AS snippet,
               bm25(items_fts, 4.0, 1.0) AS rank
        FROM items_fts JOIN items AS i ON i.rowid = items_fts.rowid
        WHERE items_fts MATCH ? AND {where}
        ORDER BY rank, i.uri
    """, (match, *params)), count)
    chunks = _unique_hits(conn.execute(f"""
        SELECT i.uri, c.uri AS chunk_uri, snippet(chunks_fts, 0, '', '', ' … ', 24) AS snippet,
               bm25(chunks_fts) AS rank
        FROM chunks_fts JOIN chunks AS c ON c.rowid = chunks_fts.rowid
        JOIN items AS i ON i.uri = c.document_uri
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


def _graph(conn, seeds, scope, valid, where, params, count):
    neighborhood = Neighborhood(conn, scope, valid)
    eligible = """
        SELECT 1 FROM items AS i WHERE i.uri = ? AND
    """ + where
    neighbors = {}
    for seed, _ in seeds[:count]:
        for other, edge in neighborhood.links(seed):
            if other == seed or other in neighbors:
                continue
            if conn.execute(eligible, (other, *params)).fetchone():
                neighbors[other] = {"signal": "graph", "via": seed, "rel": edge["rel"],
                                    "edge_uri": edge["uri"]}
            if len(neighbors) >= count:
                return neighbors
    return neighbors


def search(conn, query, scope, kinds, valid, limit, source_app, query_vector, status):
    if not query.strip() or limit == 0 or kinds == ():
        return {"hits": [], "mode": "text",
                "vector_status": "available" if query_vector is not None else status}
    where, params = _filters(scope, kinds, valid, source_app)
    candidates = max(40, 4 * limit)
    lexical, lexical_chunks = _lexical(conn, query, where, params, candidates)
    dense, compatible = _dense(conn, query_vector, where, params, candidates)
    if query_vector is not None and not compatible:
        status = "no_compatible_vectors"
    mode = "hybrid" if compatible else "text"
    seeds = rrf([list(lexical), list(dense)])
    graph = _graph(conn, seeds, scope, valid, where, params, candidates) if compatible else {}
    ranking = rrf([list(lexical), list(dense), list(graph)], weights=[1.0, 1.0, 0.5])

    hits = []
    for uri, score in ranking[:limit]:
        item = record(conn, raw_item(conn, uri), ("meta",))
        signals = []
        chunk_uri = None
        snippet = item["text"][:240] or item["title"]
        if uri in lexical:
            text_hit = lexical_chunks.get(uri, lexical[uri])
            snippet = text_hit["snippet"] or snippet
            if uri in lexical_chunks:
                chunk_uri = text_hit["chunk_uri"]
            signals.append({"signal": "text"})
        if uri in dense:
            vector_chunk, similarity = dense[uri]
            chunk_uri = chunk_uri or vector_chunk
            signals.append({"signal": "vector", "similarity": similarity,
                            "model": query_vector[0], "dim": query_vector[1]})
        if uri in graph:
            signals.append(graph[uri])
        if chunk_uri is not None:
            chunk = record(conn, conn.execute("SELECT * FROM chunks WHERE uri = ?", (chunk_uri,)).fetchone())
            if uri not in lexical_chunks:
                snippet = chunk["text"][:240] or snippet
        else:
            chunk = None
        citation = chunk or item
        hits.append({
            **{name: item[name] for name in ("uri", "kind", "title", "scope")},
            "source": citation["source"], "by_app": citation["by_app"],
            "locator": chunk["locator"] if chunk else None,
            "snippet": snippet, "score": score,
            "why": {"mode": mode, "vector_status": status, "signals": signals},
        })
    return {"hits": hits, "mode": mode, "vector_status": status}
