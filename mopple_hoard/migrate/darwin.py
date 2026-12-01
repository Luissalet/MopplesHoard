"""Prepare or import a frozen Darwin SQLite snapshot through the Mopple Store API."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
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
RECEIPT_URI = "hoard://darwin/migration/knowledge-v1"
ALL_TIMES = "9999-12-30"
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


def _digest(value):
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _uri(kind, identity):
    # Numeric IDs stay visible for the old UI. Alias strings and compound keys
    # are represented by a stable digest and retained verbatim in item metadata.
    key = str(identity) if isinstance(identity, int) else _digest(identity)
    return f"hoard://darwin/{kind}/{key}"


def _instant(value):
    if value is not None:
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat(timespec="microseconds")
    return None


def _text(value):
    if value is None:
        return ""
    return str(value).replace("\x00", "\ufffd")


def _rows(db):
    result = {}
    for table, (_, keys, _, _, _) in TABLES.items():
        where, args = _where(table)
        order_by = ", ".join(f'"{key}"' for key in keys)
        query = f'SELECT * FROM "{table}"{where} ORDER BY {order_by}'
        result[table] = [dict(row) for row in db.execute(query, args)]
    return result


def _payload(table, row):
    kind, keys, title_field, body_fields, times = TABLES[table]
    key = tuple(row[name] for name in keys)
    identity = key[0] if len(key) == 1 else key
    valid = next((row[name] for name in times if row[name] is not None), None)
    recorded = next(
        (row[name] for name in ("created", "at", "flagged", "imported", "seen") if row.get(name) is not None),
        None,
    )
    source = {
        "app": "darwin",
        "table": table,
        "key": identity if len(key) == 1 else list(key),
        "legacy_recorded_at": _instant(recorded),
    }
    metadata = {"legacy": row}
    if table == "capabilities":
        metadata["entity_type"] = "capability"
    return {
        "uri": _uri(kind, identity),
        "kind": kind,
        "title": _text(row.get(title_field)).strip() or kind,
        "text": "\n".join(_text(row[field]) for field in body_fields if row[field]),
        "source": source,
        "scope": SCOPE,
        "valid_from": _instant(valid),
        "meta": metadata,
        "by_app": "darwin",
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


def _prepare(rows):
    items = [(table, row, _payload(table, row)) for table, records in rows.items() for row in records]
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


def _current(store, uri):
    return store.get_item(uri, scope=SCOPE, as_of=ALL_TIMES, include_silenced=True)


def _compare(existing, item):
    if existing is None:
        return "missing"
    for field, value in item.items():
        if field == "valid_from" and value is None:
            continue
        if existing.get(field) != value:
            return "different"
    return "matched"


def _write(report, stage, write, identity, **kwargs):
    report["failed_stage"] = stage
    write(
        **kwargs, scope=SCOPE, by_app="darwin", idempotency_key="darwin-v1:" + _digest(identity)
    )
    report["acknowledged"][stage] += 1


def run(source_path, store, dry_run=True) -> dict:
    """Compare or import a frozen snapshot, reporting aggregate differences only.

    Use the same snapshot after an interrupted run. Store receipts cover each
    mutation, including the snapshot reservation, even when a reply is lost.
    """
    with _snapshot(source_path) as db:
        report = _plan(db)
        rows = _rows(db)
    items, links, facts, documents, unresolved = _prepare(rows)
    snapshot = _digest(rows)
    report.update(
        dry_run=dry_run,
        status="dry_run" if dry_run else "ready",
        expected={"items": len(items), "edges": len(links) + len(documents), "facts": len(facts), "documents": len(documents)},
        acknowledged={"items": 0, "edges": 0, "facts": 0, "documents": 0},
        differences={"unresolved_links": unresolved, "items_before": {}, "snapshot_mismatch": False},
    )
    if store is None:
        if dry_run:
            return report
        raise ValueError("A Mopple Store is required for a write")

    try:
        report["failed_stage"] = "compare"
        receipt = _current(store, RECEIPT_URI)
        if receipt and receipt.get("meta", {}).get("snapshot") != snapshot:
            report["differences"]["snapshot_mismatch"] = True
            report["status"] = "conflict"
            return report
        for table, _, item in items:
            counts = report["differences"]["items_before"].setdefault(
                table, {"missing": 0, "different": 0, "matched": 0}
            )
            counts[_compare(_current(store, item["uri"]), item)] += 1
        if any(c["different"] for c in report["differences"]["items_before"].values()):
            report["status"] = "conflict"
            return report
        if dry_run:
            return report

        report["failed_stage"] = "reserve_snapshot"
        store.put_item(
            RECEIPT_URI, "migration", "Knowledge snapshot", scope=SCOPE, by_app="darwin",
            source={"app": "darwin", "kind": "snapshot"},
            meta={"snapshot": snapshot}, idempotency_key="darwin-v1:snapshot",
        )
        for _, _, item in items:
            fields = {k: v for k, v in item.items() if k not in ("scope", "by_app")}
            _write(report, "items", store.put_item, ["item", item["uri"]], **fields)

        for item, text in documents:
            uri = item["uri"].replace("/capture/", "/document/capture-", 1)
            _write(
                report, "documents", store.add_document, ["document", uri],
                uri=uri, title=item["title"], origin=item["source"], valid_from=item["valid_from"],
                chunks=[{"locator": "capture:text", "text": _text(text)}],
            )
            _write(
                report, "edges", store.link, ["edge", item["uri"], uri, "transcript"],
                from_uri=item["uri"], to_uri=uri, rel="transcript", source=item["source"],
                valid_from=item["valid_from"],
            )
        for item, ref, relation in links:
            _write(
                report, "edges", store.link, ["edge", item["uri"], ref, relation],
                from_uri=item["uri"], to_uri=ref, rel=relation, source=item["source"],
                valid_from=item["valid_from"],
            )
        for item, field, value in facts:
            # The snapshot asserts what Darwin currently records. Its creation
            # date does not establish when the current state took effect.
            _write(
                report, "facts", store.put_fact, ["fact", item["uri"], field],
                entity_uri=item["uri"], attribute="darwin." + field, value=value,
                evidence={"snapshot_item": item["uri"]}, source=item["source"], state="ratified",
            )
        report["status"] = "complete"
    except Exception as error:
        # Store exceptions can include source values. The operator report carries
        # only a class and the stage so the source never leaks into job logs.
        report.update(status="partial", error=type(error).__name__)
        return report
    finally:
        if report["status"] != "partial":
            report.pop("failed_stage", None)
    return report
