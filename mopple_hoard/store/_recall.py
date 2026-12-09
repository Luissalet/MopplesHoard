"""Rank text, vectors, and graph neighbors within one scope and valid time."""

from __future__ import annotations

import re

from ..hoard_link.docs.vecmath import rrf, topk, unpack_vec

from . import _vector_index
from ._graph import Neighborhood, raw_item
from ._records import record

_TERMS = re.compile(r"[^\W_]+", re.UNICODE)

#: A hit found only by meaning stays when it is close enough in itself and next to the best of its kind.
VECTOR_FLOOR, VECTOR_RATIO = 0.15, 0.35
#: Trust by use: (helpful + prior * weight) / (helpful + unhelpful + weight), mapped onto a multiplier.
TRUST_PRIOR, TRUST_WEIGHT, TRUST_SPAN = 0.5, 4.0, 0.3
#: Age lowers the order a little and never hides: the multiplier goes from 1 to 1 - DECAY_SPAN with this half-life.
DECAY_SPAN, DECAY_HALF_LIFE_DAYS = 0.1, 365.0
HELPFUL, UNHELPFUL = ("helpful",), ("unhelpful",)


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


def _snippets(conn, index, column, match, hits):
    """The kept hits as dicts, each with the snippet of its own row."""
    rows = {uri: dict(row) for uri, row in hits.items()}
    wanted = [row["fts_rowid"] for row in rows.values()]
    found = {}
    for begin in range(0, len(wanted), 500):
        part = wanted[begin:begin + 500]
        found.update(conn.execute(f"""
            SELECT rowid, snippet({index}, {column}, '', '', ' \u2026 ', 24) FROM {index}
            WHERE {index} MATCH ? AND rowid IN ({','.join('?' * len(part))})
        """, (match, *part)).fetchall())
    for row in rows.values():
        row["snippet"] = found.get(row.pop("fts_rowid"), "")
    return rows


def _lexical(conn, query, where, params, count):
    terms = list(dict.fromkeys(_TERMS.findall(query)))[:64]
    if not terms:
        return {}, {}
    match = " OR ".join(f'"{term}"' for term in terms)
    # CROSS JOIN keeps the text index first: left to choose, the planner walks the items of the scope and probes
    # the index for each one, which takes tens of seconds on a large store.
    # Ranking first, snippets after: a snippet re-reads the whole text of a row, and a common word matches
    # tens of thousands of rows of which only a few dozen are kept.
    items = _snippets(conn, "items_fts", -1, match, _unique_hits(conn.execute(f"""
        SELECT i.uri, items_fts.rowid AS fts_rowid, bm25(items_fts, 4.0, 1.0) AS rank
        FROM items_fts CROSS JOIN items AS i ON i.rowid = items_fts.rowid
        WHERE items_fts MATCH ? AND {where}
        ORDER BY rank, i.uri
    """, (match, *params)), count))
    chunks = _snippets(conn, "chunks_fts", 0, match, _unique_hits(conn.execute(f"""
        SELECT i.uri, c.uri AS chunk_uri, chunks_fts.rowid AS fts_rowid, bm25(chunks_fts) AS rank
        FROM chunks_fts CROSS JOIN chunks AS c ON c.rowid = chunks_fts.rowid
        CROSS JOIN items AS i ON i.uri = c.document_uri
        WHERE chunks_fts MATCH ? AND {where}
        ORDER BY rank, i.uri, c.ordinal
    """, (match, *params)), count))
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
        return {"hits": [], "mode": "text", "pruned": 0,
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

    # Meaning alone is weak evidence: keep such a hit only when it is close in itself and next to the best one.
    best = max((similarity for _, similarity in dense.values()), default=0.0)
    floor = max(VECTOR_FLOOR, VECTOR_RATIO * best)
    kept = [(uri, score) for uri, score in ranking
            if uri in lexical or uri in graph or dense.get(uri, (None, 0.0))[1] >= floor]
    pruned = len(ranking) - len(kept)
    pool = kept[:max(limit, min(len(kept), 3 * limit))]
    trust = _trust(conn, [uri for uri, _ in pool])
    rows = {uri: raw_item(conn, uri) for uri, _ in pool}
    weights = {uri: (1.0 + TRUST_SPAN * (trust[uri]["value"] - TRUST_PRIOR)) * _decay(rows[uri]["valid_from"], valid)
               for uri, _ in pool}
    ranking = sorted(((uri, score * weights[uri]) for uri, score in pool), key=lambda pair: (-pair[1], pair[0]))

    # A document found both ways cites the passage of the signal that placed it higher: with a question in another
    # language, or one that only shares common words, the best worded passage is not the one that answers it.
    lexical_place = {uri: place for place, uri in enumerate(lexical)}
    dense_place = {uri: place for place, uri in enumerate(dense)}
    hits = []
    for uri, score in ranking[:limit]:
        item = record(conn, rows[uri], ("meta",))
        signals = []
        chunk_uri = None
        snippet = item["text"][:240] or item["title"]
        if uri in lexical:
            text_hit = lexical_chunks.get(uri, lexical[uri])
            snippet = text_hit["snippet"] or snippet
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
            chunk = record(conn, conn.execute("SELECT * FROM chunks WHERE uri = ?", (chunk_uri,)).fetchone())
            if by_meaning or uri not in lexical_chunks:
                snippet = chunk["text"][:240] or snippet
        else:
            chunk = None
        citation = chunk or item
        hits.append({
            **{name: item[name] for name in ("uri", "kind", "title", "scope")},
            "source": citation["source"], "by_app": citation["by_app"],
            "locator": chunk["locator"] if chunk else None,
            "snippet": snippet, "score": score,
            "why": {"mode": mode, "vector_status": status, "signals": signals,
                    "trust": round(trust[uri]["value"], 3), "weight": round(weights[uri], 4)},
        })
    return {"hits": hits, "mode": mode, "vector_status": status, "pruned": pruned}
