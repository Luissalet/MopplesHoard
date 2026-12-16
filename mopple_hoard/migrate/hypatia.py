"""Prepare or import a Hypatia study-library snapshot through the Store API.

A run brings the store to the snapshot: what is already there as it should be is left alone (its vectors stay), what
changed is written again, a source that stopped being indexed or was removed is hidden, and one indexed again shows.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import quote

_APP = "hypatia"
_OPERATIONS = ("documents", "chunks", "silences", "citation_items", "citations", "edges")
_LATEST = "9999-12-31T00:00:00+00:00"
_ARRAY = """
CASE WHEN json_valid(payload) THEN
  CASE WHEN json_type(payload) = 'array' THEN payload ELSE '[]' END
ELSE '[]' END
"""


@contextmanager
def _snapshot(source_path):
    uri = Path(source_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        yield db


def _tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}


def _citation_query(tables):
    selects = []
    if {"chats", "chat_messages"} <= tables:
        selects.append("""
            SELECT 'message' AS kind, m.id, c.subject_id, m.created_at, m.citations AS payload
            FROM chat_messages m LEFT JOIN chats c ON c.id = m.chat_id
        """)
    elif {"chats", "chat_messages"} & tables:
        raise ValueError("Both notebook chat tables are required when one is present")
    if "studio_items" in tables:
        selects.append("""
            SELECT 'studio' AS kind, id, subject_id, created_at, citations AS payload
            FROM studio_items
        """)
    return " UNION ALL ".join(selects) or (
        "SELECT NULL AS kind, NULL AS id, NULL AS subject_id, NULL AS created_at,"
        " NULL AS payload WHERE 0"
    )


def _count(db, sql):
    return db.execute(sql).fetchone()[0]


def _plan(db, citation_query, tables):
    counts = {
        table: _count(db, f"SELECT count(*) FROM {table}") if table in tables else 0
        for table in ("sources", "chunks", "chunks_fts", "chunk_vecs", "source_exclusions",
                      "chat_messages", "chats", "studio_items", "records")
    }
    orphan_chunks = _count(db, """
        SELECT count(*) FROM chunks c LEFT JOIN sources s ON s.id = c.source_id WHERE s.id IS NULL
    """)
    entries = f"""
        WITH parents AS ({citation_query}), entries AS (
          SELECT p.kind, p.id, p.subject_id, j.type,
                 CASE WHEN j.type = 'object' THEN json_extract(j.value, '$.sourceId') END AS source_id
          FROM parents p, json_each({_ARRAY}) j
        )
    """
    citation_items = _count(db, f"""
        SELECT count(*) FROM ({citation_query}) WHERE json_array_length({_ARRAY}) > 0
    """)
    malformed = _count(db, f"""
        SELECT count(*) FROM ({citation_query})
        WHERE payload IS NOT NULL AND payload <> ''
          AND (CASE WHEN json_valid(payload) THEN json_type(payload) END) IS NOT 'array'
    """)
    unscoped = _count(db, f"""
        SELECT count(*) FROM ({citation_query})
        WHERE json_array_length({_ARRAY}) > 0 AND (subject_id IS NULL OR trim(subject_id) = '')
    """)
    citations = _count(db, entries + "SELECT count(*) FROM entries")
    invalid = _count(db, entries + """
        SELECT count(*) FROM entries
        WHERE type <> 'object' OR typeof(source_id) <> 'text' OR trim(source_id) = ''
    """)
    matched = entries + """
        SELECT e.kind, e.id, s.id AS source_id FROM entries e
        JOIN sources s ON s.id = e.source_id AND s.subject_id = e.subject_id
        WHERE typeof(e.source_id) = 'text' AND trim(e.source_id) <> ''
    """
    edges = _count(db, "SELECT count(*) FROM (" + matched + " GROUP BY e.kind, e.id, s.id)")
    unresolved = citations - invalid - _count(db, "SELECT count(*) FROM (" + matched + ")")

    return {
        "source": counts,
        "expected": {
            "documents": counts["sources"],
            "chunks": counts["chunks"] - orphan_chunks,
            "silences": _count(db, "SELECT count(*) FROM sources WHERE status <> 'indexed'"),
            "citation_items": citation_items,
            "citations": citations,
            "edges": edges,
        },
        "source_differences": {
            "orphan_chunks": orphan_chunks,
            "unresolved_citations": unresolved,
            "malformed_citation_arrays": malformed,
            "invalid_citations": invalid,
            "unscoped_citation_items": unscoped,
        },
        "derived": {"fts": "rebuild", "vectors": "re-embed with the destination store"},
    }


def plan(source_path) -> dict:
    """Count the proposed transfer using only schema and aggregates on a read-only snapshot."""
    with _snapshot(source_path) as db:
        tables = _tables(db)
        return _plan(db, _citation_query(tables), tables)


def _uri(kind, identifier):
    return f"hoard://{_APP}/{kind}/{quote(str(identifier), safe='')}"


def _scope(subject_id):
    return {"sphere": "personal", "project": f"{_APP}:{subject_id}", "world": None}


def _key(operation, uri, target="", state=None):
    """The identity of a write: the same content over the same stored revision is the same write."""
    digest = "" if state is None else ":" + hashlib.sha256(
        json.dumps(state, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:24]
    return f"{_APP}:study-v1:{operation}:{uri}:{target}{digest}"


def _stored(store, uri, scope):
    """The item kept at ``uri`` now, hidden or not."""
    return store.get_item(uri, scope=scope, as_of=_LATEST, include_silenced=True)


def _stored_chunks(store, uri):
    with store._transaction() as conn:
        return [(row["locator"], row["text"]) for row in conn.execute(
            "SELECT locator, text FROM chunks WHERE document_uri = ? ORDER BY ordinal", (uri,))]


def _removed(store, uris):
    """The visible documents this import wrote whose source is no longer in the snapshot."""
    with store._transaction() as conn:
        rows = conn.execute("""SELECT uri, sphere, project, world FROM items
                               WHERE origin_app = ? AND by_app = ? AND kind = 'document' AND silenced_at IS NULL""",
                            (_APP, _APP)).fetchall()
    return [(row["uri"], {"sphere": row["sphere"], "project": row["project"] or None, "world": row["world"] or None})
            for row in rows if row["uri"] not in uris and row["project"].startswith(f"{_APP}:")]


def _apply(db, citation_query, store, acknowledged, stage):
    columns = {r[1] for r in db.execute("PRAGMA table_info(sources)")}
    subjects = {}
    version = "index_version" if "index_version" in columns else "NULL AS index_version"
    for row in db.execute(f"""
        SELECT id, subject_id, origin, path, filename, title, kind, pages, bytes, sha256,
               status, error, added_at, indexed_at, {version}
        FROM sources ORDER BY id
    """):
        origin = dict(row)
        sid = origin["id"]
        uri = _uri("document", sid)
        subjects[sid] = origin["subject_id"]
        scope = _scope(origin["subject_id"])
        stage[0] = "add_document"
        chunks, headings = [], {}
        for chunk in db.execute(
            "SELECT id, ord, page, heading, text FROM chunks WHERE source_id = ? ORDER BY ord, id", (sid,)
        ):
            locator = f"ord:{chunk['ord']}/chunk:{chunk['id']}"
            if chunk["page"] is not None:
                locator += f"/page:{chunk['page']}"
            chunks.append({"locator": locator, "text": chunk["text"]})
            if chunk["heading"] is not None:
                headings[locator] = chunk["heading"]
        origin.update(uri=_uri("source", sid), headings=headings)
        title = origin["title"] or origin["filename"]
        pairs = [(chunk["locator"], chunk["text"]) for chunk in chunks]
        current = _stored(store, uri, scope)
        if current is None or (current["title"], current["source"]) != (title, origin) \
                or _stored_chunks(store, uri) != pairs:
            result = store.add_document(
                uri, title, origin, chunks, scope=scope, valid_from=origin["added_at"] or None, by_app=_APP,
                idempotency_key=_key("document", uri, state=[title, origin, pairs, current and current["recorded_from"]]),
            )
            if result["uri"] != uri or result["chunk_count"] != len(chunks):
                raise ValueError("Store receipt differs from the planned document")
        acknowledged["documents"] += 1
        acknowledged["chunks"] += len(chunks)
        hidden = current is not None and current["silenced_at"] is not None
        if origin["status"] != "indexed":
            stage[0] = "silence"
            if not hidden and store.silence(uri, scope=scope, by_app=_APP, idempotency_key=_key(
                    "silence", uri, state=[origin, current and current["recorded_from"]])) is None:
                raise ValueError("Store did not acknowledge the visibility change")
            acknowledged["silences"] += 1
        elif hidden and (current["source"] or {}).get("status") != "indexed":
            # Hidden by this import while it was not indexed; one hidden by the person stays hidden.
            stage[0] = "restore"
            if store.restore(uri, scope=scope, by_app=_APP, idempotency_key=_key(
                    "restore", uri, state=[origin, current["recorded_from"]])) is None:
                raise ValueError("Store did not acknowledge the visibility change")

    stage[0] = "silence"
    for uri, scope in _removed(store, {_uri("document", sid) for sid in subjects}):
        row = _stored(store, uri, scope)
        store.silence(uri, scope=scope, by_app=_APP,
                      idempotency_key=_key("removed", uri, state=row["recorded_from"]))
        acknowledged["removed"] = acknowledged.get("removed", 0) + 1

    for row in db.execute(f"""
        SELECT kind, id, subject_id, created_at, payload FROM ({citation_query})
        WHERE json_array_length({_ARRAY}) > 0 ORDER BY kind, id
    """):
        stage[0] = "put_item"
        uri = _uri("citation", f"{row['kind']}:{row['id']}")
        scope = _scope(row["subject_id"])
        source = {"table": "chat_messages" if row["kind"] == "message" else "studio_items",
                  "id": row["id"], "column": "citations"}
        citations = json.loads(row["payload"])
        references = []
        for citation in citations:
            sid = citation["sourceId"]
            uri_for_source = _uri("document", sid) if subjects.get(sid) == row["subject_id"] else None
            references.append({"citation": citation, "document_uri": uri_for_source})
        valid_from = row["created_at"] or None
        current = _stored(store, uri, scope)
        if current is None or current["meta"] != {"references": references}:
            result = store.put_item(
                uri, "citation", "Notebook citations", scope=scope, source=source,
                valid_from=valid_from, meta={"references": references}, by_app=_APP,
                idempotency_key=_key("citation", uri, state=[references, current and current["recorded_from"]]),
            )
            if result["uri"] != uri:
                raise ValueError("Store receipt differs from the planned citation item")
        acknowledged["citation_items"] += 1
        acknowledged["citations"] += len(references)
        for target in dict.fromkeys(ref["document_uri"] for ref in references if ref["document_uri"]):
            stage[0] = "link"
            result = store.link(
                uri, target, "cites", scope=scope, source=source, valid_from=valid_from,
                by_app=_APP, idempotency_key=_key("link", uri, target),
            )
            if (result["from_uri"], result["to_uri"]) != (uri, target):
                raise ValueError("Store receipt differs from the planned citation edge")
            acknowledged["edges"] += 1


def run(source_path, store, dry_run=True) -> dict:
    """Return a plan or transfer a frozen snapshot, reporting durable write acknowledgments."""
    if type(dry_run) is not bool:
        raise TypeError("dry_run must be a boolean")
    with _snapshot(source_path) as db:
        tables = _tables(db)
        citation_query = _citation_query(tables)
        report = {"dry_run": dry_run, **_plan(db, citation_query, tables)}
        if dry_run:
            return report
        acknowledged = dict.fromkeys(_OPERATIONS, 0)
        stage = ["preflight"]
        error = None
        checks = report["source_differences"]
        if any(value for name, value in checks.items() if name != "unresolved_citations"):
            error = {"operation": stage[0], "type": "SourceIntegrityError"}
        else:
            try:
                _apply(db, citation_query, store, acknowledged, stage)
            except Exception as exc:
                # Exceptions from the source or Store can include private paths or row data.
                error = {"operation": stage[0], "type": type(exc).__name__}
        differences = {name: report["expected"][name] - acknowledged[name] for name in _OPERATIONS}
        return {**report, "acknowledged": acknowledged, "differences": differences,
                "error": error, "ok": error is None and not any(differences.values())}
