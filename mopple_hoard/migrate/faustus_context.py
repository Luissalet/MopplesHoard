"""Prepare an offline snapshot of the project concept graph for Mopple."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path


_CONCEPTS = {
    "concepts": "id name kind summary details refs parent_id created_at updated_at removed_at embedding",
    "edges": "id src dst rel note created_at removed_at",
    "history": "id concept_id ts action before after",
}
_LOCAL = {
    "observations.db": ("observations", "observation_files", "summaries"),
    "project_context_index.db": ("project_context_indexes", "project_context_chunks"),
    "context_engine.db": ("context_packets", "context_receipts", "context_recall"),
    "state_mirror.db": ("state_entities", "state_observations", "state_relations"),
}


@contextmanager
def _snapshot(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        db.row_factory = sqlite3.Row
        yield db


def _inputs(source_path):
    root = Path(source_path)
    if not root.is_dir():
        raise FileNotFoundError("Expected the source data directory")
    folder = root / "project_concepts"
    if not folder.is_dir():
        raise FileNotFoundError("Expected a project_concepts directory inside the source data directory")
    return root, sorted(path for path in folder.glob("*.db") if path.is_file())


def _check_schema(db):
    for table, expected in _CONCEPTS.items():
        columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
        if missing := set(expected.split()) - columns:
            raise ValueError(f"{table} is missing columns: {', '.join(sorted(missing))}")


def _count(db, query):
    return db.execute(query).fetchone()[0]


def _counts(db):
    return {
        "concepts": _count(db, "SELECT count(*) FROM concepts"),
        "removed_concepts": _count(db, "SELECT count(*) FROM concepts WHERE removed_at IS NOT NULL"),
        "edges": _count(db, "SELECT count(*) FROM edges"),
        "removed_edges": _count(db, "SELECT count(*) FROM edges WHERE removed_at IS NOT NULL"),
        "history": _count(db, "SELECT count(*) FROM history"),
        "embeddings_to_rebuild": _count(db, "SELECT count(*) FROM concepts WHERE embedding IS NOT NULL"),
    }


def plan(source_path: str | Path) -> dict:
    """Count a data directory's eligible and retained records without reading row values."""
    root, projects = _inputs(source_path)
    totals = dict.fromkeys(("concepts", "removed_concepts", "edges", "removed_edges",
                           "history", "embeddings_to_rebuild"), 0)
    eligible = {"edges": 0, "parent_links": 0}
    for path in projects:
        with _snapshot(path) as db:
            _check_schema(db)
            for key, count in _counts(db).items():
                totals[key] += count
            eligible["edges"] += _count(db, """
                SELECT count(*) FROM (
                    SELECT e.src, e.dst, e.rel FROM edges e
                    JOIN concepts a ON a.id = e.src AND a.removed_at IS NULL
                    JOIN concepts b ON b.id = e.dst AND b.removed_at IS NULL
                    WHERE e.removed_at IS NULL
                    GROUP BY e.src, e.dst, e.rel
                )
            """)
            eligible["parent_links"] += _count(db, """
                SELECT count(*) FROM concepts child
                JOIN concepts parent ON child.parent_id = parent.id
                WHERE child.removed_at IS NULL AND parent.removed_at IS NULL
            """)
    retained = {}
    for filename, tables in _LOCAL.items():
        path = root / filename
        if path.is_file():
            with _snapshot(path) as db:
                retained[filename] = {table: _count(db, f"SELECT count(*) FROM {table}") for table in tables}
    return {
        "project_databases": len(projects),
        "project_concepts": totals,
        "planned": {"items": totals["concepts"], **eligible},
        "retained": retained,
    }


def _digest(*parts):
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _uri(project, identifier):
    return "hoard://faustus/concept/" + _digest(project, identifier)


def _instant(value):
    dt = datetime.fromisoformat(value)
    return dt.replace(tzinfo=dt.tzinfo or timezone.utc).astimezone(timezone.utc).isoformat(timespec="microseconds")


def _rows(db, table, columns):
    return [dict(row) for row in db.execute(f"SELECT {columns} FROM {table} ORDER BY id")]


