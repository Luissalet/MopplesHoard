"""Import or reconcile a Darwin SQLite snapshot through the Mopple Store API.

The first load and every later snapshot go through the same path: the destination's
Darwin rows are read (read-only) and compared with the snapshot. What is missing is
added, what differs is written again under the same URI, and what the source no
longer has is closed: edges get a ``valid_to``, facts are superseded and items are
silenced. Nothing is deleted. The same snapshot applied twice writes nothing.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path


# Table -> URI kind, primary key, title field, searchable body fields, valid-time candidates.
TABLES = {
    "sources": ("source", ("id",), "title", ("summary", "url", "repo"), ("first_seen", "created")),
    "source_aliases": ("source-alias", ("alias",), None, (), ()),
    "captures": ("capture", ("id",), None, ("text", "url"), ("at", "created")),
    "capture_sources": ("capture-source", ("capture_id", "source_id"), None, (), ()),
    "ideas": ("idea", ("id",), "title", ("benefit",), ("created",)),
    "proposals": ("proposal", ("id",), "target", ("reason",), ("created",)),
    "deliveries": ("delivery", ("id",), "target", ("repo", "commit_sha"), ("created",)),
    "capabilities": ("entity", ("id",), "name", ("detail", "key"), ("since",)),
    "capability_backing": ("capability-backing", ("capability_key",), None, ("note",), ("created",)),
    "gaps": ("gap", ("id",), "title", ("detail",), ("created",)),
    "gap_flags": ("gap-flag", ("gap_id",), None, ("reason",), ("flagged",)),
    "history": ("history", ("id",), "field", ("note",), ("at",)),
    "imports": ("import", ("id",), "name", (), ("at",)),
    "suits": ("suit", ("id",), "name", ("objective",), ("created",)),
    "suit_evaluations": ("suit-evaluation", ("id",), None, (), ("imported",)),
    "watches": ("watch", ("id",), "question", ("note",), ("created",)),
    "meta": ("knowledge-index", ("key",), "key", (), ()),
}

KNOWLEDGE_KEYS = ("radar_missing", "radar_runs", "radar_searched", "saved_filters")
SCOPE = {"sphere": "personal", "project": None, "world": None}
APP = "darwin"
VERSION = "darwin-v2"
RECEIPT_URI = "hoard://darwin/migration/knowledge-v1"
DOCUMENT_PREFIX = "hoard://darwin/document/capture-"
FACT_FIELDS = {
    "proposals": ("state",),
    "deliveries": ("relation", "implementation", "verification"),
    "capabilities": ("evidence", "operation"),
    "capability_backing": ("evidence",),
    "gaps": ("state",),
    "gap_flags": ("status",),
    "watches": ("state",),
}
# Darwin IDs are local to the one canonical source. The bridge row exists in addition
# to the direct primary-source reference so the facade can reconstruct both queries.
FOREIGN_KEYS = {
    "source_aliases": (("source_id", "sources", "aliases"),),
    "captures": (("source_id", "sources", "primary-source"),),
    "capture_sources": (("capture_id", "captures", "association-capture"),
                        ("source_id", "sources", "association-source")),
    "ideas": (("source_id", "sources", "source"),),
    "proposals": (("source_id", "sources", "source"), ("idea_id", "ideas", "idea")),
    "deliveries": (("proposal_id", "proposals", "proposal"), ("source_id", "sources", "source")),
    "gap_flags": (("gap_id", "gaps", "flags"),),
    "suit_evaluations": (("suit_id", "suits", "evaluation-of"),),
}
# Every URI kind this importer owns. Anything else under hoard://darwin/ is left alone.
KINDS = tuple(sorted({spec[0] for spec in TABLES.values()} | {"document", "migration"}))
KIND_TABLES = {spec[0]: table for table, spec in TABLES.items()} | {"document": "documents", "migration": "snapshot"}
SETTLE_PASSES = 2


@contextmanager
def _snapshot(source_path):
    path = Path(source_path).resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only = ON")
        db.execute("BEGIN")
        db.row_factory = sqlite3.Row
        yield db


def _where(table):
    if table == "meta":
        return " WHERE key IN (?, ?, ?, ?)", KNOWLEDGE_KEYS
    return "", ()


def _plan(db):
    existing = {
        row["name"] for row in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
    }
    missing = sorted(TABLES.keys() - existing)
    if missing:
        raise ValueError(f"Missing Darwin tables: {', '.join(missing)}")

    counts = {
        table: db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] for table in TABLES
    }
    items = dict(counts)
    where, args = _where("meta")
    items["meta"] = db.execute("SELECT COUNT(*) FROM meta" + where, args).fetchone()[0]
    documents = db.execute("SELECT COUNT(*) FROM captures WHERE text <> ''").fetchone()[0]
    return {
        "source_rows": counts,
        "items_by_table": items,
        "items": sum(items.values()),
        "documents": documents,
        "chunks": documents,
        "excluded_meta_rows": counts["meta"] - items["meta"],
    }


def plan(source_path) -> dict:
    """Read schema and counts in a single read-only SQLite snapshot."""
    with _snapshot(source_path) as db:
        return _plan(db)


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_dump(value).encode("utf-8")).hexdigest()


def _uri(kind, identity):
    # Numeric IDs stay visible for the old UI. Alias strings and compound keys
    # are represented by a stable digest and retained verbatim in item metadata.
    key = str(identity) if isinstance(identity, int) else _digest(identity)
    return f"hoard://darwin/{kind}/{key}"


def _instant(value):
    """A Darwin epoch as fixed-width ISO-8601 UTC, so the strings sort like the instants."""
    if value is not None:
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat(timespec="microseconds")
    return None


def _normal(value):
    """A stored or planned instant in one comparable form."""
    if value is None:
        return None
    moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _text(value):
    if value is None:
        return ""
    return str(value).replace("\x00", "�")


def _rows(db):
    result = {}
    for table, (_, keys, _, _, _) in TABLES.items():
        where, args = _where(table)
        order_by = ", ".join(f'"{key}"' for key in keys)
        query = f'SELECT * FROM "{table}"{where} ORDER BY {order_by}'
        result[table] = [dict(row) for row in db.execute(query, args)]
    return result


def _payload(table, row, extra=None):
    kind, keys, title_field, body_fields, times = TABLES[table]
    key = tuple(row[name] for name in keys)
    identity = key[0] if len(key) == 1 else key
    valid = next((row[name] for name in times if row[name] is not None), None)
    recorded = next(
        (row[name] for name in ("created", "at", "flagged", "imported", "seen") if row.get(name) is not None),
        None,
    )
    source = {
        "app": APP,
        "table": table,
        "key": identity if len(key) == 1 else list(key),
        "legacy_recorded_at": _instant(recorded),
    }
    metadata = {"legacy": row}
    if table == "capabilities":
        metadata["entity_type"] = "capability"
    if table == "sources":
        # Darwin lists its sources by last_seen; valid_from stays first_seen (the validity).
        metadata["first_seen"] = _instant(row["first_seen"])
        metadata["last_seen"] = _instant(row["last_seen"])
    metadata.update(extra or {})
    return {
        "uri": _uri(kind, identity),
        "kind": kind,
        "title": _text(row.get(title_field)).strip() or kind,
        "text": "\n".join(_text(row[field]) for field in body_fields if row[field]),
        "source": source,
        "scope": SCOPE,
        "valid_from": _instant(valid),
        "meta": metadata,
    }


def _linked_targets(table, row):
    for field, remote, relation in FOREIGN_KEYS.get(table, ()):
        if row[field] is not None:
            yield remote, "id", row[field], relation
    if row.get("capability_key"):
        yield "capabilities", "key", row["capability_key"], "capability"
    if table == "capabilities" and row["parent_key"]:
        yield "capabilities", "key", row["parent_key"], "child-of"
    if table == "history":
        yield row["entity"], "id", row["entity_id"], "history-of"
    if table == "captures" and row["declared"]:
        try:
            declared = json.loads(row["declared"])
        except (ValueError, TypeError):
            return
        reply = declared.get("reply_to") if isinstance(declared, dict) else None
        if isinstance(reply, dict) and isinstance(reply.get("capture_id"), int):
            yield "captures", "id", reply["capture_id"], "reply-to"


def _capture_sources(rows):
    """Darwin source ids of each capture: the primary one plus every association row."""
    found = defaultdict(set)
    for row in rows["captures"]:
        if row["source_id"] is not None:
            found[row["id"]].add(row["source_id"])
    for row in rows["capture_sources"]:
        found[row["capture_id"]].add(row["source_id"])
    return found


def _prepare(rows):
    linked = _capture_sources(rows)
    items = []
    for table, records in rows.items():
        for row in records:
            extra = None
            if table == "captures":
                ids = sorted(linked.get(row["id"], ()))
                extra = {"source_ids": ids, "source_uris": [_uri("source", i) for i in ids]}
            items.append((table, row, _payload(table, row, extra)))
    index = {}
    for table, row, item in items:
        for field in ("id", "key"):
            if field in row:
                index[table, field, row[field]] = item["uri"]
    links = []
    unresolved = Counter()
    for table, row, item in items:
        for remote, field, key, relation in _linked_targets(table, row):
            ref = index.get((remote, field, key))
            if ref:
                links.append((item, ref, relation))
            else:
                unresolved[table + ":" + relation] += 1
        if table == "capture_sources":
            capture = index.get(("captures", "id", row["capture_id"]))
            source = index.get(("sources", "id", row["source_id"]))
            if capture and source:
                links.append(({**item, "uri": capture}, source, "captured-source"))
    facts = [
        (item, field, row[field])
        for table, row, item in items
        for field in FACT_FIELDS.get(table, ())
        if row[field] is not None
    ]
    documents = [(item, row["text"]) for table, row, item in items if table == "captures" and row["text"]]
    return items, links, facts, documents, dict(unresolved)


def _desired(rows):
    """The destination state the snapshot asks for: items, documents, edges and facts by identity."""
    items, links, facts, documents, unresolved = _prepare(rows)
    wanted = {"items": {}, "documents": {}, "edges": {}, "facts": {}, "tables": {}}
    for table, _, item in items:
        wanted["items"][item["uri"]] = item
        wanted["tables"][item["uri"]] = table
    receipt = {
        "uri": RECEIPT_URI, "kind": "migration", "title": "Knowledge snapshot", "text": "",
        "source": {"app": APP, "kind": "snapshot"}, "scope": SCOPE, "valid_from": None,
        "meta": {"snapshot": _digest(rows), "migration_version": VERSION},
    }
    wanted["items"][RECEIPT_URI] = receipt
    wanted["tables"][RECEIPT_URI] = "snapshot"
    for item, text in documents:
        uri = item["uri"].replace("hoard://darwin/capture/", DOCUMENT_PREFIX, 1)
        wanted["documents"][uri] = {
            "uri": uri, "title": item["title"], "origin": item["source"], "valid_from": item["valid_from"],
            "chunks": [{"locator": "capture:text", "text": _text(text)}],
        }
        wanted["edges"][(item["uri"], uri, "transcript")] = {
            "source": item["source"], "valid_from": item["valid_from"], "table": "captures"}
    for item, ref, relation in links:
        wanted["edges"][(item["uri"], ref, relation)] = {
            "source": item["source"], "valid_from": item["valid_from"], "table": item["source"]["table"]}
    for item, field, value in facts:
        wanted["facts"][(item["uri"], "darwin." + field)] = {"value": value, "source": item["source"]}
    return wanted, unresolved


# ----------------------------------------------------------------------------- the destination


def _owned(uri):
    return any(uri.startswith(f"hoard://darwin/{kind}/") for kind in KINDS)


def _inventory(store):
    """The destination's current Darwin rows, read-only."""
    path = getattr(store, "path", None)
    if path is None:
        raise ValueError("Reconciling Darwin needs a file-backed Store")
    path = Path(path)
    inventory = {"items": {}, "chunks": defaultdict(list), "edges": {}, "facts": defaultdict(list),
                 "fact_marks": {}}
    if not path.is_file():
        return inventory
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        for kind in KINDS:
            prefix = f"hoard://darwin/{kind}/"
            for row in conn.execute("""
                SELECT i.uri, i.kind, i.title, i.text, i.meta, i.valid_from, i.silenced_at,
                       i.recorded_from, i.sphere, i.project, i.world, s.payload AS source
                FROM items i LEFT JOIN sources s ON s.uri = i.source_uri
                WHERE i.uri >= ? AND i.uri < ?
            """, (prefix, prefix[:-1] + "0")):
                inventory["items"][row["uri"]] = dict(row)
        for row in conn.execute("""
            SELECT document_uri, locator, text FROM chunks
            WHERE document_uri >= ? AND document_uri < ? ORDER BY document_uri, ordinal
        """, ("hoard://darwin/document/", "hoard://darwin/document0")):
            inventory["chunks"][row["document_uri"]].append({"locator": row["locator"], "text": row["text"]})
        for row in conn.execute("""
            SELECT e.from_uri, e.to_uri, e.rel, e.from_label, e.to_label, e.sphere, e.project, e.world,
                   e.valid_from, e.valid_to, e.recorded_from, s.payload AS source
            FROM edges e LEFT JOIN sources s ON s.uri = e.source_uri
            WHERE e.from_uri >= 'hoard://darwin/' AND e.from_uri < 'hoard://darwin0' AND e.by_app = ?
        """, (APP,)):
            if _owned(row["from_uri"]) and _owned(row["to_uri"]):
                inventory["edges"][(row["from_uri"], row["to_uri"], row["rel"])] = dict(row)
        for row in conn.execute("""
            SELECT uri, entity_uri, attribute, value, state, valid_from, valid_to, recorded_from, recorded_to
            FROM facts
            WHERE entity_uri >= 'hoard://darwin/' AND entity_uri < 'hoard://darwin0'
              AND by_app = ? AND attribute LIKE 'darwin.%'
        """, (APP,)):
            if not _owned(row["entity_uri"]):
                continue
            identity = (row["entity_uri"], row["attribute"])
            marks = inventory["fact_marks"]
            marks[identity] = max(marks.get(identity) or "", row["recorded_from"])
            if row["recorded_to"] is None and row["state"] == "ratified":
                inventory["facts"][identity].append(dict(row))
    return inventory


