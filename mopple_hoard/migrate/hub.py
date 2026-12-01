"""Import a frozen Hub knowledge snapshot through the public Store API."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote


_REFS = "SELECT id, from_uri, to_uri, rel, from_label, to_label, note, by_app, ts FROM edges"
_THREADS = """
    SELECT t.id, t.title, t.kind, t.task_id, t.status, t.resolution, t.resolved_by,
           t.created, t.updated, t.space_id
    FROM threads t
    WHERE t.kind <> 'task' AND (t.status = 'resolved' OR EXISTS (
        SELECT 1 FROM messages m WHERE m.thread_id = t.id AND m.kind = 'resolution'
    ))
"""
_HISTORY = """
    SELECT id, field, action, author, created, before_text, after_text, resolution_id, undo_of, message_id
    FROM agora_decision_history WHERE thread_id = ?
    ORDER BY message_id
"""
_RESOLUTIONS = """
    SELECT id AS message_id, author, created, body AS after_text
    FROM messages WHERE thread_id = ? AND kind = 'resolution' ORDER BY id
"""
_PRODUCTION = """
    SELECT d.id, d.order_id, d.gate_id, d.piece_id, d.space_id, d.decision, d.note,
           d.situation, d.created, ot.thread_id
    FROM agora_order_decisions d LEFT JOIN agora_order_threads ot ON ot.order_id = d.order_id
