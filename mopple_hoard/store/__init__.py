"""Persistent knowledge items, scoped graph, temporal facts, and recall."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from time import monotonic, sleep

from ._embeddings import _batches, embed_documents, embed_query, save_vector
from ._facts import read_facts, write_fact
from ._graph import Neighborhood, is_visible, raw_item
from ._migrations import migrate
from . import _freshness, _substring
from ._paged import MATCHES, ORDERS, Text
from ._paged import options as paged_options
from ._paged import search_documents as search_paged_documents
from ._paged import search_passages as search_paged_passages
from ._passages import GRANULARITIES, PER_DOCUMENT
from ._passages import search as search_passages
from ._recall import search
from ._records import (
    DEFAULT_SCOPE, SCOPE_SQL, STATES, IdempotencyConflict, dump, instant, interval,
    local_uri, provenance, record, reference, row_scope, scope_values, string,
)
from ._substring import SubstringIndexNotReady

__all__ = ["IdempotencyConflict", "Store", "SubstringIndexNotReady", "open_store"]


def _write_interval(start, end, now, existing=None):
    start = start or (existing["valid_from"] if existing is not None else now)
    if end is not None and end <= start:
        raise ValueError("valid_to must be later than valid_from")
    return start, end


def _save_item(conn, uri, origin_app, kind, title, text, meta, scope, fields):
    old = raw_item(conn, uri)
    if old is not None and old["kind"] == "document" and kind != "document":
        if conn.execute("SELECT 1 FROM documents WHERE uri = ?", (uri,)).fetchone():
            raise ValueError("An indexed document must retain kind 'document'")
    if old is not None and (old["title"], old["text"]) != (title, text):
        conn.execute("DELETE FROM item_vecs WHERE item_uri = ?", (uri,))
    conn.execute("""
        INSERT INTO items(uri, origin_app, kind, title, text, meta, sphere, project, world,
                          by_app, source_uri, created_at, recorded_from, valid_from, valid_to)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(uri) DO UPDATE SET kind = excluded.kind, title = excluded.title,
          text = excluded.text, meta = excluded.meta, sphere = excluded.sphere,
          project = excluded.project, world = excluded.world, by_app = excluded.by_app,
          source_uri = excluded.source_uri, recorded_from = excluded.recorded_from,
          valid_from = excluded.valid_from, valid_to = excluded.valid_to
    """, (uri, origin_app, kind, title, text, meta, *scope, *fields))
    return raw_item(conn, uri)


def _missing_receipt(conn, writer, key, fingerprint):
    row = conn.execute("SELECT * FROM outbox_seen WHERE by_app = ? AND key = ?",
                       (writer, key)).fetchone()
    if row is not None:
        if row["fingerprint"] != fingerprint:
            raise IdempotencyConflict("Idempotency key already used for a different request")
        return False, record(conn, row, ("result",))["result"]
    return True, None


#: (vector table, parent table, the text a vector stands for). The item text is the one ``put_item`` embeds.
_VECTOR_SPACES = (("item_vecs", "items", "trim(p.title || char(10) || p.text)"), ("chunk_vecs", "chunks", "p.text"))
#: Row-for-row copies an importer keeps for the way back; they are found by words, not by meaning.
RAW_KINDS = ("brain-record", "migration-record", "migration", "history")
_VECTOR_TEXT_LIMIT = 8000


def _raw_kinds_clause(parent: str) -> str:
    return " AND p.kind NOT IN (" + ", ".join(f"'{kind}'" for kind in RAW_KINDS) + ")" if parent == "items" else ""


class Store:
    def __init__(self, path: Path, embedder=None):
        self.path = path
        self.embedder = embedder
        with closing(self._connect()) as conn:
            deadline = monotonic() + 10
            while True:
                try:
                    conn.execute("PRAGMA journal_mode = WAL").fetchone()
                    break
                except sqlite3.OperationalError as exc:
                    if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY or monotonic() >= deadline:
                        raise
                    sleep(0.01)
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                migrate(conn)

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def _transaction(self, *, write=False):
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn

    def _write(self, operation, writer, key, args, save, *, prepare=None):
        if key is not None:
            string(key, "idempotency_key")
            fingerprint = hashlib.sha256(dump([operation, args]).encode("utf-8")).hexdigest()
            with self._transaction() as conn:
                missing, result = _missing_receipt(conn, writer, key, fingerprint)
                if not missing:
                    return result

        prepared = prepare() if prepare is not None else None
        with self._transaction(write=True) as conn:
            if key is not None:
                missing, result = _missing_receipt(conn, writer, key, fingerprint)
                if not missing:
                    return result
            now = instant()
            result = save(conn, now, prepared)
            if key is not None:
                fields = provenance(conn, writer, {"operation": operation}, now, now, None)
                conn.execute("""
                    INSERT INTO outbox_seen(uri, key, operation, fingerprint, result,
                                            by_app, source_uri, created_at, recorded_from,
                                            valid_from, valid_to)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (local_uri("receipt"), key, operation, fingerprint, dump(result), *fields))
            return result

    def put_item(self, uri, kind, title, text="", scope=None, source=None, valid_from=None, meta=None,
                 *, valid_to=None, by_app=None, idempotency_key=None) -> dict:
        ref = reference(uri)
        uri = ref.uri
        kind, title = string(kind, "kind"), string(title, "title", empty=True)
        text = string(text, "text", empty=True)
        requested_scope = scope_values(scope) if scope is not None else None
        writer = ref.app if by_app is None else string(by_app, "by_app")
        source = uri if source is None else source
        start, end = interval(valid_from, valid_to)
        meta = dump({} if meta is None else meta)
        corpus = [f"{title}\n{text}".strip()] if title.strip() or text.strip() else []

        def save(conn, now, vectors):
            existing = raw_item(conn, uri)
            item_start, item_end = _write_interval(start, end, now, existing)
            item_scope = requested_scope or (row_scope(existing) if existing else DEFAULT_SCOPE)
            fields = provenance(conn, writer, source, now, item_start, item_end)
            row = _save_item(conn, uri, ref.app, kind, title, text, meta, item_scope, fields)
            if vectors is not None:
                model, dim, blobs = vectors
                save_vector(conn, "item_vecs", uri, model, dim, blobs[0], fields)
            return record(conn, row, ("meta",))

        return self._write("put_item", writer, idempotency_key,
                           (uri, kind, title, text, requested_scope, source, start, end, meta), save,
                           prepare=lambda: embed_documents(self.embedder, corpus))

    def get_item(self, uri, *, scope=None, as_of=None, include_silenced=False) -> dict | None:
        uri, scope, valid = reference(uri).uri, scope_values(scope), instant(as_of)
        with self._transaction() as conn:
            row = raw_item(conn, uri)
            if row is not None and is_visible(row, scope, valid, include_silenced=include_silenced):
                return record(conn, row, ("meta",))
        return None

    def _visibility(self, operation, uri, scope, by_app, key, owner_app):
        ref = reference(uri)
        uri, requested = ref.uri, scope_values(scope)
        writer = ref.app if by_app is None else string(by_app, "by_app")
        silence = operation == "silence"
        # Without a scope, the app that published the item may still hide or show it in whatever scope it has: an app
        # writes items in its own scopes, and the family's client sends no scope with silence and restore. Any other
        # caller, or an item of another app, still needs the item's scope, and gets the same answer as for a missing
        # uri, so nothing tells it the item exists elsewhere.
        owner = string(owner_app, "owner_app").strip().lower() if owner_app and scope is None else ""
        args = (uri, requested) if not owner else (uri, requested, owner)

        def save(conn, now, _):
            row = raw_item(conn, uri)
            if row is None or (row_scope(row) != requested and (not owner or row["origin_app"] != owner)):
                return None
            if (row["silenced_at"] is not None) != silence:
                conn.execute("UPDATE items SET silenced_at = ? WHERE uri = ?",
                             (now if silence else None, uri))
            return record(conn, raw_item(conn, uri), ("meta",))

        return self._write(operation, writer, key, args, save)

    def silence(self, uri, *, scope=None, by_app=None, idempotency_key=None, owner_app=None) -> dict | None:
        """Hide an item from recall. ``owner_app`` is the app that asks, as the hub names it (never a field the caller
        writes itself): when no ``scope`` is given and the item was published by that app, its own scope is used."""
        return self._visibility("silence", uri, scope, by_app, idempotency_key, owner_app)

    def restore(self, uri, *, scope=None, by_app=None, idempotency_key=None, owner_app=None) -> dict | None:
        """Show a silenced item again; ``owner_app`` as in :meth:`silence`."""
        return self._visibility("restore", uri, scope, by_app, idempotency_key, owner_app)

    def link(self, from_uri, to_uri, rel, from_label="", to_label="", by_app="",
             *, scope=None, source=None, valid_from=None, valid_to=None, idempotency_key=None) -> dict:
        ref = reference(from_uri)
        from_uri, to_uri = ref.uri, reference(to_uri).uri
        rel = string(rel, "rel")
        from_label = string(from_label, "from_label", empty=True)
        to_label = string(to_label, "to_label", empty=True)
        writer = ref.app if by_app in ("", None) else string(by_app, "by_app")
        requested_scope = scope_values(scope) if scope is not None else None
        source = from_uri if source is None else source
        start, end = interval(valid_from, valid_to)

        def save(conn, now, _):
            known = {row_scope(row) for uri in (from_uri, to_uri)
                     if (row := raw_item(conn, uri)) is not None}
            edge_scope = requested_scope or next(iter(known), DEFAULT_SCOPE)
            if known - {edge_scope}:
                raise ValueError("Registered endpoints must match the link scope")
            match = f"from_uri = ? AND to_uri = ? AND rel = ? AND {SCOPE_SQL}"
            params = (from_uri, to_uri, rel, *edge_scope)
            old = conn.execute(f"SELECT * FROM edges WHERE {match}", params).fetchone()
            edge_start, edge_end = _write_interval(start, end, now, old)
            fields = provenance(conn, writer, source, now, edge_start, edge_end)
            conn.execute("""
                INSERT INTO edges(uri, from_uri, to_uri, rel, from_label, to_label,
                                  sphere, project, world, by_app, source_uri, created_at,
                                  recorded_from, valid_from, valid_to)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(from_uri, to_uri, rel, sphere, project, world) DO UPDATE SET
                  from_label = excluded.from_label, to_label = excluded.to_label,
                  by_app = excluded.by_app, source_uri = excluded.source_uri,
                  recorded_from = excluded.recorded_from, valid_from = excluded.valid_from,
                  valid_to = excluded.valid_to
            """, (local_uri("edge"), from_uri, to_uri, rel, from_label, to_label, *edge_scope, *fields))
            return record(conn, conn.execute(f"SELECT * FROM edges WHERE {match}", params).fetchone())

        return self._write("link", writer, idempotency_key,
                           (from_uri, to_uri, rel, from_label, to_label, requested_scope,
                            source, start, end), save)

    def around(self, uri, depth=1, *, scope=None, as_of=None) -> dict:
        uri, scope, valid = reference(uri).uri, scope_values(scope), instant(as_of)
        if type(depth) is not int or depth < 0:
            raise ValueError("depth must be a nonnegative integer")
        with self._transaction() as conn:
            return Neighborhood(conn, scope, valid).around(uri, depth)

    def put_fact(self, entity_uri, attribute, value, valid_from=None, valid_to=None, evidence=None,
                 state="proposed", *, scope=None, source=None, by_app=None, idempotency_key=None) -> dict:
        ref = reference(entity_uri)
        entity_uri, attribute = ref.uri, string(attribute, "attribute")
        if state not in STATES:
            raise ValueError("state must be proposed, ratified or superseded")
        writer = ref.app if by_app is None else string(by_app, "by_app")
        source = (evidence if evidence is not None else entity_uri) if source is None else source
        value, evidence = dump(value), dump(evidence)
        requested_scope = scope_values(scope) if scope is not None else None
        start, end = interval(valid_from, valid_to)

        def save(conn, now, _):
            item = raw_item(conn, entity_uri)
            entity_scope = row_scope(item) if item is not None else None
            if requested_scope is not None and entity_scope is not None and requested_scope != entity_scope:
                raise ValueError("Registered entity must match the fact scope")
            fact_scope = requested_scope or entity_scope or DEFAULT_SCOPE
            return write_fact(conn, entity_uri, attribute, value, evidence, state, fact_scope,
                              writer, source, now, start, end)

        return self._write("put_fact", writer, idempotency_key,
                           (entity_uri, attribute, value, evidence, state, requested_scope,
                            source, start, end), save)

    def facts(self, entity_uri, as_of=None, believed_at=None, *, scope=None, states=None) -> list[dict]:
        entity_uri, scope = reference(entity_uri).uri, scope_values(scope)
        valid = instant(as_of)
        recorded = instant(believed_at) if believed_at is not None else None
        with self._transaction() as conn:
            item = raw_item(conn, entity_uri)
            if item is not None and (row_scope(item) != scope or item["silenced_at"] is not None):
                return []
            return read_facts(conn, entity_uri, scope, valid, recorded, states)

    def add_document(self, uri, title, origin, chunks, scope=None, *, valid_from=None,
                     valid_to=None, by_app=None, idempotency_key=None) -> dict:
        ref = reference(uri)
        uri, title = ref.uri, string(title, "title", empty=True)
        requested_scope = scope_values(scope) if scope is not None else None
        writer = ref.app if by_app is None else string(by_app, "by_app")
        origin = uri if origin is None else origin
        start, end = interval(valid_from, valid_to)
        if not isinstance(chunks, (list, tuple)):
            raise ValueError("chunks must be a list of {locator, text} objects")
        fragments = {}
        for chunk in chunks:
            if not isinstance(chunk, dict) or set(chunk) != {"locator", "text"}:
                raise ValueError("Each chunk must contain locator and text")
            locator = string(chunk["locator"], "locator")
            if locator in fragments:
                raise ValueError("Chunk locators must be unique within the document")
            fragments[locator] = string(chunk["text"], "text", empty=True)
        revision = "sha256:" + hashlib.sha256(
            dump([title, origin, list(fragments.items())]).encode("utf-8")
        ).hexdigest()
        corpus = [fragment for fragment in fragments.values() if fragment.strip()]
        if title.strip():
            corpus.insert(0, title)

        def save(conn, now, vectors):
            old = conn.execute("SELECT * FROM documents WHERE uri = ?", (uri,)).fetchone()
            existing = raw_item(conn, uri)
            doc_start, doc_end = _write_interval(start, end, now, existing)
            doc_scope = requested_scope or (row_scope(existing) if existing else DEFAULT_SCOPE)
            fields = provenance(conn, writer, origin, now, doc_start, doc_end)
            row = _save_item(conn, uri, ref.app, "document", title, "", "{}", doc_scope, fields)
            conn.execute("""
                INSERT INTO documents(uri, revision, by_app, source_uri, created_at,
                                      recorded_from, valid_from, valid_to)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(uri) DO UPDATE SET revision = excluded.revision,
                  by_app = excluded.by_app, source_uri = excluded.source_uri,
                  recorded_from = excluded.recorded_from, valid_from = excluded.valid_from,
                  valid_to = excluded.valid_to
            """, (uri, revision, *fields))
            if old is not None and old["revision"] != revision:
                conn.execute("DELETE FROM chunks WHERE document_uri = ?", (uri,))
            if vectors is not None:
                model, dim, blobs = vectors
                blobs = iter(blobs)
                if title.strip():
                    save_vector(conn, "item_vecs", uri, model, dim, next(blobs), fields)
            for ordinal, (locator, text) in enumerate(fragments.items()):
                chunk = conn.execute("""
                    INSERT INTO chunks(uri, document_uri, ordinal, locator, text, by_app,
                                       source_uri, created_at, recorded_from, valid_from, valid_to)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(document_uri, locator) DO UPDATE SET
                      by_app = excluded.by_app, source_uri = excluded.source_uri,
                      recorded_from = excluded.recorded_from, valid_from = excluded.valid_from,
                      valid_to = excluded.valid_to
                    RETURNING uri
                """, (local_uri("chunk"), uri, ordinal, locator, text, *fields)).fetchone()
                if vectors is not None and text.strip():
                    save_vector(conn, "chunk_vecs", chunk["uri"], model, dim, next(blobs), fields)
            return {**record(conn, row, ("meta",)), "revision": revision,
                    "origin": origin, "chunk_count": len(fragments)}

        return self._write("add_document", writer, idempotency_key,
                           (uri, requested_scope, start, end, revision), save,
                           prepare=lambda: embed_documents(self.embedder, corpus))

    def vector_coverage(self) -> dict:
        """How many items and fragments have a vector, by model, and how many could have one."""
        out = {}
        with self._transaction() as conn:
            for table, parent, body in _VECTOR_SPACES:
                kinds = _raw_kinds_clause(parent)
                out[parent] = {
                    "with_text": conn.execute(f"SELECT COUNT(*) FROM {parent} p WHERE trim({body}) != ''{kinds}").fetchone()[0],
                    "by_model": {f'{r["model"]}:{r["dim"]}': r["n"] for r in conn.execute(
                        f"SELECT model, dim, COUNT(*) AS n FROM {table} GROUP BY model, dim")},
                }
        return out

    def embed_missing(self, limit: int = 256) -> dict:
        """Give a vector, under the model in use, to items and fragments saved while no model answered or under
        another model. One batch per call; raw migration records are left to word search. Returns
        ``{status, model, dim, embedded}``; ``embedded == 0`` with status ``available`` means nothing is left."""
        probe = _batches(self.embedder, ["vector"])
        if probe[0] is None:
            return {"status": probe[1], "embedded": 0}
        model, dim, _ = probe[0]
        embedded = 0
        for table, parent, body in _VECTOR_SPACES:
            if embedded >= limit:
                break
            with self._transaction() as conn:
                rows = conn.execute(f"""
                    SELECT p.uri, {body} AS body, p.by_app, p.source_uri, p.created_at, p.recorded_from,
                           p.valid_from, p.valid_to
                    FROM {parent} p
                    WHERE trim({body}) != ''{_raw_kinds_clause(parent)} AND NOT EXISTS (
                        SELECT 1 FROM {table} v WHERE v.item_uri = p.uri AND v.model = ? AND v.dim = ?)
                    LIMIT ?""", (model, dim, limit - embedded)).fetchall()
            if not rows:
                continue
            data, status = _batches(self.embedder, [row["body"][:_VECTOR_TEXT_LIMIT] for row in rows])
            if data is None or (data[0], data[1]) != (model, dim):
                return {"status": status if data is None else "embedding_unavailable", "model": model, "dim": dim,
                        "embedded": embedded}
            with self._transaction(write=True) as conn:
                for row, blob in zip(rows, data[2]):
                    if conn.execute(f"SELECT 1 FROM {parent} WHERE uri = ?", (row["uri"],)).fetchone():
                        save_vector(conn, table, row["uri"], model, dim, blob, tuple(row)[2:])
            embedded += len(rows)
        return {"status": "available", "model": model, "dim": dim, "embedded": embedded}

    def recall(self, query, scope=None, kinds=None, as_of=None, limit=10, *, source_app=None,
               granularity="document", per_document=PER_DOCUMENT, match=None, order=None, offset=None,
               **paged) -> list[dict]:
        return self.recall_details(query, scope, kinds, as_of, limit, source_app=source_app,
                                   granularity=granularity, per_document=per_document,
                                   match=match, order=order, offset=offset, **paged)["hits"]

    def substring_index_status(self) -> dict:
        """The state of the trigram index behind ``match: "substring"`` (see ``_substring``)."""
        with self._transaction() as conn:
            return _substring.status(conn)

    def build_substring_index(self, *, wait=True) -> dict:
        """Build the trigram index behind ``match: "substring"``: now (``wait``) or in a thread of its own."""
        if wait:
            return _substring.build(self)
        _substring.start(self)
        return self.substring_index_status()

    def recall_details(self, query, scope=None, kinds=None, as_of=None, limit=10, *, source_app=None,
                       granularity="document", per_document=PER_DOCUMENT, match=None, order=None,
                       offset=None, prefix=None, with_title=None, meta=None, locator_prefix=None,
                       locator_prefix_not=None, order_by=None, freshness=None) -> dict:
        """Hybrid recall. Naming any of ``match`` (any|all|text|phrase|substring), ``order`` (relevance|recent),
        ``offset``, ``prefix``, ``with_title``, ``meta``, ``locator_prefix``, ``locator_prefix_not`` or
        ``order_by`` gives the paged answer of ``_paged``, which adds ``match``, ``order``, ``offset``, ``total``,
        ``has_more``, ``terms`` and ``freshness``; leaving them all out gives the classic answer unchanged.
        ``freshness`` (true or false) adds or leaves out the ``freshness`` block of ``_freshness`` in either."""
        query, scope, valid = string(query, "query", empty=True), scope_values(scope), instant(as_of)
        if kinds is not None:
            if not isinstance(kinds, (tuple, list)):
                raise ValueError("kinds must be a list of strings")
            kinds = tuple(string(kind, "kind") for kind in kinds)
        if type(limit) is not int or limit < 0:
            raise ValueError("limit must be a nonnegative integer")
        if source_app is not None:
            string(source_app, "source_app")
        if granularity not in GRANULARITIES:
            raise ValueError("granularity must be one of: " + ", ".join(GRANULARITIES))
        if type(per_document) is not int or per_document < 1:
            raise ValueError("per_document must be a positive integer")
        if freshness is not None and type(freshness) is not bool:
            raise ValueError("freshness must be true or false")
        named = {"prefix": prefix, "with_title": with_title, "meta": meta, "locator_prefix": locator_prefix,
                 "locator_prefix_not": locator_prefix_not, "order_by": order_by}
        paged = (match is not None or order is not None or offset is not None
                 or any(value is not None for value in named.values()))
        if paged:
            match = "any" if match is None else match
            order = "relevance" if order is None else order
            offset = 0 if offset is None else offset
            if not isinstance(match, str) or match not in MATCHES:
                raise ValueError("match must be one of: " + ", ".join(MATCHES))
            if not isinstance(order, str) or order not in ORDERS:
                raise ValueError("order must be one of: " + ", ".join(ORDERS))
            if type(offset) is not int or offset < 0:
                raise ValueError("offset must be a nonnegative integer")
            options = paged_options(match, order, **named)
            text = Text(query, match, options.prefix)
            if text.substring and text.expr is not None and kinds != ():
                self._substring_ready()
            # Meaning adds hits with match=any and orders the head by relevance; newest-first text needs none.
            wanted = query.strip() and kinds != () and (match == "any" or (order == "relevance" and limit))
        else:
            wanted = query.strip() and limit and kinds != ()
        vector, status = (embed_query(self.embedder, query) if wanted
                          else (None, "no_model" if self.embedder is None else "not_searched"))
        with self._transaction() as conn:
            if paged and granularity == "passage":
                answer = search_paged_passages(conn, query, scope, kinds, valid, limit, offset, source_app, vector,
                                               status, match, order, per_document, options, text)
            elif paged:
                answer = search_paged_documents(conn, query, scope, kinds, valid, limit, offset, source_app, vector,
                                                status, match, order, options, text)
            elif granularity == "passage":
                answer = search_passages(conn, query, scope, kinds, valid, limit, source_app, vector, status,
                                         per_document)
            else:
                answer = search(conn, query, scope, kinds, valid, limit, source_app, vector, status)
            if paged if freshness is None else freshness:
                apps = ({source_app} if source_app is not None
                        else _freshness.apps_of(conn, [hit["uri"] for hit in answer["hits"]]))
                answer["freshness"] = _freshness.freshness(conn, Path(self.path).parent, apps, scope)
            return answer

    def _substring_ready(self):
        """Raise ``SubstringIndexNotReady`` (and start the build) unless the trigram index is ready."""
        with self._transaction() as conn:
            if _substring.ready(conn):
                return
        _substring.start(self)
        with self._transaction() as conn:
            current = _substring.status(conn)
        if current["state"] == "absent":
            current = {"state": "building", "rows_done": 0, "rows_total": 0}
        raise SubstringIndexNotReady(current)

    def log_usage(self, actor, uri, action, context=None, *, source=None, by_app=None,
                  idempotency_key=None) -> dict:
        uri, actor = reference(uri).uri, string(actor, "actor")
        action = string(action, "action")
        writer = "mopple" if by_app is None else string(by_app, "by_app")
        source = uri if source is None else source
        context = dump(context)

        def save(conn, now, _):
            fields = provenance(conn, writer, source, now, now, None)
            row = conn.execute("""
                INSERT INTO usage(uri, actor, item_uri, action, context, by_app, source_uri,
                                  created_at, recorded_from, valid_from, valid_to)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *
            """, (local_uri("usage"), actor, uri, action, context, *fields)).fetchone()
            return record(conn, row, ("context",))

        return self._write("log_usage", writer, idempotency_key, (actor, uri, action, context, source), save)


def open_store(data_dir, *, embedder=None) -> Store:
    directory = Path(data_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    return Store(directory / "mopple.db", embedder)
