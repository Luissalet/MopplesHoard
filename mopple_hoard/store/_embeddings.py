"""Validate injected embeddings and store vectors in the family format."""

from __future__ import annotations

import math

from ..hoard_link.docs.vecmath import pack_vec, unpack_vec

from ._records import local_uri


def _batches(embedder, texts, *, query=False):
    if embedder is None:
        return None, "no_model"
    if not texts:
        return None, "no_compatible_vectors"
    model_dim = None
    vectors = []
    try:
        for i in range(0, len(texts), 64):
            batch = texts[i:i + 64]
            if query:
                result = embedder.embed_query(batch[0])
            else:
                result = embedder.embed_texts(batch, kind="document")
            if not result.get("ok"):
                status = str(result.get("kind", ""))
                return None, "no_model" if status in {"no_model", "not_configured", "not_available"} else "embedding_unavailable"
            model, dim = result["model"], result["dim"]
            if not isinstance(model, str) or not model.strip() or type(dim) is not int or dim < 1:
                return None, "embedding_unavailable"
            if model_dim is not None and model_dim != (model, dim):
                return None, "embedding_unavailable"
            model_dim = model, dim
            rows = [result["vector"]] if query else result["vectors"]
            if len(rows) != len(batch):
                return None, "embedding_unavailable"
            for row in rows:
                blob = pack_vec(row)
                values = unpack_vec(blob, dim)
                if not all(map(math.isfinite, values)) or not any(values):
                    return None, "embedding_unavailable"
                vectors.append(blob)
    except Exception:
        # An injected provider can go offline independently of SQLite and FTS.
        return None, "embedding_unavailable"
    return (*model_dim, vectors), "available"


def embed_documents(embedder, texts):
    return _batches(embedder, texts)[0]


def embed_query(embedder, query):
    data, status = _batches(embedder, [query], query=True)
    if data is None:
        return None, status
    model, dim, blobs = data
    return (model, dim, unpack_vec(blobs[0], dim)), status


def save_vector(conn, table, uri, model, dim, blob, provenance):
    conn.execute(f"""
        INSERT INTO {table}(uri, item_uri, model, dim, vector, by_app, source_uri,
                            created_at, recorded_from, valid_from, valid_to)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(item_uri, model, dim) DO UPDATE SET
          vector = excluded.vector, by_app = excluded.by_app, source_uri = excluded.source_uri,
          recorded_from = excluded.recorded_from, valid_from = excluded.valid_from,
          valid_to = excluded.valid_to
    """, (local_uri("vector"), uri, model, dim, blob, *provenance))