"""
_LESSON_DIRS = (
    "agora-console/studio-lessons",
    "agora-console/faustus/faustus-aprendiz/instincts/agora-tutor",
)
_LESSON_FIELDS = ("author", "message_id", "thread_id", "trigger", "action", "created")
_PERSONAL = {"sphere": "personal", "project": None, "world": None}


@contextmanager
def _snapshot(source_path):
    with ExitStack() as stack:
        root = Path(source_path).resolve(strict=True)
        databases = []
        for name in ("refs.db", "agora.db"):
            db = stack.enter_context(closing(sqlite3.connect(
                (root / name).as_uri() + "?mode=ro", uri=True,
            )))
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            databases.append(db)
        yield root, *databases


def _lesson_files(root):
    files = {}
    for folder in reversed(_LESSON_DIRS):
        for file in (root / folder).glob("*.json"):
            if re.fullmatch(r"[1-9][0-9]{0,18}", file.stem):
                files[int(file.stem)] = (folder, file)
    return files


def _inventory(refs, agora, files):
    def count(db, query):
        return db.execute(f"SELECT COUNT(*) FROM ({query})").fetchone()[0]

    # Validate all projections before touching Store, including empty databases.
    agora.execute(_HISTORY, (0,))
    agora.execute(_RESOLUTIONS, (0,))
    candidates = {
        "refs": count(refs, _REFS),
        "decisions": count(agora, _THREADS),
        "production_decisions": count(agora, _PRODUCTION),
        "lesson_files": len(files),
    }
    details = {
        "currently_resolved": count(agora, f"{_THREADS} AND t.status = 'resolved'"),
        "resolution_messages": count(agora, f"""
            SELECT 1 FROM messages WHERE kind = 'resolution'
            AND thread_id IN (SELECT id FROM ({_THREADS}))
        """),
        "decision_edits": count(agora, f"""
            SELECT 1 FROM agora_decision_history WHERE thread_id IN (SELECT id FROM ({_THREADS}))
        """),
    }
    return {"candidates": candidates, "details": details}


def plan(source_path) -> dict:
    """Count eligible records and effective lesson filenames, without reading payloads."""
    with _snapshot(source_path) as (root, refs, agora):
        return _inventory(refs, agora, _lesson_files(root))


def _time(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="microseconds")


def _uri(app, kind, key):
    return f"hoard://{app}/{kind}/{quote(str(key), safe='')}"


def _source(file, table, row_id, **metadata):
    return {"importer": "hub", "file": file, "table": table, "id": row_id, **metadata}


def _key(op, args):
    data = json.dumps(args, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")
    return f"migrate:hub:v1:{op}:{hashlib.sha256(data).hexdigest()}"


def _work(space):
    return {"sphere": "work", "project": space, "world": None}


def _edge(from_uri, to_uri, rel, scope, source, timestamp, *, by_app="agora",
          from_label="", to_label=""):
    return {
        "from_uri": from_uri, "to_uri": to_uri, "rel": rel, "scope": scope, "source": source,
        "valid_from": _time(timestamp), "valid_to": None, "by_app": by_app,
        "from_label": from_label, "to_label": to_label,
    }


def _ref(row):
    source = _source("refs.db", "edges", row["id"], note=row["note"], source_ts=row["ts"])
    return _edge(row["from_uri"], row["to_uri"], row["rel"], _PERSONAL, source, row["ts"],
                 by_app=row["by_app"], from_label=row["from_label"], to_label=row["to_label"])


def _item(kind, key, title, body, space, source, at, meta):
    return {
        "uri": _uri("agora", kind, key), "kind": kind, "title": title, "text": body,
        "scope": _work(space), "source": source, "valid_from": _time(at), "valid_to": None,
        "by_app": "agora",
        "meta": meta,
    }


def _thread_decision(db, row):
    history = [
        dict(entry, field="resolution", action="recorded")
        for entry in db.execute(_RESOLUTIONS, (row["id"],))
    ]
    history.extend(dict(entry) for entry in db.execute(_HISTORY, (row["id"],)))
    history.sort(key=lambda entry: entry["message_id"])
    state = ("reopened" if row["status"] != "resolved"
             else "current" if row["resolution"] is not None else "withdrawn")
    at = max((entry["created"] for entry in history), default=row["updated"])
    if state == "reopened":
        at = row["updated"]
    source = _source("agora.db", "threads", row["id"], space=row["space_id"])
    meta = {key: row[key] for key in ("kind", "status", "created", "updated", "resolved_by", "task_id")}
    meta.update(state=state, history=history)
    item = _item("decision", f"thread-{row['id']}", row["title"], row["resolution"] or "",
                 row["space_id"], source, at, meta)
    targets = [("thread", row["id"])]
    if row["task_id"] is not None:
        targets.append(("task", row["task_id"]))
    return item, targets, at, state != "current"


def _production_decision(row):
    situation = json.loads(row["situation"])
    if not isinstance(situation, dict):
        raise ValueError("Invalid production decision situation")
    source = _source("agora.db", "agora_order_decisions", row["id"], space=row["space_id"])
    meta = {key: row[key] for key in ("order_id", "gate_id", "piece_id", "decision", "created", "thread_id")}
    meta["situation"] = situation
    item = _item("decision", f"production-{row['id']}", f"Production decision {row['id']}: {row['decision']}",
                 row["note"], row["space_id"], source, row["created"], meta)
    targets = [("order", row["order_id"]), ("gate", row["gate_id"]), ("piece", row["piece_id"])]
    if row["thread_id"] is not None:
        targets.append(("thread", row["thread_id"]))
    return item, targets, row["created"], False


def _lesson(message_id, folder, file):
    record = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise ValueError("Invalid lesson record")
    if folder == _LESSON_DIRS[0]:
        record = record["lesson"]
        if record is None:
            return None
    if (not isinstance(record, dict) or type(record.get("message_id")) is not int
            or record["message_id"] != message_id):
        raise ValueError("Invalid lesson message identity")
    lesson = {key: record[key] for key in _LESSON_FIELDS}
    if (type(lesson["thread_id"]) is not int or lesson["thread_id"] < 1
            or any(not isinstance(lesson[key], str) for key in ("trigger", "action", "author"))):
        raise ValueError("Invalid lesson fields")
    source = _source(f"{folder}/{message_id}.json", "lesson", message_id, space="estudio")
    source["author"] = lesson["author"]
    item = _item("lesson", message_id, lesson["trigger"], lesson["action"],
                 "estudio", source, lesson["created"], lesson)
    return item, [("thread", lesson["thread_id"]), ("message", message_id)], lesson["created"], False


def _matches(result, expected):
    return result is not None and all(result.get(field) == value for field, value in expected.items())


class _Difference(ValueError):
    def __init__(self, code):
        self.code = code


def _put_edge(store, edge):
    seen = (store.around(edge["from_uri"], scope=edge["scope"], as_of=at)["edges"]
            for at in (edge["valid_from"], None))
    for current in (candidate for graph in seen for candidate in graph):
        if all(current[key] == edge[key] for key in ("from_uri", "to_uri", "rel")):
            if _matches(current, edge):
                return
            raise _Difference("existing_edge_differs")
    result = store.link(**edge, idempotency_key=_key("link", edge))
    if not _matches(result, edge):
        raise _Difference("edge_result_differs")


def _put_item(store, record):
    item, targets, at, hidden = record
    query = {"uri": item["uri"], "scope": item["scope"], "include_silenced": True}
    current = store.get_item(**query) or store.get_item(**query, as_of=item["valid_from"])
    if current is None:
        result = store.put_item(**item, idempotency_key=_key("item", item))
        if not _matches(result, item) or not _matches(
            store.get_item(**query, as_of=item["valid_from"]), item,
        ):
            raise _Difference("item_result_differs")
        current = result
    elif not _matches(current, item):
        raise _Difference("existing_item_differs")

    for kind, key in targets:
        target = _uri("agora", kind, key)
        edge = _edge(item["uri"], target, "recorded_in" if kind in ("thread", "message") else "about",
                     item["scope"], item["source"], at)
        _put_edge(store, edge)

    if hidden and current.get("silenced_at") is None:
        args = {"uri": item["uri"], "scope": item["scope"], "by_app": "agora"}
        result = store.silence(**args, idempotency_key=_key("silence", item))
        if not result or result.get("silenced_at") is None:
            raise _Difference("silence_result_differs")
    elif not hidden and current.get("silenced_at") is not None:
        raise _Difference("destination_item_silenced")


def run(source_path, store, dry_run=True) -> dict:
    """Reconcile a frozen snapshot. Committed Store receipts let the same snapshot resume."""
    if not dry_run and store is None:
        raise ValueError("A Store is required for a write run")
    with _snapshot(source_path) as (root, refs, agora):
        files = _lesson_files(root)
        inventory = _inventory(refs, agora, files)
        report = {
            **inventory, "dry_run": dry_run,
            "verified": dict.fromkeys(inventory["candidates"], 0),
            "withdrawn_lessons": 0, "differences": [],
        }
        if dry_run:
            return report

        def apply(group, records, convert, save):
            for row in records:
                try:
                    save(store, convert(row))
                except _Difference as exc:
                    report["differences"].append({"group": group, "id": row["id"], "reason": exc.code})
                except (ValueError, KeyError, TypeError, OverflowError, OSError) as exc:
                    report["differences"].append({
                        "group": group, "id": row["id"], "reason": type(exc).__name__,
                    })
                else:
                    report["verified"][group] += 1

        apply("refs", refs.execute(_REFS + " ORDER BY id"), _ref, _put_edge)
        apply("decisions", agora.execute(_THREADS + " ORDER BY t.id"),
              lambda row: _thread_decision(agora, row), _put_item)
        apply("production_decisions", agora.execute(_PRODUCTION + " ORDER BY d.id"),
              _production_decision, _put_item)

        def save_lesson(destination, lesson):
            message_id, record = lesson
            if record is not None:
                _put_item(destination, record)
                return
            current = destination.get_item(_uri("agora", "lesson", message_id),
                                           scope=_work("estudio"), include_silenced=True)
            if current is not None and current.get("silenced_at") is None:
                raise _Difference("withdrawn_lesson_still_visible")
            report["withdrawn_lessons"] += 1

        lessons = ({"id": message_id, "file": files[message_id]} for message_id in sorted(files))
        apply("lesson_files", lessons,
              lambda row: (row["id"], _lesson(row["id"], *row["file"])), save_lesson)

        report["unverified"] = {
            group: count - report["verified"][group]
            for group, count in inventory["candidates"].items()
        }
        return report
