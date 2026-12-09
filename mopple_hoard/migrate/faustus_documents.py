"""Import the document index of Faustus (its Chroma vector store) as Mopple documents.

Faustus indexes documents for retrieval in Chroma: one record per chunk, with the chunk
text and metadata (``owner``, ``source``, ``filename``, ``locator``...). The same chunk can
be stored once per embedding lane (``odysseus_rag``, ``odysseus_rag_fastembed`` and
``odysseus_rag_custom``). This importer groups the chunks into documents and writes them
through the Store API with the identities that Faustus's shadow comparison expects:

* URI ``hoard://faustus/document/rag-<sha256 of [database id, owner, source]>``, where the
  database id is the Chroma database the chunks live in and a chunk without a source is a
  document of its own, ``["source-less", <chunk id>]``;
* scope ``{"sphere": "personal", "project": null, "world": "faustus-owner-<sha256 of owner>"}``
  (``faustus-owner-unassigned`` without an owner).

Vectors are not imported: the Store embeds the chunks with its own model.

The snapshot holds either ``chroma/chroma.sqlite3`` (a SQLite backup of a Chroma
persistence directory) or ``chroma/export.json`` (records read through the Chroma HTTP
API). A later snapshot is reconciled with the destination: new documents are added,
changed ones are written again under the same URI, documents the snapshot no longer has
are silenced, and a silenced document that comes back is restored. Nothing is deleted.
A snapshot without either file writes nothing and silences nothing.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import sqlite3

_APP = "faustus"
_VERSION = "faustus-documents-v1"
_SQLITE = "chroma/chroma.sqlite3"
_EXPORT = "chroma/export.json"
_EXPORT_FORMAT = "chroma-export"
_BASE = "odysseus_rag"
_LANES = (_BASE, f"{_BASE}_fastembed", f"{_BASE}_custom")
URI_PREFIX = f"hoard://{_APP}/document/rag-"
_CHROMA_TABLES = {"collections", "segments", "embeddings", "embedding_metadata"}


def _digest(value):
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()


def _dump(value):
    # The Store's canonical JSON, so a planned revision equals the stored one.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def owner_world(owner):
    return f"faustus-owner-{_digest(owner)}" if owner else "faustus-owner-unassigned"


def owner_scope(owner):
    return {"sphere": "personal", "project": None, "world": owner_world(owner)}


def document_uri(database_id, owner, source):
    return URI_PREFIX + _digest([database_id, owner, source])


# -- reading the snapshot ----------------------------------------------------

def _locate(source_path):
    """The vector index in a snapshot folder (or given directly), as (format, path), or None."""
    root = Path(source_path)
    if root.is_file():
        return ("export" if root.suffix.lower() == ".json" else "sqlite"), root
    if not root.is_dir():
        raise ValueError("Source must be a snapshot folder or a vector index file")
    for kind, name in (("sqlite", _SQLITE), ("export", _EXPORT)):
        if (root / name).is_file():
            return kind, root / name
    return None


@contextmanager
def _reader(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        yield db

def _sqlite_records(path, counts):
    lanes = ", ".join(f"'{name}'" for name in _LANES)
    with _reader(path) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if not _CHROMA_TABLES <= tables:
            raise ValueError("Unsupported vector index schema")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(embedding_metadata)")}
        values = [name for name in ("string_value", "int_value", "float_value", "bool_value") if name in columns]
        if "string_value" not in values:
            raise ValueError("Unsupported vector index metadata schema")
        for row in db.execute(f"""
            SELECT c.name, count(e.id) FROM collections c
            LEFT JOIN segments s ON s.collection = c.id LEFT JOIN embeddings e ON e.segment_id = s.id
            WHERE c.name IN ({lanes}) GROUP BY c.name
        """):
            counts[row[0]] += row[1]
        records = {}
        for row in db.execute(f"""
            SELECT e.id AS rowid, c.name, c.database_id, e.embedding_id, m.key,
                   {", ".join("m." + name for name in values)}
            FROM collections c JOIN segments s ON s.collection = c.id
            JOIN embeddings e ON e.segment_id = s.id
            LEFT JOIN embedding_metadata m ON m.id = e.id
            WHERE c.name IN ({lanes})
            ORDER BY e.id, m.key
        """):
            record = records.setdefault(row["rowid"], (row["name"], row["database_id"], row["embedding_id"], {}))
            if row["key"] is None:
                continue
            for name in values:
                if row[name] is not None:
                    record[3][row["key"]] = bool(row[name]) if name == "bool_value" else row[name]
                    break
    return list(records.values())


def _export_records(path, counts):
    try:
        with path.open(encoding="utf-8") as file:
            export = json.load(file)
    except (OSError, ValueError):
        raise ValueError("Cannot read the vector index export") from None
    if not isinstance(export, dict) or export.get("format") != _EXPORT_FORMAT:
        raise ValueError("Unsupported vector index export")
    records = []
    for collection in export.get("collections") or []:
        name = collection.get("name")
        if name not in _LANES:
            continue
        for entry in collection.get("records") or []:
            counts[name] += 1
            metadata = dict(entry.get("metadata") or {})
            if isinstance(entry.get("document"), str):
                metadata["chroma:document"] = entry["document"]
            records.append((name, collection.get("database_id"), entry.get("id"), metadata))
    return records


def _number(value):
    return (0, value) if isinstance(value, (int, float)) and not isinstance(value, bool) else (1, 0)


def _documents(records, findings):
    """Group the chunk records into planned add_document arguments, keyed by URI."""
    replicas = defaultdict(dict)
    for lane, database, chunk_id, metadata in records:
        if not isinstance(database, str) or not database or not isinstance(chunk_id, str) or not chunk_id:
            findings["records_without_identity"] += 1
            continue
        replicas[(database, chunk_id)][lane] = metadata
    grouped = defaultdict(list)
    for (database, chunk_id), lanes in sorted(replicas.items()):
        entries = list(lanes.values())
        findings["lane_replicas"] += len(entries) - 1
        if any(entry != entries[0] for entry in entries[1:]):
            findings["divergent_replicas"] += 1
            continue
        metadata = entries[0]
        text = metadata.get("chroma:document")
        if not isinstance(text, str) or not text.strip():
            findings["chunks_without_text"] += 1
            continue
        if "\x00" in text:
            findings["nul_characters_removed"] += 1
            text = text.replace("\x00", "")
        # Exactly the identity Faustus derives from a search result.
        owner = metadata.get("owner")
        owner = None if owner is None else str(owner)
        source = str(metadata.get("source") or "") or None
        key = source if source else ["source-less", chunk_id]
        grouped[(database, owner, json.dumps(key))].append((chunk_id, metadata, text, sorted(lanes)))
    documents = {}
    for (database, owner, key), chunks in grouped.items():
        source = json.loads(key)
        chunks.sort(key=lambda c: (_number(c[1].get("page")),
                                   _number(c[1].get("chunk_index", c[1].get("chunk_id"))),
                                   str(c[1].get("locator") or ""), c[0]))
        fragments, origin_chunks, lanes, projects = [], {}, set(), set()
        for chunk_id, metadata, text, chunk_lanes in chunks:
            locator = str(metadata.get("locator") or "").replace("\x00", "")
            if not locator.strip():
                locator = f"chunk:{metadata['chunk_id']}" if "chunk_id" in metadata else f"chunk:{chunk_id}"
            if locator in origin_chunks:
                findings["repeated_locators"] += 1
                locator = f"{locator}~{chunk_id}"
            fragments.append({"locator": locator, "text": text})
            origin_chunks[locator] = {"id": chunk_id, "metadata": {
                name: value for name, value in metadata.items() if name != "chroma:document"}}
            lanes.update(chunk_lanes)
            if metadata.get("project") not in (None, ""):
                projects.add(str(metadata["project"]))
        first = chunks[0][1]
        path = first.get("source") if isinstance(first.get("source"), str) else ""
        name = PureWindowsPath(path).name if "\\" in path else PurePosixPath(path).name
        title = str(first.get("filename") or name or "Document").replace("\x00", "")
        uri = document_uri(database, owner, source)
        documents[uri] = {
            "uri": uri, "title": title,
            "origin": {"store": "chroma", "database": database, "source": source,
                       "collections": sorted(lanes), "projects": sorted(projects),
                       "chunks": origin_chunks},
            "chunks": fragments, "scope": owner_scope(owner),
        }
    return documents


def _revision(document):
    fragments = [[chunk["locator"], chunk["text"]] for chunk in document["chunks"]]
    return "sha256:" + sha256(_dump([document["title"], document["origin"], fragments]).encode("utf-8")).hexdigest()


def _load(source_path):
    located = _locate(source_path)
    report = {"source": {"format": None, "collections": {}}, "missing": [],
              "expected": {"documents": 0, "chunks": 0}, "source_differences": {}}
    if located is None:
        report["missing"] = [_SQLITE, _EXPORT]
        return report, None
    kind, path = located
    counts, findings = Counter(), Counter()
    records = (_sqlite_records if kind == "sqlite" else _export_records)(path, counts)
    documents = _documents(records, findings)
    worlds = {document["scope"]["world"] for document in documents.values()}
    report["source"] = {"format": kind, "collections": dict(sorted(counts.items())),
                        "databases": len({database for _, database, _, _ in records}), "worlds": len(worlds)}
    report["expected"] = {"documents": len(documents),
                          "chunks": sum(len(document["chunks"]) for document in documents.values())}
    report["source_differences"] = {name: value for name, value in sorted(findings.items()) if value}
    return report, documents


def plan(source_path) -> dict:
    """Counts only: the vector index found in the snapshot and the documents it would give."""
    report, _ = _load(source_path)
    report["derived"] = {"vectors": "re-embed with the destination store"}
    return report


# -- the destination ---------------------------------------------------------

def _inventory(store):
    """The destination's Faustus index documents, read-only, or None for a store without a file."""
    path = getattr(store, "path", None)
    if path is None:
        return None
    path = Path(path)
    if not path.is_file():
        return {}
    upper = URI_PREFIX[:-1] + chr(ord(URI_PREFIX[-1]) + 1)
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if "documents" not in tables:
            return {}
        return {row["uri"]: dict(row) for row in conn.execute("""
            SELECT i.uri, i.sphere, i.project, i.world, i.silenced_at, i.recorded_from, d.revision
            FROM items i JOIN documents d ON d.uri = i.uri
            WHERE i.uri >= ? AND i.uri < ? AND i.kind = 'document'
        """, (URI_PREFIX, upper))}