def _loads(text):
    try:
        return json.loads(text) if text is not None else None
    except ValueError:
        return text


def _item_matches(row, item):
    if (row["kind"], row["title"], row["text"]) != (item["kind"], item["title"], item["text"]):
        return False
    if (row["sphere"], row["project"] or None, row["world"] or None) != (
            SCOPE["sphere"], SCOPE["project"], SCOPE["world"]):
        return False
    if _loads(row["meta"]) != item["meta"] or _loads(row["source"]) != item["source"]:
        return False
    return item["valid_from"] is None or _normal(row["valid_from"]) == _normal(item["valid_from"])


def _document_matches(row, chunks, document):
    return (row["kind"] == "document" and row["title"] == document["title"]
            and _loads(row["source"]) == document["origin"]
            and (document["valid_from"] is None
                 or _normal(row["valid_from"]) == _normal(document["valid_from"]))
            and chunks == document["chunks"])


def _current(rows, now):
    return [row for row in rows
            if _normal(row["valid_from"]) <= now and (row["valid_to"] is None or _normal(row["valid_to"]) > now)]


class _Plan:
    def __init__(self):
        self.writes = []  # (stage, category, change, method, arguments, key)
        self.changes = defaultdict(Counter)
        self.differences = Counter()

    def add(self, stage, category, change, method, arguments, mark):
        key = None
        if method not in ("silence", "restore"):
            key = f"{VERSION}:" + _digest([stage, category, mark, arguments])
        self.writes.append((stage, category, change, method, arguments, key))
        self.changes[change][category] += 1

    def keep(self, category):
        self.changes["unchanged"][category] += 1


