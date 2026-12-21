"""Persistent knowledge items, scoped graph, temporal facts, and recall."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Lock
from time import monotonic, sleep

from ._embeddings import _batches, embed_documents, embed_query, save_vector
from ._facts import read_facts, write_fact
from ._graph import Neighborhood, is_visible, raw_item
from ._migrations import migrate
from . import _annotate, _examples, _freshness, _impact, _pace, _recent, _related, _revisions, _substring, _vector_index
from ._paged import MATCHES, ORDERS, Text
from ._paged import options as paged_options
from ._paged import search_documents as search_paged_documents
from ._paged import search_passages as search_paged_passages
from ._passages import GRANULARITIES, PER_DOCUMENT
from ._passages import search as search_passages
from ._recall import DATE_FIELDS, search
from ._records import (
    DEFAULT_SCOPE, SCOPE_SQL, STATES, IdempotencyConflict, dump, instant, interval,
    local_uri, provenance, record, reference, row_scope, scope_values, string,
)
from ._substring import SubstringIndexNotReady

__all__ = ["IdempotencyConflict", "Store", "SubstringIndexNotReady", "open_store"]


def _read_scope(scope, mode):
    """The scope columns to constrain, from the sphere down to the world."""
    if mode is None:
        return scope_values(scope)
    if mode == "all" and (scope is None or scope == {}):
        return ()
    if mode in ("sphere", "project") and isinstance(scope, dict) and scope.get("sphere"):
        exact = scope_values(scope)
        if mode == "sphere":
            return exact[:1]
        if exact[1]:
            return exact[:2]
    raise ValueError("Use all without scope, sphere with a sphere, or project with a sphere and project")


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


#: Connections the store of a running app leaves open between calls; more calls at once open their own.
_KEPT = 6


class Store:
    def __init__(self, path: Path, embedder=None, *, live=False):
        self.path = path
        self.embedder = embedder
        # Closing a connection unmaps the whole file and drops its pages: on a large store that is tens of
        # milliseconds of every call. A running app keeps a few open; a script or a test closes each one.
        self._idle: list | None = [] if live else None
        self._idle_lock = Lock()
        self.pace = _pace.of(path) if live else None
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
        conn = sqlite3.connect(self.path, timeout=10, check_same_thread=self._idle is None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA mmap_size = 2147483648")
        return conn

    @contextmanager
    def _transaction(self, *, write=False):
        begin = "BEGIN IMMEDIATE" if write else "BEGIN"
        if self._idle is None:
            with closing(self._connect()) as conn, conn:
                conn.execute(begin)
                yield conn
            return
        with self._idle_lock:
            conn = self._idle.pop() if self._idle else None
        conn = conn or self._connect()
        done = False
        try:
            with conn:
                conn.execute(begin)
                yield conn
            done = True
        finally:
            with self._idle_lock:
                keep = done and len(self._idle) < _KEPT
                if keep:
                    self._idle.append(conn)
            if not keep:
                conn.close()

    def pace_pulse(self) -> dict:
        """How the searches of this store are going (see ``_pace``)."""
        return (self.pace or _pace.of(self.path)).pulse()

    def close(self):
        """Close the connections kept between calls."""
        if self._idle is not None:
            with self._idle_lock:
                idle, self._idle[:] = list(self._idle), []
            for conn in idle:
                conn.close()

    def warm(self) -> dict:
        """Read what the first search by meaning needs: the model and the matrix of its vectors. Answers the model,
        how many vectors are ready and the seconds it took."""
        started = monotonic()
        backend = getattr(self.embedder, "_backend", None)
        if hasattr(backend, "_load"):
            backend._load()
        vector, status = embed_query(self.embedder, "memory")
        ready = 0
        if vector is not None and _vector_index.available():
            with self._transaction() as conn:
                ready = len(_vector_index._space(conn, conn.execute("PRAGMA database_list").fetchone()[2],
                                                 vector[0], vector[1]).keys)
        return {"status": status, "model": vector[0] if vector else None, "vectors": ready,
                "seconds": round(monotonic() - started, 2)}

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

    def get_item(self, uri, *, scope=None, scope_mode=None, as_of=None, include_silenced=False) -> dict | None:
        uri, scope, valid = reference(uri).uri, _read_scope(scope, scope_mode), instant(as_of)
        with self._transaction() as conn:
            row = raw_item(conn, uri)
            if row is not None and row_scope(row)[:len(scope)] == scope and is_visible(
                    row, row_scope(row), valid, include_silenced=include_silenced):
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

    def delete_item(self, uri, *, scope=None, by_app=None, idempotency_key=None, owner_app=None,
                    force=False) -> dict | None:
        """Remove an item for good, with what hangs only from it: its vectors, its document and chunks, its facts,
        its links and its usage marks. Revision links stay: they are the record of what was derived from what.

        Meant for the owner and for clearing test data. An item still visible in recall is refused unless ``force``:
        silence it first, so a delete never surprises a reader. Scope and ``owner_app`` work as in :meth:`silence`;
        None means no item matches."""
        ref = reference(uri)
        uri, requested = ref.uri, scope_values(scope)
        writer = ref.app if by_app is None else string(by_app, "by_app")
        owner = string(owner_app, "owner_app").strip().lower() if owner_app and scope is None else ""
        args = (uri, requested, bool(force)) if not owner else (uri, requested, bool(force), owner)

        def save(conn, now, _):
            row = raw_item(conn, uri)
            if row is None or (row_scope(row) != requested and (not owner or row["origin_app"] != owner)):
                return None
            if row["silenced_at"] is None and not force:
                raise ValueError("The item is still visible: silence it first, or pass force to delete it anyway.")
            removed = {}
            facts = [r["uri"] for r in conn.execute("SELECT uri FROM facts WHERE entity_uri = ?", (uri,))]
            if facts:
                marks = ",".join("?" * len(facts))
                conn.execute(f"UPDATE facts SET supersedes = NULL WHERE supersedes IN ({marks})", facts)
            removed["facts"] = conn.execute("DELETE FROM facts WHERE entity_uri = ?", (uri,)).rowcount
            removed["edges"] = conn.execute("DELETE FROM edges WHERE from_uri = ? OR to_uri = ?", (uri, uri)).rowcount
            removed["usage"] = conn.execute("DELETE FROM usage WHERE item_uri = ?", (uri,)).rowcount
            removed["chunks"] = conn.execute("DELETE FROM chunks WHERE document_uri = ?", (uri,)).rowcount
            removed["documents"] = conn.execute("DELETE FROM documents WHERE uri = ?", (uri,)).rowcount
            conn.execute("DELETE FROM items WHERE uri = ?", (uri,))
            return {"uri": uri, "deleted": True, "was_silenced": row["silenced_at"] is not None,
                    "origin_app": row["origin_app"], "removed": removed, "deleted_at": now}

        return self._write("delete", writer, idempotency_key, args, save)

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

    def link_revision(self, *, request_id, scope, source, result, relation, by_app=None) -> dict:
        return _revisions.link_revision(self, request_id=request_id, scope=scope, source=source,
                                        result=result, relation=relation, by_app=by_app)

    def delivery_receipt(self, request_id, *, keys, writer=None) -> dict | None:
        """The receipt a family delivery left under one of ``keys`` (``{operation, by_app, result}``), the writer's own
        first; ``None`` when nothing was written for that request."""
        string(request_id, "request_id")
        marks = ",".join("?" for _ in keys)
        with self._transaction() as conn:
            rows = conn.execute(f"SELECT * FROM outbox_seen WHERE key IN ({marks}) ORDER BY created_at",
                                tuple(keys)).fetchall()
            if not rows:
                return None
            row = next((r for r in rows if writer and r["by_app"] == writer), rows[0])
            result = record(conn, row, ("result",))["result"]
        return {"operation": row["operation"], "by_app": row["by_app"], "result": result}

    def derivatives(self, *, scope, source, relation=None, cursor=None, limit=30, direction="outgoing") -> dict:
        return _revisions.derivatives(self, scope=scope, source=source, relation=relation,
                                      cursor=cursor, limit=limit, direction=direction)

    def impact(self, uri, **options) -> dict:
        """The works made from a source in every project and what each needs when it changes (see ``_impact``)."""
        return _impact.impact(self, uri=uri, **options)

    def stale_sources(self, *, limit=20) -> dict:
        """The sources that changed after something was made from them."""
        return _impact.stale(self, limit=limit)

    def mark_updated(self, *, work_uri, source_uri, request_id=None) -> dict:
        """Record that a work was brought up to date with what its source is now."""
        return _impact.mark_updated(self, work_uri=work_uri, source_uri=source_uri, request_id=request_id)

    def related(self, *, uri, scope=None, limit=6) -> dict:
        return _related.related(self, uri=uri, scope=scope, limit=limit)

    def ref_status(self, *, scope=None, refs) -> dict:
        return _revisions.ref_status(self, scope=scope, refs=refs)

    def record_procedure_example(self, *, request_id, scope, goal, result_kind, procedure, run, output,
                                 checks, by_app=None) -> dict:
        return _examples.record_example(self, request_id=request_id, scope=scope, goal=goal, result_kind=result_kind,
                                        procedure=procedure, run=run, output=output, checks=checks, by_app=by_app)

    def procedure_examples(self, *, scope=None, scope_mode=None, goal="", result_kind=None, limit=20) -> dict:
        return _examples.procedure_examples(self, scope=scope, scope_mode=scope_mode, goal=goal, result_kind=result_kind, limit=limit)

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

    def reviewed_references(self, kind, query, limit) -> list[dict]:
        """Resolve archive IDs without copying personal text into the family search index."""
        import json
        import re
        import unicodedata

        scope = {"sphere": "personal", "project": "dorian-archive", "world": None}

        def words(text):
            folded = "".join(c for c in unicodedata.normalize("NFD", text.casefold())
                             if unicodedata.category(c) != "Mn")
            return set(re.findall(r"\w+", folded))

        terms = words(query)
        matches = []
        if terms:
            with self._transaction() as db:
                for uri, raw in db.execute(
                    """SELECT uri, meta FROM items WHERE origin_app='dorian' AND kind=?
                       AND sphere='personal' AND project='dorian-archive' AND world=''
                       AND silenced_at IS NULL AND json_extract(meta, '$.state')='confirmed'
                       ORDER BY uri""", (kind,)
                ):
                    row = json.loads(raw)
                    if kind == "claim":
                        if row.get("kind") != "owner_statement" or row.get("subject") != "owner":
                            continue
                        body = row
                    else:
                        body = row.get("payload") or {}
                    tokens = words(f"{body.get('title', '')} {body.get('text', '')}")
                    if terms <= tokens:
                        matches.append({"uri": uri, "scope": scope, "kind": kind})
                        if len(matches) == limit:
                            break
        return matches

    def recall_details(self, *args, **kwargs) -> dict:
        """The answer of ``_recall_details``; the store of a running app adds ``pace`` (``ms`` and ``state``)."""
        if self.pace is None:
            return self._recall_details(*args, **kwargs)
        try:
            with self.pace.track("recall") as taken:
                answer = self._recall_details(*args, **kwargs)
        except ValueError:
            self.pace.forgive()          # a wrong question says nothing about the memory
            raise
        answer["pace"] = taken
        return answer

    def _recall_details(self, query, scope=None, kinds=None, as_of=None, limit=10, *, source_app=None,
                       granularity="document", per_document=PER_DOCUMENT, match=None, order=None,
                       offset=None, prefix=None, with_title=None, meta=None, locator_prefix=None,
                       locator_prefix_not=None, order_by=None, freshness=None, dates=None, facets=None,
                       matched_terms=None, scope_mode=None, compact_source=False) -> dict:
        """Hybrid recall. Naming any of ``match`` (any|all|text|phrase|substring), ``order`` (relevance|recent),
        ``offset``, ``prefix``, ``with_title``, ``meta``, ``locator_prefix``, ``locator_prefix_not`` or
        ``order_by`` gives the paged answer of ``_paged``, which adds ``match``, ``order``, ``offset``, ``total``,
        ``has_more``, ``terms`` and ``freshness``; leaving them all out gives the classic answer unchanged.
        ``freshness`` (true or false) adds or leaves out the ``freshness`` block of ``_freshness`` in either.
        ``dates`` (true or false) adds or leaves out ``valid_from``, ``valid_to`` and ``recorded_from`` on each hit (the
        item's; a passage's document's): the paged answer has them unless false, the classic one only when true.
        ``source_app`` may be one app or a list of apps (``IN``; ``total`` stays exact). ``facets`` (a list of
        ``origin_app`` and ``kind``) gives the paged answer with ``facets``: counts of matching non-history records by each,
        in one aggregation (``_annotate``). ``matched_terms`` true adds to each hit the words of the query found in
        the text it cites (``matched_terms``) and the words of that text they matched (``matched_words``)."""
        query, scope, valid = string(query, "query", empty=True), _read_scope(scope, scope_mode), instant(as_of)
        if kinds is not None:
            if not isinstance(kinds, (tuple, list)):
                raise ValueError("kinds must be a list of strings")
            kinds = tuple(string(kind, "kind") for kind in kinds)
        if type(limit) is not int or limit < 0:
            raise ValueError("limit must be a nonnegative integer")
        if isinstance(source_app, (list, tuple)):
            if not 1 <= len(source_app) <= 50:
                raise ValueError("source_app must be an app or a list of 1 to 50 apps")
            source_app = tuple(dict.fromkeys(string(app, "source_app") for app in source_app))
        elif source_app is not None:
            string(source_app, "source_app")
        facets = _annotate.check_facets(facets)
        if matched_terms is not None and type(matched_terms) is not bool:
            raise ValueError("matched_terms must be true or false")
        if granularity not in GRANULARITIES:
            raise ValueError("granularity must be one of: " + ", ".join(GRANULARITIES))
        if type(per_document) is not int or per_document < 1:
            raise ValueError("per_document must be a positive integer")
        if dates is not None and type(dates) is not bool:
            raise ValueError("dates must be true or false")
        if freshness is not None and type(freshness) is not bool:
            raise ValueError("freshness must be true or false")
        named = {"prefix": prefix, "with_title": with_title, "meta": meta, "locator_prefix": locator_prefix,
                 "locator_prefix_not": locator_prefix_not, "order_by": order_by}
        paged = (match is not None or order is not None or offset is not None
                 or any(value is not None for value in named.values()) or bool(facets))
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
                                               status, match, order, per_document, options, text, facets=facets)
            elif paged:
                answer = search_paged_documents(conn, query, scope, kinds, valid, limit, offset, source_app, vector,
                                                status, match, order, options, text, facets=facets)
            elif granularity == "passage":
                answer = search_passages(conn, query, scope, kinds, valid, limit, source_app, vector, status,
                                         per_document)
            else:
                answer = search(conn, query, scope, kinds, valid, limit, source_app, vector, status)
            if paged if freshness is None else freshness:
                apps = (({source_app} if isinstance(source_app, str) else set(source_app)) if source_app is not None
                        else _freshness.apps_of(conn, [hit["uri"] for hit in answer["hits"]]))
                answer["freshness"] = _freshness.freshness(conn, Path(self.path).parent, apps, scope)
            if facets:
                answer.setdefault("facets", {name: {} for name in facets})       # a query with nothing to look for
            if matched_terms:
                _annotate.matched(conn, answer["hits"], text if paged else Text(query, "any"),
                                  with_title=paged and options.with_title)
        if compact_source and granularity == "passage":
            for hit in answer["hits"]:
                source, locator = hit.get("source"), hit.get("locator")
                if isinstance(source, dict) and source.get("store") == "chroma" and locator is not None:
                    chunks = source.get("chunks")
                    if isinstance(chunks, dict):
                        # Several citations can share one source object. Never edit it in place.
                        hit["source"] = {**source, "chunks": {locator: chunks[locator]} if locator in chunks else {}}
        if not (paged if dates is None else dates):
            for hit in answer["hits"]:
                for name in DATE_FIELDS:
                    hit.pop(name, None)
        return answer

    def recent(self, since=None, *, scope=None, scope_mode=None, source_app=None, kinds=None, include_operational=False,
               as_of=None, until=None, limit=50, offset=0, group_by="none", tz_offset_minutes=0, counts=True,
               order_by="recorded_from", freshness=False) -> dict:
        """What was recorded last in one scope, newest first, without a query (see ``_recent``). ``since``: an ISO
        date or timestamp or a duration back from now (``7d``, ``12h``, ``P7D``), None for no lower bound;
        ``source_app``: an app or a list of apps; ``kinds``: only these kinds; the kinds of
        ``_recent.OPERATIONAL_KINDS`` are left out unless ``include_operational`` (or named in ``kinds``). Items are
        the ones visible at ``as_of`` (now by default): not silenced and valid then. ``group_by`` (app, kind, day or
        none) names the group of each item and orders ``groups``; days are dates after ``tz_offset_minutes``.
        ``counts`` false skips ``total``, ``facets`` and ``groups`` (``has_more`` stays exact). ``order_by``:
        ``recorded_from`` (default, read from the index) or ``valid_from`` (the window is sorted). ``freshness``
        true adds the ``freshness`` block of recall (per app of the window, or of ``source_app``: its newest item in
        the scope and its last import), without a query."""
        from datetime import datetime, timezone
        scope = _read_scope(scope, scope_mode)
        now = datetime.now(timezone.utc)
        valid = instant(as_of) if as_of is not None else instant(now)
        start = _recent.since_instant(since, now)
        end = instant(until) if until is not None else "9999"
        apps = None
        if source_app is not None:
            apps = [source_app] if isinstance(source_app, str) else source_app
            if not isinstance(apps, (list, tuple)) or not apps:
                raise ValueError("source_app must be an app or a nonempty list of apps")
            apps = list(dict.fromkeys(string(app, "source_app").strip() for app in apps))
        if kinds is not None:
            if not isinstance(kinds, (list, tuple)):
                raise ValueError("kinds must be a list of strings")
            kinds = tuple(dict.fromkeys(string(kind, "kind") for kind in kinds))
            if not kinds:
                raise ValueError("kinds must name at least one kind")
        if type(limit) is not int or not 0 <= limit <= _recent.MAX_LIMIT:
            raise ValueError(f"limit must be an integer from 0 to {_recent.MAX_LIMIT}")
        if type(offset) is not int or offset < 0:
            raise ValueError("offset must be a nonnegative integer")
        if group_by not in _recent.GROUPS:
            raise ValueError("group_by must be one of: " + ", ".join(_recent.GROUPS))
        if type(tz_offset_minutes) is not int or abs(tz_offset_minutes) > 14 * 60:
            raise ValueError("tz_offset_minutes must be an integer between -840 and 840")
        for name, flag in (("include_operational", include_operational), ("counts", counts),
                           ("freshness", freshness)):
            if type(flag) is not bool:
                raise ValueError(f"{name} must be true or false")
        if order_by not in _recent.ORDER_BY:
            raise ValueError("order_by must be one of: " + ", ".join(_recent.ORDER_BY))
        with self._transaction() as conn:
            answer = _recent.recent(conn, scope, since=start, until=end, valid=valid, apps=apps, kinds=kinds,
                                    include_operational=include_operational, limit=limit, offset=offset,
                                    group_by=group_by, offset_minutes=tz_offset_minutes, counts=counts,
                                    order_by=order_by)
            every = answer.pop("apps")
            if freshness:
                fresh = _freshness.freshness(conn, Path(self.path).parent, every, scope)
                # Without source_app every app of the store is asked; those with nothing in this scope are left out.
                answer["freshness"] = {app: found for app, found in fresh.items()
                                       if apps is not None or found["last_recorded"] is not None}
        scope_out = dict(zip(("sphere", "project", "world"), (part or None for part in scope))) or None
        if scope_mode:
            answer["scope_mode"] = scope_mode
        return {**answer, "since": start, "until": None if until is None else end, "as_of": valid,
                "scope": scope_out, "source_app": apps, "kinds": list(kinds) if kinds else None,
                "tz_offset_minutes": tz_offset_minutes}

    def feed(self, *, before=None, after=None, limit=100, only=None) -> dict:
        """Every item with its text, a page at a time, for the family's search index (see ``_feed``)."""
        from . import _feed
        valid = instant(None)
        with self._transaction() as conn:
            return _feed.uris(conn, valid) if only == "uris" else _feed.feed(conn, valid, before=before, after=after, limit=min(max(int(limit), 1), _feed.MAX_PAGE))

    def get_many(self, uris, *, scope=None, scope_mode=None, as_of=None, include_silenced=False) -> dict:
        """The short card of each item of ``uris`` (one URI or a list of up to ``_recent.MAX_URIS``) visible in the
        scope: ``{"items": [...], "missing": [...]}``, both in the order asked."""
        uris = [uris] if isinstance(uris, str) else uris
        if not isinstance(uris, (list, tuple)) or not uris or len(uris) > _recent.MAX_URIS:
            raise ValueError(f"uris must be a URI or a list of 1 to {_recent.MAX_URIS} URIs")
        uris = [reference(uri).uri for uri in uris]
        scope, valid = _read_scope(scope, scope_mode), instant(as_of)
        if type(include_silenced) is not bool:
            raise ValueError("include_silenced must be true or false")
        with self._transaction() as conn:
            return _recent.cards(conn, uris, scope, valid, include_silenced=include_silenced)

    def scopes(self):
        """Count visible items in each exact scope for the discovery catalogue."""
        valid = instant(None)
        with self._transaction() as conn:
            rows = conn.execute("""
                SELECT sphere, project, world, COUNT(*) FROM items
                WHERE silenced_at IS NULL AND valid_from <= ? AND (valid_to IS NULL OR ? < valid_to)
                GROUP BY sphere, project, world ORDER BY sphere, project, world
            """, (valid, valid))
            return [{"sphere": sphere, "project": project or None, "world": world or None, "count": n}
                    for sphere, project, world, n in rows]

    def item_scopes(self, uri, *, as_of=None) -> list[dict]:
        """The scopes in which ``uri`` is visible (now, or at ``as_of``), as ``{sphere, project, world}``: what the item
        page uses to show a URI that arrived without a scope (one opened from the hub). Silenced or no longer valid
        items count as absent."""
        uri, valid = reference(uri).uri, instant(as_of)
        found: list = []
        with self._transaction() as conn:
            for row in conn.execute("SELECT * FROM items WHERE uri = ?", (uri,)).fetchall():
                scope = row_scope(row)
                if is_visible(row, scope, valid) and scope not in found:
                    found.append(scope)
        return [{"sphere": sphere, "project": project or None, "world": world or None} for sphere, project, world in found]

    def item_page(self, uri, *, scope=None, scope_mode=None, as_of=None, locator=None) -> dict | None:
        """The item, its fragments (up to 500, with ``chunk_count``), its visible links in the scope (in and out)
        and how many facts it has, or None when it is not visible in that scope."""
        uri, scope, valid = reference(uri).uri, _read_scope(scope, scope_mode), instant(as_of)
        with self._transaction() as conn:
            if len(scope) < 3:
                row = raw_item(conn, uri)
                if row is None or row_scope(row)[:len(scope)] != scope:
                    return None
                scope = row_scope(row)
            return _recent.page(conn, uri, scope, valid, locator=locator)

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


def open_store(data_dir, *, embedder=None, live=False) -> Store:
    """The store of ``data_dir``. ``live`` is for a running app: it keeps a few connections open between calls and
    times its searches (``pace``), and each recall says in ``pace`` how long it took."""
    directory = Path(data_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    return Store(directory / "mopple.db", embedder, live=live)
