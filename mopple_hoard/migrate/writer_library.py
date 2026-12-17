"""Prepare a read-only import of the document and saved-page library."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

_LIBRARY = "borges-hoard.db"
_PROFILE_LIBRARY = Path("publishing/data/library") / _LIBRARY
_WORLD_INDEXES = {
    "scheherazade": (Path("fiction/data/scheherazade.db"), "world"),
    "writer": (Path("writer-world-index.db"), "project"),
}
_SCOPE = {"sphere": "personal", "project": None, "world": None}
_KINDS = ("folder", "links", "faustus")
_BASE_COLUMNS = {
    "collections": "id name path include exclude enabled watch code created_at last_indexed_at",
    "documents": (
        "id collection_id rel_path title kind size mtime hash pages units chunks chars "
        "needs_ocr status error indexed_at"
    ),
    "units": "id document_id ordinal kind number title line_start text",
    "chunks": "id document_id unit_id ordinal page section line char_start char_end text",
}
_DERIVED = ("embeddings", "chunk_questions", "question_embeddings", "chunk_question_state")
_FICTION_COLUMNS = "id name genre created_at updated_at"
_INCLUDED = "c.kind IN ('folder', 'links')"  # Migrated collections; chats have a separate owner.


def _columns(db, table):
    return {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}


def _require(db, table, columns):
    if set(columns.split()) - _columns(db, table):
        raise ValueError(f"Unexpected source schema for {table}")


@contextmanager
def _snapshot(source_path):
    path = Path(source_path).resolve()
    library = path
    worlds = {}
    if path.is_dir():
        library = path / _LIBRARY
        if not library.is_file():
            library = path / _PROFILE_LIBRARY
            worlds = {app: path / relative for app, (relative, _) in _WORLD_INDEXES.items()
                      if (path / relative).is_file()}
    if not library.is_file():
        raise FileNotFoundError("The library snapshot database is missing")

    with ExitStack() as stack:
        def connect(candidate):
            db = stack.enter_context(closing(sqlite3.connect(
                candidate.resolve().as_uri() + "?mode=ro", uri=True,
            )))
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only = ON")
            db.execute("BEGIN")
            return db

        yield connect(library), {app: connect(candidate) for app, candidate in worlds.items()}


def _with_legacy_columns(db, table, defaults):
    columns = _columns(db, table)
    extras = [f"{value} AS {name}" for name, value in defaults.items() if name not in columns]
    return "(SELECT *" + "".join(f", {extra}" for extra in extras) + f" FROM {table})"


def _count(db, sql, args=()):
    return db.execute(sql, args).fetchone()[0]


def _plan(db, worlds):
    for table, columns in _BASE_COLUMNS.items():
        _require(db, table, columns)
    for world_db in worlds.values():
        _require(world_db, "worlds", _FICTION_COLUMNS)

    collections = _with_legacy_columns(db, "collections", {"kind": "'folder'"})
    documents = _with_legacy_columns(db, "documents", {"meta": "'{}'", "index_version": "0"})
    populations = {}
    from_documents = f"FROM documents d JOIN {collections} c ON c.id=d.collection_id"
    for kind in _KINDS:
        populations[kind] = {
            "collections": _count(db, f"SELECT COUNT(*) FROM {collections} WHERE kind=?", (kind,)),
            "documents": _count(db, f"SELECT COUNT(*) {from_documents} WHERE c.kind=?", (kind,)),
        }
        for table in ("units", "chunks"):
            populations[kind][table] = _count(
                db, f"SELECT COUNT(*) {from_documents} JOIN {table} t ON t.document_id=d.id WHERE c.kind=?",
                (kind,),
            )

    expected = {
        label: populations["folder"][label] + populations["links"][label]
        for label in ("collections", "documents", "units", "chunks")
    }
    world_counts = {
        app: _count(world_db, "SELECT COUNT(*) FROM worlds") for app, world_db in worlds.items()
    }
    expected["world_references"] = sum(world_counts.values())
    expected["memberships"] = expected["documents"]
    differences = {}
    for table in _BASE_COLUMNS:
        differences[f"unclassified_{table}"] = _count(db, f"SELECT COUNT(*) FROM {table}") - sum(
            bucket[table] for bucket in populations.values()
        )
    differences["invalid_chunk_unit"] = _count(db, f"""
        SELECT COUNT(*) FROM chunks k JOIN documents d ON d.id=k.document_id
        JOIN {collections} c ON c.id=d.collection_id
        LEFT JOIN units u ON u.id=k.unit_id AND u.document_id=k.document_id
        WHERE {_INCLUDED} AND u.id IS NULL
    """)
    for table in ("units", "chunks"):
        differences[f"documents_with_{table}_count_mismatch"] = _count(db, f"""
            SELECT COUNT(*) FROM documents d JOIN {collections} c ON c.id=d.collection_id
            LEFT JOIN (SELECT document_id, COUNT(*) n FROM {table} GROUP BY document_id) t ON t.document_id=d.id
            WHERE {_INCLUDED} AND d.{table} != COALESCE(t.n, 0)
        """)
    return {
        "by_source": populations,
        "planned": expected,
        "excluded_chats": populations["faustus"].copy(),
        "regenerated_or_retained": {
            table: _count(db, f"SELECT COUNT(*) FROM {table}") if _columns(db, table) else 0
            for table in (*_DERIVED, "settings")
        },
        "world_indexes": world_counts,
        "source_differences": differences,
    }, collections, documents


def plan(source_path) -> dict:
    """Count eligible records and structural differences without reading their content."""
    with _snapshot(source_path) as (db, worlds):
        return _plan(db, worlds)[0]


def _digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _uri(app, kind, value):
    return f"hoard://{app}/{kind}/{quote(str(value), safe='')}"


def _document_payload(db, row, collection_uri, source_kind):
    origin = dict(row)
    metadata = json.loads(origin.pop("meta"))
    if not isinstance(metadata, dict):
        raise ValueError("Expected object metadata in library document")
    origin["metadata"] = metadata
    origin["collection_uri"] = collection_uri
    origin["source_kind"] = source_kind
    if source_kind == "links":
        origin["url"] = metadata.get("url")
        origin["canonical_ref"] = _uri("links", "page", metadata.get("link_id") or row["rel_path"])

    # Original units supply exact reads, including text outside trimmed/overlapping chunks.
    unit_fields = ", ".join(_BASE_COLUMNS["units"].split())
    units = {
        unit["id"]: dict(unit) for unit in db.execute(
            f"SELECT {unit_fields} FROM units WHERE document_id=? ORDER BY ordinal, id", (row["id"],),
        )
    }
    origin["units"] = list(units.values())
    origin["unit_count"] = row["units"]
    origin["chunk_count"] = origin.pop("chunks")

    chunks = []
    origin["locators"] = {}
    chunk_fields = ", ".join(_BASE_COLUMNS["chunks"].split())
    for chunk in db.execute(
        f"SELECT {chunk_fields} FROM chunks WHERE document_id=? ORDER BY ordinal, id", (row["id"],),
    ):
        locator = f"unit/{units[chunk['unit_id']]['ordinal']}/chunk/{chunk['ordinal']}"
        if locator in origin["locators"]:
            raise ValueError("Duplicate locator in library document")
        fields = dict(chunk)
        text = fields.pop("text")
        origin["locators"][locator] = fields
        chunks.append({"locator": locator, "text": text})
    return origin, chunks


def _managed(store):
    """Distinguish import receipts from unrelated rows sharing a Writer URI, including expired ones."""
    with store._transaction() as conn:
        return {uri: (digest, expiry) for uri, digest, expiry in conn.execute("""
            SELECT i.uri, CASE WHEN i.by_app='borges' AND i.sphere='personal' AND i.project='' AND i.world=''
                AND json_extract(s.payload, '$.by_app')='borges' THEN json_extract(s.payload, '$.migration_digest') END,
                i.valid_to
            FROM items i JOIN sources s ON s.uri=i.source_uri
            WHERE i.uri GLOB 'hoard://borges/document/*' OR i.uri GLOB 'hoard://borges/collection/*'
        """)}


def _memberships(store):
    with store._transaction() as conn:
        return set(map(tuple, conn.execute("""
            SELECT from_uri, to_uri FROM edges WHERE rel='in_collection' AND by_app='borges'
            AND sphere='personal' AND project='' AND world='' AND valid_to IS NULL
            AND from_uri GLOB 'hoard://borges/document/*'
        """)))


def _retire(store, managed, seen, members, previous):
    """End visibility of removed imports and old memberships. Keep originals, citations and manual silences."""
    from ..store._records import instant

    now = instant()
    removed = [(now, uri, digest) for uri, (digest, expiry) in managed.items()
               if digest and expiry is None and uri not in seen]
    with store._transaction(write=True) as conn:
        conn.executemany("""
            UPDATE items SET valid_to=? WHERE uri=? AND valid_to IS NULL AND by_app='borges'
            AND (SELECT json_extract(payload,'$.migration_digest') FROM sources WHERE uri=items.source_uri)=?
        """, removed)
        conn.executemany("""
            UPDATE edges SET valid_to=? WHERE from_uri=? AND rel='in_collection'
            AND by_app='borges' AND valid_to IS NULL AND to_uri=?
            AND sphere='personal' AND project='' AND world=''
        """, [(now, doc, target) for doc, target in previous
              if doc in managed and managed[doc][0] and members.get(doc) != target])
    return len(removed)


def _write(store, report, bucket, method, uri, args, provenance, scope, *, managed=None, **fields):
    # The receipt covers the content, including chunks which are not in get_item().
    fingerprint = _digest([uri, args, provenance, scope, fields])
    provenance["migration_digest"] = fingerprint
    key = f"library-migration:v1:{fingerprint}"
    if managed is None:
        existing = store.get_item(uri, scope=scope, include_silenced=True)
        if existing is not None:
            source = existing.get("source")
            if not isinstance(source, dict) or source.get("migration_digest") != fingerprint:
                report["conflicts"][bucket] += 1
                return False
    else:
        # A -> B -> A must replace B, not replay the receipt from the original A.
        previous = managed.get(uri)
        if previous == (fingerprint, None):
            report["replayed"][bucket] += 1
            return True
        if previous and not previous[0]:
            report["conflicts"][bucket] += 1
            return False
        key = existing = None
    result = method(uri, *args, scope=scope, idempotency_key=key, **fields)
    if bucket == "documents" and result["chunk_count"] != len(fields["chunks"]):
        report["destination_count_mismatches"] += 1
        return False
    report["replayed" if existing is not None else "written"][bucket] += 1
    return True


def run(source_path, store, dry_run=True, *, sync=False) -> dict:
    """Import one frozen snapshot through Store; repeat it to resume interrupted writes."""
    with _snapshot(source_path) as (db, worlds):
        report, collections, documents = _plan(db, worlds)
        buckets = ("collections", "documents", "world_references")
        report.update(
            dry_run=dry_run,
            written=dict.fromkeys(buckets, 0),
            replayed=dict.fromkeys(buckets, 0),
            conflicts=dict.fromkeys(buckets, 0),
            destination_count_mismatches=0,
            confirmed=dict.fromkeys(report["planned"], 0),
        )
        report["remaining"] = report["planned"].copy()
        if dry_run or any(report["source_differences"].values()):
            if sync:
                report["complete"] = False
            return report

        managed = _managed(store) if sync else None
        previous = _memberships(store) if sync else set()
        seen, members = set(), {}
        confirmed = report["confirmed"]
        document_fields = ", ".join((*_BASE_COLUMNS["documents"].split(), "index_version", "meta"))
        for collection in db.execute(f"SELECT c.* FROM {collections} c WHERE {_INCLUDED} ORDER BY id"):
            source_kind = collection["kind"]
            collection_uri = _uri("borges", "collection", collection["id"])
            source = {key: collection[key] for key in (*_BASE_COLUMNS["collections"].split(), "kind")}
            source["by_app"] = "borges"
            if not _write(
                store, report, "collections", store.put_item, collection_uri,
                ("source", collection["name"]), source, _SCOPE, source=source, by_app="borges", managed=managed,
            ):
                continue
            seen.add(collection_uri)
            confirmed["collections"] += 1
            for document in db.execute(
                f"SELECT {document_fields} FROM {documents} WHERE collection_id=? ORDER BY id", (collection["id"],),
            ):
                uri = _uri("borges", "document", document["id"])
                origin, chunks = _document_payload(db, document, collection_uri, source_kind)
                origin["by_app"] = "borges"
                if not _write(
                    store, report, "documents", store.add_document, uri,
                    (document["title"] or document["rel_path"],), origin, _SCOPE,
                    origin=origin, chunks=chunks, by_app="borges", managed=managed,
                ):
                    continue
                confirmed["documents"] += 1
                confirmed["units"] += len(origin["units"])
                confirmed["chunks"] += len(chunks)
                seen.add(uri)
                members[uri] = collection_uri
                if (uri, collection_uri) not in previous:
                    store.link(
                        uri, collection_uri, "in_collection", scope=_SCOPE, by_app="borges", source=collection_uri,
                        idempotency_key=None if sync else f"library-migration:v1:membership:{document['id']}",
                    )
                confirmed["memberships"] += 1

        for app, world_db in worlds.items():
            kind = _WORLD_INDEXES[app][1]
            fields = ", ".join(_FICTION_COLUMNS.split())
            for world in world_db.execute(f"SELECT {fields} FROM worlds ORDER BY id"):
                uri = _uri(app, kind, world["id"])
                scope = {**_SCOPE, "world": uri}
                source = {**dict(world), "uri": uri, "by_app": app, "indexed_reference": True}
                valid_from = datetime.fromtimestamp(world["created_at"], timezone.utc).isoformat()
                if _write(
                    store, report, "world_references", store.put_item, uri,
                    ("world", world["name"], world["genre"]), source, scope,
                    source=source, valid_from=valid_from, by_app=app,
                ):
                    confirmed["world_references"] += 1

        report["remaining"] = {
            label: total - confirmed[label] for label, total in report["planned"].items()
        }
        if sync:
            report["complete"] = not any(report["remaining"].values())
            if report["complete"]:
                report["retired"] = _retire(store, managed, seen, members, previous)
        return report