def _reconcile(wanted, inventory, now):
    """Compare the snapshot with the destination and return the writes that bring them together."""
    plan = _Plan()
    tables = wanted["tables"]

    # 1. Close the edges the snapshot no longer has.
    for identity, row in sorted(inventory["edges"].items()):
        if identity in wanted["edges"]:
            continue
        if row["valid_to"] is not None and _normal(row["valid_to"]) <= now:
            continue
        if _normal(row["valid_from"]) >= now:
            plan.differences["removed_edges_not_yet_valid"] += 1
            continue
        arguments = dict(from_uri=identity[0], to_uri=identity[1], rel=identity[2],
                         from_label=row["from_label"], to_label=row["to_label"], scope=SCOPE,
                         source=_loads(row["source"]), valid_to=now)
        plan.add(1, "edges", "removed", "link", arguments, row["recorded_from"])

    # 2. Items: add or rewrite, and restore what the source shows again.
    for uri, item in wanted["items"].items():
        row = inventory["items"].get(uri)
        category = tables[uri]
        if row is None or not _item_matches(row, item):
            arguments = {key: value for key, value in item.items()}
            plan.add(2, category, "changed" if row else "added", "put_item", arguments,
                     row and row["recorded_from"])
        else:
            plan.keep(category)
        if row is not None and row["silenced_at"] is not None:
            plan.add(3, category, "restored", "restore", {"uri": uri, "scope": SCOPE}, None)

    # 3. Documents (capture transcripts).
    for uri, document in wanted["documents"].items():
        row = inventory["items"].get(uri)
        if row is None or not _document_matches(row, inventory["chunks"].get(uri, []), document):
            plan.add(4, "documents", "changed" if row else "added", "add_document",
                     {**document, "scope": SCOPE}, row and row["recorded_from"])
        else:
            plan.keep("documents")
        if row is not None and row["silenced_at"] is not None:
            plan.add(4, "documents", "restored", "restore", {"uri": uri, "scope": SCOPE}, None)

    # 4. Edges: add, rewrite or reopen.
    for identity, edge in wanted["edges"].items():
        row = inventory["edges"].get(identity)
        category = "edges:" + edge["table"]
        matches = (row is not None and row["valid_to"] is None and _loads(row["source"]) == edge["source"]
                   and (edge["valid_from"] is None or _normal(row["valid_from"]) == _normal(edge["valid_from"])))
        if matches:
            plan.keep(category)
            continue
        arguments = dict(from_uri=identity[0], to_uri=identity[1], rel=identity[2], scope=SCOPE,
                         source=edge["source"], valid_from=edge["valid_from"])
        plan.add(5, category, "changed" if row else "added", "link", arguments, row and row["recorded_from"])

    # 5. Facts: assert what is new or changed. A ratified assertion retires the old value from now on.
    for identity, fact in wanted["facts"].items():
        rows = _current(inventory["facts"].get(identity, []), now)
        if any(_loads(row["value"]) == fact["value"] for row in rows):
            plan.keep("facts")
            continue
        arguments = dict(entity_uri=identity[0], attribute=identity[1], value=fact["value"],
                         evidence={"snapshot_item": identity[0]}, source=fact["source"],
                         state="ratified", scope=SCOPE)
        plan.add(6, "facts", "changed" if rows else "added", "put_fact", arguments,
                 inventory["fact_marks"].get(identity))

    # 6. Supersede, from now on, what the snapshot no longer asserts.
    for identity, rows in sorted(inventory["facts"].items()):
        if identity in wanted["facts"]:
            continue
        for value in sorted({row["value"] for row in _current(rows, now)}):
            arguments = dict(entity_uri=identity[0], attribute=identity[1], value=_loads(value),
                             valid_from=now, evidence={"snapshot_item": identity[0]},
                             source={"app": APP, "removed": True}, state="superseded", scope=SCOPE)
            plan.add(7, "facts", "removed", "put_fact", arguments, inventory["fact_marks"].get(identity))

    # 7. Silence the items and documents the source no longer has.
    for uri, row in sorted(inventory["items"].items()):
        if row["silenced_at"] is None and uri not in wanted["items"] and uri not in wanted["documents"]:
            category = KIND_TABLES.get(row["kind"], row["kind"])
            plan.add(8, category, "removed", "silence", {"uri": uri, "scope": SCOPE}, None)

    plan.writes.sort(key=lambda write: write[0])
    return plan


