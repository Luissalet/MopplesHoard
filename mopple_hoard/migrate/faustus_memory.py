"""Read a frozen legacy memory data directory and stage it through the Store API."""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
import sqlite3


_ENGINE = "memory_engine.db"
_JOURNAL = "memory_journal.db"
_PERSONAL = "memory.json"
_CHROMA = "chroma/chroma.sqlite3"
_MANIFESTS = ("personal_docs/indexed_directories.json", "personal_docs/excluded_files.json")
_COLLECTIONS = {
    "odysseus_rag": "rag",
    "odysseus_memories": "personal_vector",
    "odysseus_memory_engine": "learned_vector",
}
_TABLES = {
    _ENGINE: ("items", "memory_conflicts", "tombstones", "injected_turns", "memory_conflict_advice"),
    _JOURNAL: ("changes", "wipes", "meta"),
}


def _digest(value):
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode()).hexdigest()


def _uri(kind, family, identifier):
    return f"hoard://faustus/{kind}/{family}-{_digest(identifier)}"


def _scope(owner, project=None):
    world = f"faustus-owner-{_digest(owner)}" if owner else "faustus-owner-unassigned"
    return {"sphere": "personal", "project": project or None, "world": world}


def _stamp(value):
    if not value:
        return None
    if isinstance(value, (int, float)):
        dt = datetime.fromtimestamp(value, tz=timezone.utc)
    else:
        dt = datetime.fromisoformat(value)
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()