def _scope_key(scope):
    return (scope["sphere"], scope["project"] or "", scope["world"] or "")


def _reconcile(documents, inventory):
    """The writes that bring the destination to the snapshot: (change, method, arguments, key)."""
    writes, changes = [], Counter()
    for uri, document in sorted(documents.items()):
        row = inventory.get(uri)
        revision = _revision(document)
        if row is None:
            change = "added"
        elif (row["revision"] != revision
              or (row["sphere"], row["project"], row["world"]) != _scope_key(document["scope"])):
            change = "changed"
        else:
            change = "unchanged"
        changes[change] += 1
        if change != "unchanged":
            # The current row's transaction time is part of the key, so content that
            # comes back to an earlier revision is written again, not replayed.
            mark = row["recorded_from"] if row else None
            key = f"{_VERSION}:" + _digest([uri, revision, document["scope"], mark])
            writes.append((change, "add_document", document, key))
        if row is not None and row["silenced_at"] is not None:
            changes["restored"] += 1
            writes.append(("restored", "restore", {"uri": uri, "scope": document["scope"]}, None))
    for uri, row in sorted(inventory.items()):
        if uri in documents or row["silenced_at"] is not None:
            continue
        changes["removed"] += 1
        scope = {"sphere": row["sphere"], "project": row["project"] or None, "world": row["world"] or None}
        writes.append(("removed", "silence", {"uri": uri, "scope": scope}, None))
    return writes, changes