class _Interrupted(Exception):
    pass


def _apply(store, plan, accepted, report):
    for stage, category, change, method, arguments, key in plan.writes:
        report["failed_stage"] = method
        options = {"idempotency_key": key} if key is not None else {}
        try:
            getattr(store, method)(**arguments, by_app=APP, **options)
        except Exception as error:
            if method == "put_fact" and arguments["state"] == "superseded" and type(error) is ValueError:
                # Nothing current overlaps any more: an earlier write already retired it.
                plan.differences["facts_already_retired"] += 1
                continue
            # Store exceptions can include source values. The operator report carries
            # only a class and the stage so the source never leaks into job logs.
            report["error"] = type(error).__name__
            raise _Interrupted from None
        accepted[category] += 1
    report.pop("failed_stage", None)


def _totals(plan):
    return {change: sum(counts.values()) for change, counts in sorted(plan.changes.items())}


def central_revision(path):
    """Only an initialized workspace supersedes the original import file."""
    if not path or not Path(path).is_file():
        return None
    with _snapshot(path) as db:
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='darwin_workspace'").fetchone():
            return None
        row = db.execute("SELECT revision FROM darwin_workspace WHERE id=1").fetchone()
        return row[0] if row else None


def _central_rows(db):
    state = db.execute("SELECT * FROM darwin_workspace WHERE id=1").fetchone()
    if not state or not TABLES.keys() <= json.loads(state["layout"]).keys():
        raise ValueError("Incomplete Darwin workspace layout")
    if db.execute("SELECT count(*) FROM darwin_rows").fetchone()[0] != state["row_count"]:
        raise ValueError("Incomplete Darwin workspace")
    rows = {name: [] for name in TABLES}
    for name in TABLES:
        for raw, in db.execute("SELECT payload FROM darwin_rows WHERE dataset=? ORDER BY rid", (name,)):
            rows[name].append(json.loads(raw))
        keys = TABLES[name][1]
        rows[name].sort(key=lambda row: tuple(row[k] for k in keys))
    counts = {name: len(items) for name, items in rows.items()}
    rows["meta"] = [row for row in rows["meta"] if row["key"] in KNOWLEDGE_KEYS]
    included = {name: len(items) for name, items in rows.items()}
    documents = sum(bool(row["text"]) for row in rows["captures"])
    return {"source_rows": counts, "items_by_table": included, "items": sum(included.values()),
            "documents": documents, "chunks": documents, "excluded_meta_rows": counts["meta"] - included["meta"],
            "workspace_revision": state["revision"]}, rows