@contextmanager
def _reader(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        yield db


def _tables(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}


def _array(path):
    try:
        with path.open(encoding="utf-8-sig") as file:
            value = json.load(file)
    except (OSError, ValueError):
        raise ValueError(f"Cannot read source {path.name}") from None
    if not isinstance(value, list):
        raise ValueError(f"Expected a JSON array in {path.name}")
    return value


def _collection_cases(column):
    # The names are source constants. Match a lane only when its separator is literal.
    return "CASE " + " ".join(
        f"WHEN {column} = '{base}' OR {column} IN ('{base}_fastembed', '{base}_custom') THEN '{family}'"
        for base, family in _COLLECTIONS.items()
    ) + " END"


def _chroma_counts(db):
    return dict(db.execute(f"""
        WITH named AS (
            SELECT {_collection_cases('c.name')} AS family, e.embedding_id
            FROM embeddings e JOIN segments s ON s.id=e.segment_id
            JOIN collections c ON c.id=s.collection
        )
        SELECT COALESCE(family, 'unrelated'), count(*) FROM named GROUP BY family
    """))


def plan(source_path) -> dict:
    """Count source records and identify omissions, without opening the target."""
    root = Path(source_path)
    if not root.is_dir():
        raise ValueError("Source must be a data directory")
    result = {"counts": {}, "missing": [], "missing_tables": {}, "retained": {}}
    counts = result["counts"]
    for filename in (_PERSONAL, *_TABLES, _CHROMA, *_MANIFESTS):
        path = root / filename
        if not path.is_file():
            result["missing"].append(filename)
            continue
        if filename in (_PERSONAL, *_MANIFESTS):
            counts[filename] = len(_array(path))
            continue
        with _reader(path) as db:
            if filename == _CHROMA:
                counts[filename] = _chroma_counts(db)
                continue
            tables = _tables(db)
            counts[filename] = {
                table: db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
                for table in _TABLES[filename] if table in tables
            }
            absent = sorted(set(_TABLES[filename]) - tables)
            if absent:
                result["missing_tables"][filename] = absent
    if not any(name in counts for name in (_PERSONAL, _ENGINE, _JOURNAL, _CHROMA)):
        raise ValueError("No supported memory source was found")
    for folder in ("personal_docs", "personal_uploads"):
        result["retained"][folder] = sum(
            file.is_file() and file.relative_to(root).as_posix() not in _MANIFESTS
            for file in (root / folder).rglob("*")
        )
    result["destination"] = {
        _PERSONAL: "items",
        f"{_ENGINE}/items": "items",
        f"{_ENGINE}/memory_conflicts": "archive items and same-scope edges",
        f"{_ENGINE}/tombstones": "archive items",
        f"{_JOURNAL}/changes": "archive items",
        f"{_JOURNAL}/wipes": "archive items",
        _CHROMA: "documents and chunks; existing memory vector IDs reconciled",
    }
    return result


def _rows(root, filename, table):
    path = root / filename
    if path.is_file():
        with _reader(path) as db:
            if table in _tables(db):
                yield from map(dict, db.execute(f'SELECT * FROM "{table}" ORDER BY id'))


def _item(family, identifier, row, *, kind="memory", scope=None, archive=False,
          valid_from=None, valid_to=None, hidden=False):
    uri = _uri(kind, family, identifier)
    meta = dict(row)
    text = "" if archive else meta.pop("text")
    if not isinstance(text, str) or (not archive and not text.strip()):
        raise ValueError("Memory item has no text")
    return ("put_item", family, {
        "uri": uri, "kind": kind, "title": family.replace("-", " ").capitalize(),
        "text": text, "scope": scope or _scope(row.get("owner")),
        "source": {"uri": uri, "store": family}, "by_app": "faustus",
        "valid_from": valid_from, "valid_to": valid_to, "meta": {"legacy": meta},
    }, archive or hidden)


def _personal_rows(root):
    path = root / _PERSONAL
    if path.is_file():
        for number, row in enumerate(_array(path)):
            if not isinstance(row, dict):
                raise ValueError("Personal memory entries must be objects")
            # Pre-ID entries get a deterministic identity for this frozen source.
            identity = row.get("id") or ("legacy", number)
            yield identity, row


def _chroma_rows(root, findings):
    path = root / _CHROMA
    if not path.is_file():
        return
    by_id = {}
    with _reader(path) as db:
        metadata_columns = {row["name"] for row in db.execute("PRAGMA table_info(embedding_metadata)")}
        keys = [name for name in ("string_value", "int_value", "float_value", "bool_value")
                if name in metadata_columns]
        if "string_value" not in keys:
            raise ValueError("Unsupported Chroma embedding metadata schema")
        columns = ", ".join(f"m.{name}" for name in keys)
        for family, database, legacy_id, lane, key, *values in db.execute(f"""
            WITH named AS (
                SELECT e.id, {_collection_cases('c.name')} AS family,
                       c.database_id, e.embedding_id, c.name
                FROM embeddings e JOIN segments s ON s.id=e.segment_id
                JOIN collections c ON c.id=s.collection
            )
            SELECT n.family, n.database_id, n.embedding_id, n.name, m.key, {columns}
            FROM named n LEFT JOIN embedding_metadata m ON m.id=n.id
            WHERE n.family IS NOT NULL
            ORDER BY n.family, n.database_id, n.embedding_id, n.name, m.key
        """):
            metadata = by_id.setdefault((family, database, legacy_id), {}).setdefault(lane, {})
            for field, value in zip(keys, values):
                if key is not None and value is not None:
                    metadata[key] = bool(value) if field == "bool_value" else value
                    break
    for (family, database, legacy_id), replicas in by_id.items():
        if family != "rag":
            # The primary item is authoritative. A stale vector payload must
            # never resurface a deleted or superseded memory.
            findings[(family, "logical_ids")] += 1
            yield family, database, legacy_id, None
            continue
        entries = list(replicas.values())
        findings[(family, "lane_replicas")] += len(entries) - 1
        if any(entry != entries[0] for entry in entries[1:]):
            findings[(family, "divergent_replicas")] += 1
            continue
        metadata = entries[0]
        if not isinstance(metadata.get("chroma:document"), str) or not metadata["chroma:document"].strip():
            findings[(family, "missing_text")] += 1
            continue
        yield family, database, legacy_id, metadata


def _documents(root, known, findings):
    documents = defaultdict(list)
    for family, database, legacy_id, metadata in _chroma_rows(root, findings):
        if family != "rag":
            if legacy_id not in known[family]:
                findings[(family, "orphan_ids")] += 1
            continue
        owner = metadata.get("owner")
        path = metadata.get("source")
        identity = (database, owner, path or ("source-less", legacy_id))
        documents[identity].append((legacy_id, metadata))
    for identity, rows in documents.items():
        _, owner, path = identity
        if len({row.get("project") for _, row in rows}) > 1:
            findings[("rag", "mixed_projects")] += len(rows)
            continue
        _, first = rows[0]
        origin = {"store": "chroma", "source": first.get("source"), "chunks": {}}
        chunks = []
        locators = set()
        for legacy_id, row in rows:
            text = row["chroma:document"]
            locator = row.get("locator") or (
                f"chunk:{row['chunk_id']}" if "chunk_id" in row else f"chunk:{legacy_id}"
            )
            if locator in locators:
                findings[("rag", "repeated_locators")] += 1
                locator = f"{locator}~{_digest(legacy_id)}"
                while locator in locators:
                    locator += "~"
            locators.add(locator)
            chunks.append({"locator": locator, "text": text})
            origin["chunks"][locator] = {
                "id": legacy_id, "metadata": {key: value for key, value in row.items()
                                               if key != "chroma:document"},
            }
        chunks.sort(key=lambda c: c["locator"])
        origin["content_digest"] = _digest(chunks)
        title = first.get("filename") or (PureWindowsPath(path).name if isinstance(path, str) else "")
        yield ("add_document", "rag", {
            "uri": _uri("document", "rag", identity), "title": title or "RAG document",
            "origin": origin, "chunks": chunks, "scope": _scope(owner, first.get("project")),
            "by_app": "faustus",
        }, False)


def _operations(root, findings):
    known = {"personal_vector": set(), "learned_vector": set()}
    learned = {}
    conflict_edges = set()
    for identity, row in _personal_rows(root):
        if row.get("id"):
            known["personal_vector"].add(row["id"])
        yield _item("personal", identity, row,
                    valid_from=_stamp(row.get("timestamp")), valid_to=_stamp(row.get("closed_at")))
    for row in _rows(root, _ENGINE, "items"):
        key = row["id"]
        known["learned_vector"].add(key)
        if row.get("sensitivity") == "secret":
            findings[("learned", "secret_retained_at_origin")] += 1
            continue
        scope = _scope(row.get("owner"), row.get("project"))
        if str(row.get("scope") or "").startswith("session:") or row.get("scope") == "session":
            scope["world"] += "-session-" + _digest(row.get("session_id") or row["scope"])
        operation = _item("learned", key, row, scope=scope,
                          valid_from=_stamp(row.get("valid_from") or row.get("created_at")),
                          valid_to=_stamp(row.get("valid_until")),
                          hidden=bool(row.get("suppressed")) or row.get("status") == "deprecated")
        learned[key] = operation[2]
        yield operation
    for table, filename in (
        ("tombstones", _ENGINE), ("memory_conflicts", _ENGINE),
        ("changes", _JOURNAL), ("wipes", _JOURNAL),
    ):
        for row in _rows(root, filename, table):
            if table == "changes" and row.get("purged_at"):
                row = {**row, "before": None, "after": None}
            yield _item(table, row["id"], row, kind="migration-record", archive=True,
                        valid_from=_stamp(row.get("ts") or row.get("created_at") or row.get("tombstoned_at")))
            if table == "memory_conflicts":
                new, old = learned.get(row["new_id"]), learned.get(row["old_id"])
                pair = (row["new_id"], row["old_id"])
                if pair in conflict_edges:
                    findings[(table, "edge_repeated")] += 1
                elif new and old and new["scope"] == old["scope"]:
                    conflict_edges.add(pair)
                    yield ("link", table, {
                        "from_uri": new["uri"], "to_uri": old["uri"],
                        "rel": "conflicts_with", "scope": new["scope"], "by_app": "faustus",
                        "source": {"uri": _uri("migration-record", table, row["id"])},
                        "valid_from": _stamp(row.get("created_at")),
                    }, False)
                else:
                    findings[(table, "edge_unrepresentable")] += 1
    yield from _documents(root, known, findings)


def _check_arguments(operations):
    identities = set()
    for method, family, args, _ in operations:
        identity = (method, args.get("uri") or (args["from_uri"], args["to_uri"]))
        if identity in identities:
            raise ValueError(f"Duplicate destination identity for {family}")
        identities.add(identity)
        start, end = args.get("valid_from"), args.get("valid_to")
        if start and end and datetime.fromisoformat(start) >= datetime.fromisoformat(end):
            raise ValueError(f"Invalid source time interval for {family}")


def _matches(args, current):
    if "origin" in args:
        return current.get("source") == args["origin"] and current.get("title") == args["title"]
    return all(current.get(key) == args[key] for key in ("kind", "text", "title", "source", "scope", "meta"))


def run(source_path, store, dry_run=True) -> dict:
    """Apply a frozen snapshot with durable store receipts and a content-free report."""
    report = plan(source_path)
    report.update(dry_run=dry_run, planned_writes={}, written={}, already_present={},
                  edge_receipts=0, differences={}, failed=None)
    if dry_run:
        return report
    findings = Counter()
    operations = list(_operations(Path(source_path), findings))
    _check_arguments(operations)
    report["planned_writes"] = dict(Counter(family for _, family, _, _ in operations))
    blocked = set()
    for (family, reason), count in sorted(findings.items()):
        report["differences"].setdefault(family, {})[reason] = count
    for method, family, args, hide in operations:
        uri = args.get("uri")
        scope = args["scope"]
        receipt = "faustus-memory-v1:" + _digest([method, uri or args["source"]["uri"]])
        if method == "link" and blocked.intersection((args["from_uri"], args["to_uri"])):
            counts = report["differences"].setdefault(family, {})
            counts["edge_destination_changed"] = counts.get("edge_destination_changed", 0) + 1
            continue
        try:
            current = store.get_item(uri, scope=scope, as_of=args.get("valid_from"),
                                     include_silenced=True) if uri else None
            if current is not None and not _matches(args, current):
                blocked.add(uri)
                counts = report["differences"].setdefault(family, {})
                counts["destination_changed"] = counts.get("destination_changed", 0) + 1
                continue
            result = getattr(store, method)(**args, idempotency_key=receipt)
            if method == "add_document" and result["chunk_count"] != len(args["chunks"]):
                raise ValueError("Store returned a different chunk count")
            if hide:
                store.silence(uri, scope=scope, by_app="faustus", idempotency_key=receipt + ":silence")
        except Exception as exc:
            report["failed"] = {"family": family, "operation": method, "error": type(exc).__name__}
            break
        if method == "link":
            report["edge_receipts"] += 1
            continue
        bucket = report["already_present" if current is not None else "written"]
        bucket[family] = bucket.get(family, 0) + 1
    return report