def _graph(db, project, report):
    _check_schema(db)
    counts = _counts(db)
    for key, count in counts.items():
        report["project_concepts"][key] += count
    concepts = _rows(db, "concepts", "id, name, kind, summary, details, refs, parent_id, created_at, updated_at, removed_at")
    edges = _rows(db, "edges", "id, src, dst, rel, note, created_at, removed_at")
    history = _rows(db, "history", "id, concept_id, ts, action, before, after")
    known = {row["id"]: row for row in concepts}
    audit, original_edges = defaultdict(list), defaultdict(list)
    for row in history:
        if row["concept_id"] in known:
            audit[row["concept_id"]].append(row)
        else:
            report["differences"]["orphan_history"] += 1
    links = {}
    for edge in edges:
        anchor = edge["src"] if edge["src"] in known else edge["dst"]
        if anchor in known:
            original_edges[anchor].append(edge)
        else:
            report["differences"]["orphan_edges"] += 1
        if edge["removed_at"] is not None:
            continue
        endpoints = (known.get(edge["src"]), known.get(edge["dst"]))
        if any(node is None or node["removed_at"] is not None for node in endpoints):
            report["differences"]["invisible_edge_endpoints"] += 1
            continue
        key = (edge["src"], edge["dst"], edge["rel"])
        if key in links:
            report["differences"]["duplicate_graph_edges"] += 1
            continue
        links[key] = (edge, "edges")
    for row in concepts:
        parent = row["parent_id"]
        if parent is None or row["removed_at"] is not None:
            continue
        if parent not in known or known[parent]["removed_at"] is not None:
            report["differences"]["invisible_parents"] += 1
            continue
        edge = {"id": row["id"], "src": parent, "dst": row["id"], "rel": "parent-of",
                "note": "", "created_at": row["updated_at"], "removed_at": None}
        links[(parent, row["id"], "parent-of")] = (edge, "concepts.parent_id")
    scope = {"sphere": "work", "project": project, "world": None}
    items = []
    for row in concepts:
        cid = row["id"]
        start = _instant(row["created_at"])
        end = _instant(row["removed_at"]) if row["removed_at"] is not None else None
        if end is not None and end <= start:
            report["differences"]["unrepresentable_item_intervals"] += 1
            continue
        uri = _uri(project, cid)
        items.append({
            "uri": uri, "kind": "concept", "title": row["name"],
            "text": "\n\n".join(filter(None, (row["summary"], row["details"]))),
            "scope": scope, "by_app": "faustus",
            "source": {"uri": uri, "project_key": project, "table": "concepts", "legacy_id": cid},
            "valid_from": start, "valid_to": end,
            "meta": {"legacy": row, "history": audit[cid], "edges": original_edges[cid]},
            "idempotency_key": "project-context:v1:item:" + _digest(project, cid),
        })
    projected = []
    for edge, table in links.values():
        projected.append({
            "from_uri": _uri(project, edge["src"]), "to_uri": _uri(project, edge["dst"]),
            "rel": edge["rel"], "scope": scope, "by_app": "faustus",
            "source": {"project_key": project, "table": table, "legacy_edge": edge},
            "valid_from": _instant(edge["created_at"]),
            "idempotency_key": "project-context:v1:edge:" + _digest(project, table, edge["id"]),
        })
    return items, projected


def _same(actual, expected):
    return actual is not None and all(
        actual.get(key) == value for key, value in expected.items() if key != "idempotency_key"
    )


def run(source_path: str | Path, store, dry_run: bool = True) -> dict:
    """Import a frozen snapshot into a dedicated shadow Store and reconcile the graph.

    A dry run performs only the count plan and never calls the destination.
    For an interrupted write, rerun with the same snapshot and store. A changed
    snapshot needs its own shadow store. Destination failures propagate so they
    cannot be mistaken for successful delivery.
    """
    report = plan(source_path)
    report["dry_run"] = dry_run
    if dry_run:
        return report
    if store is None:
        raise TypeError("A destination store is required for a write")
    _, projects = _inputs(source_path)
    report["project_concepts"] = dict.fromkeys(report["project_concepts"], 0)
    report["project_databases"] = len(projects)
    report["differences"] = dict.fromkeys((
        "orphan_history", "orphan_edges", "invisible_edge_endpoints",
        "duplicate_graph_edges", "invisible_parents", "unrepresentable_item_intervals",
        "items_missing", "items_changed",
        "edges_missing", "edges_changed",
    ), 0)
    report["matched"] = {"items": 0, "edges": 0}
    report["expected"] = {"items": 0, "edges": 0}
    for path in projects:
        with _snapshot(path) as db:
            items, edges = _graph(db, path.stem, report)
        report["expected"]["items"] += len(items)
        report["expected"]["edges"] += len(edges)
        for kwargs in items:
            store.put_item(**kwargs)
        for kwargs in edges:
            store.link(**kwargs)
        for item in items:
            current = store.get_item(item["uri"], scope=item["scope"],
                                     as_of=item["valid_from"], include_silenced=True)
            if _same(current, item) and (item["valid_to"] is not None or not current.get("silenced_at")):
                report["matched"]["items"] += 1
            else:
                report["differences"]["items_missing" if current is None else "items_changed"] += 1
        for edge in edges:
            connected = store.around(edge["from_uri"], scope=edge["scope"])["edges"]
            current = next((row for row in connected if all(
                row[key] == edge[key] for key in ("from_uri", "to_uri", "rel")
            )), None)
            if _same(current, edge):
                report["matched"]["edges"] += 1
            else:
                report["differences"]["edges_missing" if current is None else "edges_changed"] += 1
    return report