def run(source_path, store, dry_run=True) -> dict:
    """Serialize index writers and offline activation across processes."""
    if dry_run or not getattr(store, "path", None):
        return _run(source_path, store, dry_run)
    # Separate SQLite lock file. The importer can still commit each small
    # batch to the store. A crashed importer releases its OS locks.
    guard = Path(store.path).resolve().with_suffix(".darwin.lock")
    with closing(sqlite3.connect(guard, timeout=0)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        return _run(source_path, store, dry_run)


def _run(source_path, store, dry_run) -> dict:
    """Reconcile a snapshot with the destination, or return the counts-only plan without one.

    A dry run with a destination reports what would be added, changed and removed. An
    apply writes only those differences and then compares again. A stopped run is
    resumed by running it again. The report carries counts and categories only.
    """
    central = central_revision(getattr(store, "path", None)) is not None
    if central:
        if Path(source_path).resolve() != Path(store.path).resolve():
            raise ValueError("The Darwin workspace is active. Refresh from the central store.")
        with _snapshot(store.path) as db:
            report, rows = _central_rows(db)
    else:
        with _snapshot(source_path) as db:
            report = _plan(db)
            rows = _rows(db)
    wanted, unresolved = _desired(rows)
    report.update(
        dry_run=dry_run,
        status="dry_run" if dry_run else "ready",
        differences={"unresolved_links": unresolved},
    )
    if store is None:
        if dry_run:
            return report
        raise ValueError("A Mopple Store is required for a write")

    first = _reconcile(wanted, _inventory(store), _now())
    expected = Counter(category for _, category, _, _, _, _ in first.writes)
    report.update(
        changes=_totals(first),
        reconcile={change: dict(sorted(counts.items())) for change, counts in sorted(first.changes.items())},
    )
    accepted, passes, current = Counter(), 0, first
    if not dry_run:
        try:
            while current.writes and passes < SETTLE_PASSES:
                passes += 1
                if passes > 1:
                    expected += Counter(category for _, category, _, _, _, _ in current.writes)
                _apply(store, current, accepted, report)
                report["differences"].update({k: v for k, v in current.differences.items() if v})
                current = _reconcile(wanted, _inventory(store), _now())
            if current.writes:
                report["differences"]["unsettled"] = len(current.writes)
            report["status"] = "complete" if not current.writes else "partial"
        except _Interrupted:
            report["status"] = "partial"
    else:
        report["differences"].update({k: v for k, v in first.differences.items() if v})
    report.update(expected=dict(sorted(expected.items())), acknowledged=dict(sorted(accepted.items())),
                  passes=passes)
    if central and not dry_run and report["status"] == "complete":
        with store._transaction(write=True) as db:
            acknowledged = db.execute("UPDATE darwin_workspace SET indexed=revision WHERE id=1 AND revision=?",
                                      (report["workspace_revision"],))
            if not acknowledged.rowcount:
                report["status"] = "partial"
                report["differences"]["workspace_changed"] = True
    return report