def _apply(store, writes, accepted):
    for change, method, arguments, key in writes:
        options = {"idempotency_key": key} if key is not None else {}
        if method == "add_document":
            result = store.add_document(arguments["uri"], arguments["title"], arguments["origin"],
                                        arguments["chunks"], scope=arguments["scope"], by_app=_APP, **options)
            if result["uri"] != arguments["uri"] or result["chunk_count"] != len(arguments["chunks"]):
                raise ValueError("Store receipt differs from the planned document")
            accepted["chunks"] += result["chunk_count"]
        elif getattr(store, method)(arguments["uri"], scope=arguments["scope"], by_app=_APP, **options) is None:
            raise ValueError("Store did not acknowledge the visibility change")
        accepted[change] += 1


def run(source_path, store, dry_run=True) -> dict:
    """Reconcile a snapshot with the destination, or return the counts-only plan.

    With a destination, a dry run reports what would be added, changed, removed and
    restored without writing. An apply writes only those differences, so the same
    snapshot applied twice writes nothing the second time and a stopped run is resumed
    by running it again. The report holds counts, never document content or paths.
    """
    if type(dry_run) is not bool:
        raise TypeError("dry_run must be a boolean")
    report, documents = _load(source_path)
    result = {"dry_run": dry_run, **report}
    if documents is None:
        # No vector index in the snapshot: nothing is known, so nothing is removed.
        result.update(changes={}, accepted={}, error=None, complete=True,
                      skipped="no vector index in the snapshot")
        return result
    if store is None:
        result["derived"] = {"vectors": "re-embed with the destination store"}
        return result
    inventory = _inventory(store)
    writes, changes = _reconcile(documents, {} if inventory is None else inventory)
    result["changes"] = dict(sorted(changes.items()))
    if dry_run:
        return result
    accepted, error = Counter(), None
    try:
        _apply(store, writes, accepted)
    except Exception as exc:
        # Store and SQLite messages can carry private values: keep the class only.
        error = {"type": type(exc).__name__}
    result["accepted"] = dict(sorted(accepted.items()))
    result["error"] = error
    if inventory is not None and error is None:
        remaining, _ = _reconcile(documents, _inventory(store))
        result["unsettled"] = len(remaining)
    result["complete"] = error is None and not result.get("unsettled")
    return result