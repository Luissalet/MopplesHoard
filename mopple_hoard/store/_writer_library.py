"""Passage ranking for Writer's personal library. The reader owns the files and renders the citations."""

from __future__ import annotations

import hashlib
import json

from ..hoard_link.docs.vecmath import rrf
from . import _passages
from ._embeddings import embed_query
from ._recall import _filters
from ._records import DEFAULT_SCOPE, instant, keyed


def _documents(conn, valid):
    # Read each document's provenance once, not once per chunk. Include silenced imports
    # in the snapshot fingerprint, but never in the query's candidates.
    rows = conn.execute("""
        SELECT i.uri, s.payload, i.silenced_at FROM items i JOIN sources s ON s.uri = i.source_uri
        WHERE i.uri GLOB 'hoard://borges/document/*' AND i.kind = 'document' AND i.by_app = 'borges'
          AND i.sphere = 'personal' AND i.project = '' AND i.world = ''
          AND i.valid_from <= ? AND (i.valid_to IS NULL OR i.valid_to > ?)
    """, (valid, valid))
    documents = {}
    for uri, payload, silenced_at in rows:
        doc = json.loads(payload)
        if (isinstance(doc, dict) and doc.get("migration_digest") and doc.get("source_kind") in ("folder", "links")
                and uri == f"hoard://borges/document/{doc.get('id')}"):
            doc["silenced"] = silenced_at is not None
            documents[uri] = doc
    return documents


def _digest(documents):
    rows = (f"{doc['id']}:{doc['collection_id']}:{doc['hash'] or ''}:{doc['chunk_count']}"
            for doc in sorted(documents.values(), key=lambda d: d["id"]))
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()


def _matches(doc, collection_id, source, since, until):
    if collection_id is not None and doc["collection_id"] != collection_id:
        return False
    if source and doc["source_kind"] != source:
        return False
    date = doc["metadata"].get("date") if doc["kind"] == "link" else None
    return not date or not ((since and date < since) or (until and date > until))


def search(store, *, query, mode="hybrid", limit=10, collection_id=None, source=None, since=None, until=None,
           expected_digest=None):
    query = query.strip()
    if not query:
        raise ValueError("A query is required")
    vector = embed_query(store.embedder, query)[0] if mode != "bm25" else None
    valid = instant()
    with store._transaction() as conn:
        documents = _documents(conn, valid)
        if expected_digest is not None and expected_digest != _digest(documents):
            return {"ready": False, "reason": "snapshot_mismatch", "hits": [], "mode": mode, "dense_available": False}
        allowed = [uri for uri, doc in documents.items() if doc["chunk_count"]
                   and _matches(doc, collection_id, source, since, until)]
        where, params = _filters(DEFAULT_SCOPE, ("document",), valid, "borges")
        where += " AND i.uri IN (SELECT value FROM json_each(?))"
        params.append(json.dumps(allowed))
        count = max(40, 2 * limit)
        dense, compatible = _passages._dense(conn, vector, where, params, count, count) if allowed else ({}, False)
        if not compatible:
            mode = "bm25"
        words = {}
        if allowed and mode != "dense":
            words, _ = _passages._lexical(conn, query, where, params, count, count)
        if mode == "hybrid":
            ranking = rrf([list(words), list(dense)])
        elif mode == "bm25":
            ranking = [(key, -row["rank"]) for key, row in words.items()]
        else:
            ranking = list(dense.items())
        # Preserve repeated passages: Writer groups hits by document/section after hydration.
        ranking = ranking[:limit]
        chunks = {r["uri"]: r for r in keyed(conn, "chunks", [key[1] for key, _ in ranking])}
        hits = []
        for (uri, chunk_uri), score in ranking:
            doc, chunk = documents[uri], chunks[chunk_uri]
            location = doc["locators"][chunk["locator"]]
            hits.append({"document_id": doc["id"], "chunk_id": location["id"], "score": float(score),
                         "text_hash": hashlib.sha256(chunk["text"].encode()).hexdigest()})
    answer = {"ready": True, "hits": hits, "mode": mode, "dense_available": compatible}
    if expected_digest is not None:
        answer["excluded_document_ids"] = [d["id"] for d in documents.values() if d["silenced"]]
    return answer
