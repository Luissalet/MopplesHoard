"""Tests for the migration entry points using generated source databases."""

import json
import sqlite3
from contextlib import closing

import pytest

from mopple_hoard.migrate import faustus_context as migration


DDL = """
CREATE TABLE concepts (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '', details TEXT NOT NULL DEFAULT '',
    refs TEXT NOT NULL DEFAULT '[]', parent_id TEXT, created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL, removed_at TEXT, embedding BLOB
);
CREATE TABLE edges (
    id TEXT PRIMARY KEY, src TEXT NOT NULL, dst TEXT NOT NULL, rel TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, removed_at TEXT
);
CREATE TABLE history (
    id TEXT PRIMARY KEY, concept_id TEXT NOT NULL, ts TEXT NOT NULL, action TEXT NOT NULL,
    before TEXT, after TEXT
);
"""

CREATED = "2024-01-01T00:00:00+00:00"
CHANGED = "2024-02-01T00:00:00+00:00"
REMOVED = "2024-03-01T00:00:00+00:00"


def _project(path, *, full):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(DDL)
        db.execute("INSERT INTO concepts VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
            "root", "Relay", "module", "Routes invented messages", "Accepts a signal",
            json.dumps(["relay.py@dispatch"]), None, CREATED, CHANGED, None, b"\x00\x01",
        ))
        if not full:
            return
        db.executemany("INSERT INTO concepts VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
            ("helper", "Signal", "component", "", "", "[]", "root", CREATED, CHANGED, None, None),
            ("retired", "Old relay", "feature", "", "", "[]", None, CREATED, CHANGED, REMOVED, None),
        ])
        db.executemany("INSERT INTO edges VALUES (?,?,?,?,?,?,?)", [
            ("e1", "root", "helper", "calls", "old warrant", CREATED, REMOVED),
            ("e2", "root", "helper", "calls", "new warrant", CHANGED, None),
        ])
        db.executemany("INSERT INTO history VALUES (?,?,?,?,?,?)", [
            ("h1", "root", CREATED, "create", None, '{"name":"Relay"}'),
            ("h2", "retired", REMOVED, "remove", '{"name":"Old relay"}', None),
        ])


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source & #1"
    projects = root / "project_concepts"
    projects.mkdir(parents=True)
    _project(projects / "toy_alpha.db", full=True)
    _project(projects / "toy_beta.db", full=False)
    return root


class RecordingStore:
    """Minimal read-back and idempotency contract for tests run before store integration."""

    def __init__(self):
        self.items = {}
        self.edges = {}
        self.receipts = {}
        self.fail_link = False

    def _write(self, target, key, *, idempotency_key, **data):
        if idempotency_key in self.receipts:
            assert self.receipts[idempotency_key] == data
            return self.receipts[idempotency_key]
        target[key] = dict(data)
        self.receipts[idempotency_key] = data
        return data

    def put_item(self, **data):
        return self._write(self.items, data["uri"], **data)

    def link(self, **data):
        if self.fail_link:
            self.fail_link = False
            raise OSError("injected interruption")
        return self._write(self.edges, (data["from_uri"], data["to_uri"], data["rel"]), **data)

    def get_item(self, uri, *, scope, as_of, include_silenced=False):
        item = self.items.get(uri)
        if item and item["scope"] == scope and item["valid_from"] <= as_of:
            if item["valid_to"] is None or as_of < item["valid_to"]:
                return item

    def around(self, uri, *, scope):
        edges = [edge for edge in self.edges.values()
                 if edge["scope"] == scope and uri in (edge["from_uri"], edge["to_uri"])]
        return {"edges": edges}


def test_plan_and_default_run_are_read_only(source):
    before = {path.name: path.read_bytes() for path in (source / "project_concepts").glob("*.db")}
    report = migration.plan(source)
    assert report == {
        "project_databases": 2,
        "project_concepts": {
            "concepts": 4, "removed_concepts": 1, "edges": 2, "removed_edges": 1,
            "history": 2, "embeddings_to_rebuild": 2,
        },
        "planned": {"items": 4, "edges": 1, "parent_links": 1},
        "retained": {},
    }
    assert migration.run(source, object()) == {**report, "dry_run": True}
    assert {path.name: path.read_bytes() for path in (source / "project_concepts").iterdir()} == before
    assert "Relay" not in json.dumps(report)


def test_import_matches_the_scoped_graph_and_resumes_after_partial_write(source):
    store = RecordingStore()
    store.fail_link = True
    with pytest.raises(OSError, match="injected interruption"):
        migration.run(source, store, dry_run=False)
    assert len(store.items) == 3
    assert not store.edges
    report = migration.run(source, store, dry_run=False)
    assert report["expected"] == report["matched"] == {"items": 4, "edges": 2}
    assert set(report["differences"].values()) == {0}
    assert len(store.receipts) == 6
    assert migration.run(source, store, dry_run=False) == report
    assert len(store.receipts) == 6

    relays = [item for item in store.items.values() if item["title"] == "Relay"]
    assert {item["scope"]["project"] for item in relays} == {"toy_alpha", "toy_beta"}
    assert len({item["uri"] for item in relays}) == 2
    alpha = next(item for item in relays if item["scope"]["project"] == "toy_alpha")
    assert alpha["text"] == "Routes invented messages\n\nAccepts a signal"
    assert alpha["meta"]["legacy"]["refs"] == '["relay.py@dispatch"]'
    assert alpha["meta"]["history"][0]["action"] == "create"
    assert [edge["id"] for edge in alpha["meta"]["edges"]] == ["e1", "e2"]
    assert "embedding" not in alpha["meta"]["legacy"]
    assert {edge["rel"] for edge in store.edges.values()} == {"calls", "parent-of"}
    active = next(edge for edge in store.edges.values() if edge["rel"] == "calls")
    assert active["source"]["legacy_edge"]["note"] == "new warrant"
    retired = next(item for item in store.items.values() if item["title"] == "Old relay")
    assert store.get_item(retired["uri"], scope=retired["scope"], as_of=retired["valid_to"]) is None


def test_read_back_reports_drift_without_mutating_existing_receipts(source):
    store = RecordingStore()
    migration.run(source, store, dry_run=False)
    next(iter(store.items.values()))["title"] = "Diverged"
    store.edges.pop(next(iter(store.edges)))
    report = migration.run(source, store, dry_run=False)
    assert report["differences"]["items_changed"] == 1
    assert report["differences"]["edges_missing"] == 1
    assert report["matched"] == {"items": 3, "edges": 1}


def test_malformed_schema_fails_without_creating_data(source):
    path = source / "project_concepts" / "incomplete.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE concepts (id TEXT)")
    with pytest.raises(ValueError, match="concepts is missing columns"):
        migration.run(source, object(), dry_run=False)
    assert len(list((source / "project_concepts").iterdir())) == 3


def test_zero_length_removed_concept_is_reported_without_inventing_validity(source):
    path = source / "project_concepts" / "toy_alpha.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE concepts SET removed_at = created_at WHERE id = 'retired'")
    store = RecordingStore()
    report = migration.run(source, store, dry_run=False)
    assert report["planned"]["items"] == 4
    assert report["expected"]["items"] == report["matched"]["items"] == 3
    assert report["differences"]["unrepresentable_item_intervals"] == 1
    assert all(item["title"] != "Old relay" for item in store.items.values())
