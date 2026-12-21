"""Exercise migration against a synthetic brain database and vault."""

import importlib
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

from mopple_hoard.migrate.faustus_brain import _scope, _uri, plan, run


@pytest.fixture
def brain(tmp_path):
    source = tmp_path / "source #1"
    source.mkdir()
    with sqlite3.connect(source / "brain.db") as db:
        db.executescript(SCHEMA)
        db.execute(
            "INSERT INTO notes(owner,path,title,source,hash) VALUES(?,?,?,?,?)",
            ("reader", "Notes/Notebook.md", "Notebook", "note:Notes/Notebook.md",
             hashlib.sha256(b"# Old revision").hexdigest()),
        )
        db.executemany("INSERT INTO notes(owner,path,title) VALUES(?,?,?)", [
            ("reader", "Notes/Missing.md", "Missing"),
            ("editor", "Notes/Notebook.md", "Notebook"),
        ])
        db.executemany("INSERT INTO notes_fts VALUES(?,?,?,?)", [
            ("reader", "Notes/Notebook.md", "notebook", "old revision"),
            ("reader", "Notes/Missing.md", "missing", "folded text"),
            ("editor", "Notes/Notebook.md", "notebook", "different owner"),
        ])
        db.executemany(
            "INSERT INTO entities(id,owner,project,name,hidden,merged_into) VALUES(?,?,?,?,?,?)",
            [("e1", "reader", "", "Subject", 0, ""), ("e2", "reader", "", "Target", 0, ""),
             ("e3", "reader", "", "Merged", 1, "e1"), ("e4", "reader", "lab", "Projected", 0, "")],
        )
        db.executemany(
            """INSERT INTO relations(id,owner,src,rel,dst,dst_value,valid_from,valid_until,
                                     asserted_at,evidence,status)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            [
                ("r1", "reader", "e1", "works_at", "", "First", "2024-01-01",
                 "2025-01-01", "2024-01-10", '["note:Notes/Notebook.md"]', "superseded"),
                ("r2", "reader", "e1", "works_at", "", "Second", "2025-01-01",
                 "", "2025-01-10", '["mem:example"]', "active"),
                ("r3", "reader", "e1", "knows", "e2", "", "", "", "2025-02-01", "[]", "active"),
                ("r4", "reader", "e1", "reviewed", "", "Withdrawn", "", "", "2025-02-01", "[]", "retracted"),
                ("r5", "reader", "e1", "knows", "e4", "", "", "", "2025-02-01", "[]", "active"),
                ("r6", "reader", "e1", "likes", "", "Tea", "", "", "2025-02-01", "[]", "active"),
                ("r7", "reader", "e1", "likes", "", "Coffee", "", "", "2025-02-01", "[]", "active"),
            ],
        )
        db.executemany(
            """INSERT INTO relation_versions(relation_id,owner,recorded_at,payload)
               VALUES (?,?,?,?)""",
            [("r1", "reader", "2024-01-10T00:00:00Z", '{"status":"active"}'),
             ("r1", "reader", "2025-01-10T00:00:00Z", '{"status":"superseded"}')],
        )
        db.executemany("INSERT INTO brain_ratified(owner,ref,ratified_at,note) VALUES(?,?,?,?)", [
            ("reader", f"rel:{ref}", "2026-01-01T10:00:00Z", "Reviewed")
            for ref in ("r1", "r2", "r6", "r7")
        ])
        db.executemany("INSERT INTO links VALUES(?,?,?,?,?,?)", [
            ("reader", "Notes/Notebook.md", "Loose", "Loose.md", "shown", 0),
            ("reader", "Notes/Notebook.md", "Loose", "Loose.md", "shown", 0),
            ("reader", "Notes/Notebook.md", "Loose", "Loose.md", "", 1),
            ("reader", "Notes/Notebook.md", "Unknown", None, "", 0),
        ])
        db.executemany("INSERT INTO mentions VALUES(?,?,?,?)", [
            ("reader", "e1", "note:Notes/Notebook.md", "2025-05-01"),
            ("reader", "e1", "session:example", "2025-05-01"),
        ])
        db.execute("INSERT INTO sync_state(owner,path,synced_at) VALUES('reader','Notes/Notebook.md','2025-01-01')")
        db.execute("INSERT INTO vault_state(owner,path,base_zone) VALUES('reader','Notes/Notebook.md','Base')")
        db.execute("INSERT INTO user_zones(owner,path,text) VALUES('reader','Notes/Notebook.md','User zone')")
        db.execute("INSERT INTO trash(id,owner,path,content) VALUES('t1','reader','Removed.md','Removed text')")
        db.execute("INSERT INTO sync_runs(id,owner,at) VALUES('s1','reader','2025-01-01')")
        db.execute("CREATE TABLE unfamiliar (value TEXT)")
    for file, raw in {
        "reader/Notes/Notebook.md": b"\xef\xbb\xbf---\r\ntitle: Notebook\r\n---\r\n[[Loose]]\r\n",
        "reader/Loose.md": b"# Loose",
        "editor/Notes/Notebook.md": b"# Other notebook",
        "reader/Bases/Toy.base": b"views:\n  - type: table\n    name: Toy\n",
        "reader/Canvas/Toy.canvas": b'{"nodes":[],"edges":[]}',
        "reader/.trash/Backed up.md": b"# Backed up",
        "reader/.keep": b"",
        "unknown/Other.md": b"# Unknown owner",
    }.items():
        path = source / "vault" / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    return source


class RecordingStore:
    """Contract double that binds each retry key to an operation and its arguments."""

    def __init__(self):
        self.calls = {}
        self.fail_once = None

    def _record(self, operation, *, idempotency_key, **arguments):
        if self.fail_once == operation:
            self.fail_once = None
            raise RuntimeError("Private data from destination")
        value = operation, arguments
        if idempotency_key in self.calls and self.calls[idempotency_key] != value:
            raise ValueError("Idempotency conflict")
        self.calls[idempotency_key] = value
        return arguments

    def put_item(self, **arguments):
        return self._record("item", **arguments)

    def put_fact(self, **arguments):
        return self._record("fact", **arguments)

    def link(self, **arguments):
        return self._record("edge", **arguments)

    def silence(self, **arguments):
        return self._record("silence", **arguments)

    def records(self, operation):
        return [arguments for kind, arguments in self.calls.values() if kind == operation]


def test_counts_only_plan(brain, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("A count-only plan cannot open vault files")

    monkeypatch.setattr(Path, "read_bytes", forbidden)
    report = plan(brain / "brain.db")
    assert report["row_candidates"]["notes"] == 3
    assert report["row_candidates"]["relation_versions"] == 2
    assert report["source_tables"]["notes_fts"] == 3
    assert report["derived_or_operational"] == {"notes_fts": 3, "sync_runs": 1}
    assert report["unmapped_tables"] == {"unfamiliar": 0}
    assert report["vault_files"] == {"(none)": 1, ".base": 1, ".canvas": 1, ".md": 5}
    assert run(brain, object()) == {**report, "dry_run": True}
    assert "Notebook" not in json.dumps(report)


def test_projection_and_lossless_record_archive(brain):
    store = RecordingStore()
    original_db = (brain / "brain.db").read_bytes()
    report = run(brain, store, dry_run=False)
    assert report["complete"]
    assert report["written_or_replayed"]["relation_versions"] == 2
    assert report["written_or_replayed"]["links"] == 4
    assert report["written_or_replayed"]["relation_edges"] == 1
    assert report["written_or_replayed"]["wikilink_edges"] == 2
    assert report["written_or_replayed"]["mention_edges"] == 1
    assert report["written_or_replayed"]["fact_projections"] == 3
    assert report["differences"] == {
        "duplicate_edge_occurrences": 1, "file_only_notes": 1,
        "files_in_unknown_owner_partitions": 1, "index_only_notes": 1,
        "markdown_differs_from_index": 1, "mentions_without_same_scope_endpoint": 1,
        "other_vault_files": 1, "overlapping_ratifications_archive_only": 2,
        "relation_scope_mismatch": 1, "retracted_relations_archive_only": 1,
        "unresolved_or_missing_wikilinks": 1,
    }
    items = store.records("item")
    same_path = [item for item in items if item["meta"].get("vault_path") == "Notes/Notebook.md"]
    assert len({item["scope"]["world"] for item in same_path}) == 2
    assert len({item["uri"] for item in same_path}) == 2
    edited = next(item for item in same_path if "[[Loose]]" in item["text"])
    assert "original_bytes_base64" in edited["meta"]
    indexed = next(item for item in items if item["title"] == "Missing")
    assert indexed["text"] == "folded text"
    assert indexed["meta"]["body_format"] == "folded_fts"
    snapshots = [item["meta"]["row"] for item in items
                 if item["meta"].get("table") == "relation_versions"]
    assert [row["recorded_at"][:10] for row in snapshots] == ["2024-01-10", "2025-01-10"]
    assert json.loads(snapshots[0]["payload"])["status"] == "active"
    facts = {fact["value"]: fact for fact in store.records("fact") if isinstance(fact["value"], str)}
    assert facts["First"]["state"] == "ratified"
    assert facts["First"]["valid_to"] == facts["Second"]["valid_from"]
    assert facts["Second"]["evidence"]["citations"] == [{"reference": "mem:example"}]
    assert len(store.records("silence")) == 1
    assert (brain / "brain.db").read_bytes() == original_db
    assert "Notebook" not in json.dumps(report)


def test_retry_and_snapshot_change(brain):
    store = RecordingStore()
    store.fail_once = "edge"
    partial = run(brain, store, dry_run=False)
    assert not partial["complete"]
    assert partial["error"] == {"category": "relation_edges", "type": "RuntimeError"}
    assert "Private data" not in json.dumps(partial)
    complete = run(brain, store, dry_run=False)
    original_receipts = store.calls.copy()
    assert complete["complete"]
    assert run(brain, store, dry_run=False) == complete
    assert store.calls == original_receipts
    (brain / "vault/reader/Loose.md").write_text("# Changed", encoding="utf-8")
    conflict = run(brain, store, dry_run=False)
    assert conflict["error"] == {"category": "snapshot", "type": "ValueError"}
    assert conflict["written_or_replayed"] == {}
    assert store.calls == original_receipts


def test_public_store_contract(brain, tmp_path):
    real = importlib.import_module("mopple_hoard.store")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from mopple_hoard.store.routes import router

    store = real.open_store(tmp_path / "mopple")
    report = run(brain, store, dry_run=False)
    assert report["complete"], report
    again = run(brain, store, dry_run=False)
    assert again["complete"] and again["accepted"] == {} and again["expected"] == {}
    assert again["changes"]["unchanged"] == report["changes"]["added"]
    with sqlite3.connect(store.path) as conn:
        item, scope = conn.execute(
            "SELECT uri, world FROM items WHERE title='Subject'"
        ).fetchone()
        count = conn.execute("SELECT COUNT(*) FROM outbox_seen").fetchone()[0]
        # Visibility changes carry no receipt: they are idempotent state changes.
        written = report["written_or_replayed"]
        assert count == sum(written.values()) - written["hidden_entities"]
    assert store.get_item(item) is None
    scoped = {"world": scope}
    assert store.get_item(item, scope=scoped)["title"] == "Subject"
    assert {fact["value"] for fact in store.facts(item, "2024-12-01", scope=scoped)
            if fact["attribute"] == "works_at"} == {"First"}
    assert {fact["value"] for fact in store.facts(item, "2025-01-01", scope=scoped)
            if fact["attribute"] == "works_at"} == {"Second"}
    assert {edge["rel"] for edge in store.around(item, scope=scoped)["edges"]} == {"knows", "mentions"}

    app = FastAPI()
    app.state.store = store
    app.include_router(router)
    with TestClient(app) as client:
        response = client.get("/api/store/facts", params={
            "entity_uri": item, "world": scope, "as_of": "2025-01-01",
        })
    assert response.status_code == 200
    assert {fact["value"] for fact in response.json() if fact["attribute"] == "works_at"} == {"Second"}


def _tables(store):
    """Every destination row the importer can write, for before/after comparisons."""
    with sqlite3.connect(store.path) as conn:
        return {table: sorted(map(tuple, conn.execute(f"SELECT * FROM {table}")))
                for table in ("items", "edges", "facts", "outbox_seen")}


def _note(owner, path):
    return _uri("note", owner, path), {"sphere": "personal", "world": _scope(owner)["world"]}


def test_reconcile_same_snapshot_changes_nothing(brain, tmp_path):
    real = importlib.import_module("mopple_hoard.store")
    store = real.open_store(tmp_path / "mopple")
    preview = run(brain, store)
    assert preview["dry_run"] and preview["accepted"] == {}
    assert preview["changes"]["added"] == sum(preview["reconcile"]["added"].values()) > 0
    assert _tables(store)["items"] == []
    first = run(brain, store, dry_run=False)
    assert first["complete"] and first["remaining"] == {}
    assert first["reconcile"]["added"] == preview["reconcile"]["added"]
    before = _tables(store)
    for dry_run in (True, False):
        again = run(brain, store, dry_run=dry_run)
        assert again["expected"] == {} and again["accepted"] == {} and again["remaining"] == {}
        assert again["changes"] == {"added": 0, "changed": 0, "removed": 0,
                                    "unchanged": first["changes"]["added"]}
        assert _tables(store) == before


def test_reconcile_later_snapshot(brain, tmp_path):
    real = importlib.import_module("mopple_hoard.store")
    store = real.open_store(tmp_path / "mopple")
    assert run(brain, store, dry_run=False)["complete"]
    before = _tables(store)
    subject = _uri("entity", "reader", "e1")
    scoped = {"world": _scope("reader")["world"]}
    loose, reader = _note("reader", "Loose.md")
    loose_before = store.get_item(loose, scope=reader)

    vault = brain / "vault"
    (vault / "reader/Added.md").write_bytes(b"# Added")
    (vault / "reader/Loose.md").write_bytes(b"# Loose, edited")
    (vault / "editor/Notes/Notebook.md").unlink()
    with sqlite3.connect(brain / "brain.db") as db:
        db.execute("INSERT INTO notes(owner,path,title) VALUES('reader','Added.md','Added')")
        db.execute("INSERT INTO links VALUES('reader','Notes/Notebook.md','Added','Added.md','',0)")
        db.execute("DELETE FROM notes WHERE owner='editor'")
        db.execute("DELETE FROM notes_fts WHERE owner='editor'")
        db.execute("DELETE FROM relations WHERE id='r3'")
        db.execute("UPDATE relations SET dst_value='Third' WHERE id='r2'")

    preview = run(brain, store)
    assert _tables(store) == before
    added, changed, removed = (preview["reconcile"][name] for name in ("added", "changed", "removed"))
    assert added == {"links": 1, "vault_note": 1, "wikilink_edges": 1}
    assert changed == {"fact_projections": 1, "relations": 1, "snapshot": 1, "vault_note": 1}
    assert removed == {"edges": 1, "fact_projections": 1, "note": 1, "relations": 1}
    assert preview["changes"]["replaced"] == 1

    report = run(brain, store, dry_run=False)
    assert report["complete"], report
    assert report["accepted"] == report["expected"] and report["remaining"] == {}
    assert report["reconcile"] == preview["reconcile"]
    assert "Third" not in json.dumps(report) and "Added" not in json.dumps(report)

    # No duplicates: every first-load URI is still the one row it was, plus the additions.
    after = _tables(store)
    assert len(after["items"]) == len(before["items"]) + 2
    new, new_scope = _note("reader", "Added.md")
    assert store.get_item(new, scope=new_scope)["title"] == "Added"
    edited = store.get_item(loose, scope=reader)
    assert edited["text"] == "# Loose, edited"
    assert edited["valid_from"] == loose_before["valid_from"]
    assert edited["recorded_from"] > loose_before["recorded_from"]
    gone, gone_scope = _note("editor", "Notes/Notebook.md")
    assert store.get_item(gone, scope=gone_scope) is None
    assert store.get_item(gone, scope=gone_scope, include_silenced=True)["silenced_at"]
    assert {edge["rel"] for edge in store.around(subject, scope=scoped)["edges"]} == {"mentions"}
    with sqlite3.connect(store.path) as conn:
        closed = conn.execute("SELECT valid_to FROM edges WHERE rel='knows' AND to_uri=?",
                              (_uri("entity", "reader", "e2"),)).fetchone()[0]
    assert closed is not None  # closed, not deleted
    current = {fact["attribute"]: fact["value"] for fact in store.facts(subject, scope=scoped)}
    assert current["works_at"] == "Third" and "knows" not in current
    assert {edge["rel"] for edge in store.around(new, scope=new_scope)["edges"]} == {"wikilink"}

    settled = _tables(store)
    again = run(brain, store, dry_run=False)
    assert again["complete"] and again["expected"] == {} and _tables(store) == settled

    (vault / "editor/Notes/Notebook.md").write_bytes(b"# Other notebook")
    with sqlite3.connect(brain / "brain.db") as db:
        db.execute("INSERT INTO notes(owner,path,title) VALUES('editor','Notes/Notebook.md','Notebook')")
    restored = run(brain, store, dry_run=False)
    assert restored["complete"] and restored["changes"]["restored"] == 1
    assert restored["reconcile"]["added"] == {} and restored["reconcile"]["removed"] == {}
    assert restored["reconcile"]["changed"] == {"snapshot": 1}
    assert store.get_item(gone, scope=gone_scope)["text"] == "# Other notebook"


def test_reconcile_keeps_a_sibling_fact_with_the_same_value(brain, tmp_path):
    real = importlib.import_module("mopple_hoard.store")
    store = real.open_store(tmp_path / "mopple")
    with sqlite3.connect(brain / "brain.db") as db:
        db.executemany(
            "INSERT INTO relations(id,owner,src,rel,dst,dst_value,evidence,status) VALUES(?,?,?,?,?,?,?,?)",
            [(ident, "reader", "e1", "drinks", "", "Water", "[]", "active") for ident in ("r8", "r9")],
        )
    assert run(brain, store, dry_run=False)["complete"]
    with sqlite3.connect(brain / "brain.db") as db:
        db.execute("DELETE FROM relations WHERE id='r9'")
    report = run(brain, store, dry_run=False)
    assert report["complete"], report
    assert report["reconcile"]["removed"]["fact_projections"] == 1
    assert report["changes"]["reasserted"] == 1
    subject, scoped = _uri("entity", "reader", "e1"), {"world": _scope("reader")["world"]}
    drinks = [fact for fact in store.facts(subject, scope=scoped) if fact["attribute"] == "drinks"]
    assert [fact["evidence"]["record"] for fact in drinks] == [_uri("brain-record", "relations", "r8")]
    assert run(brain, store, dry_run=False)["expected"] == {}


def test_reconcile_stopped_run_resumes(brain, tmp_path, monkeypatch):
    real = importlib.import_module("mopple_hoard.store")
    store = real.open_store(tmp_path / "mopple")
    assert run(brain, store, dry_run=False)["complete"]
    (brain / "vault/reader/Loose.md").write_bytes(b"# Loose, edited")
    with sqlite3.connect(brain / "brain.db") as db:
        db.execute("DELETE FROM relations WHERE id='r3'")
    original = type(store).link

    def failing(self, *args, **kwargs):
        raise RuntimeError("Private data from destination")

    monkeypatch.setattr(type(store), "link", failing)
    stopped = run(brain, store, dry_run=False)
    assert not stopped["complete"] and stopped["error"] == {"category": "edges", "type": "RuntimeError"}
    assert stopped["remaining"] and "Private data" not in json.dumps(stopped)
    monkeypatch.setattr(type(store), "link", original)
    resumed = run(brain, store, dry_run=False)
    assert resumed["complete"], resumed
    assert resumed["reconcile"]["changed"] == stopped["reconcile"]["changed"]
    assert run(brain, store, dry_run=False)["expected"] == {}


SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
        owner TEXT NOT NULL, path TEXT NOT NULL, title TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '',
        hash TEXT NOT NULL DEFAULT '', mtime REAL NOT NULL DEFAULT 0,
        size INTEGER NOT NULL DEFAULT 0, frontmatter TEXT NOT NULL DEFAULT '{}',
        tags TEXT NOT NULL DEFAULT '[]', updated_at TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (owner, path)
    );
CREATE TABLE IF NOT EXISTS links (
        owner TEXT NOT NULL, src_path TEXT NOT NULL, target TEXT NOT NULL,
        dst_path TEXT, label TEXT NOT NULL DEFAULT '',
        is_embed INTEGER NOT NULL DEFAULT 0
    );
CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
        owner UNINDEXED, path UNINDEXED, title, body
    );
CREATE TABLE IF NOT EXISTS sync_state (
        owner TEXT NOT NULL, path TEXT NOT NULL, source TEXT NOT NULL DEFAULT '',
        rendered_hash TEXT NOT NULL DEFAULT '', file_hash TEXT NOT NULL DEFAULT '',
        synced_at TEXT NOT NULL DEFAULT '', PRIMARY KEY (owner, path)
    );
CREATE TABLE IF NOT EXISTS user_zones (
        owner TEXT NOT NULL, path TEXT NOT NULL, text TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT '', PRIMARY KEY (owner, path)
    );
CREATE TABLE IF NOT EXISTS trash (
        id TEXT PRIMARY KEY, owner TEXT NOT NULL, path TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '',
        content TEXT NOT NULL DEFAULT '', effect TEXT NOT NULL DEFAULT '',
        deleted_at TEXT NOT NULL DEFAULT '', restored_at TEXT
    );
CREATE TABLE IF NOT EXISTS sync_runs (
        id TEXT PRIMARY KEY, owner TEXT NOT NULL, at TEXT NOT NULL,
        report TEXT NOT NULL DEFAULT '{}'
    );
CREATE TABLE IF NOT EXISTS vault_state (
        owner TEXT NOT NULL, path TEXT NOT NULL, source TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT '', render_key TEXT NOT NULL DEFAULT '',
        file_hash TEXT NOT NULL DEFAULT '', mtime_ns INTEGER NOT NULL DEFAULT 0,
        size INTEGER NOT NULL DEFAULT -1, base_fm TEXT NOT NULL DEFAULT '{}',
        base_zone TEXT NOT NULL DEFAULT '', user_path INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL DEFAULT '', PRIMARY KEY (owner, path)
    );
CREATE TABLE IF NOT EXISTS vault_refused (
        owner TEXT NOT NULL, path TEXT NOT NULL, hash TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (owner, path)
    );
CREATE TABLE IF NOT EXISTS entities (
        id                  TEXT PRIMARY KEY,
        owner               TEXT NOT NULL DEFAULT '',
        project             TEXT NOT NULL DEFAULT '',
        name                TEXT NOT NULL DEFAULT '',
        fold_name           TEXT NOT NULL DEFAULT '',
        type                TEXT NOT NULL DEFAULT 'other',
        aliases             TEXT NOT NULL DEFAULT '[]',
        summary             TEXT NOT NULL DEFAULT '',
        summary_sources     TEXT NOT NULL DEFAULT '[]',
        summary_locked      INTEGER NOT NULL DEFAULT 0,
        summary_updated_at  TEXT NOT NULL DEFAULT '',
        facts_hash          TEXT NOT NULL DEFAULT '',
        hidden              INTEGER NOT NULL DEFAULT 0,
        merged_into         TEXT NOT NULL DEFAULT '',
        created_at          TEXT NOT NULL DEFAULT '',
        updated_at          TEXT NOT NULL DEFAULT ''
    );
CREATE TABLE IF NOT EXISTS relations (
        id            TEXT PRIMARY KEY,
        owner         TEXT NOT NULL DEFAULT '',
        project       TEXT NOT NULL DEFAULT '',
        src           TEXT NOT NULL DEFAULT '',
        rel           TEXT NOT NULL DEFAULT '',
        dst           TEXT NOT NULL DEFAULT '',
        dst_value     TEXT NOT NULL DEFAULT '',
        valid_from    TEXT NOT NULL DEFAULT '',
        valid_until   TEXT NOT NULL DEFAULT '',
        asserted_at   TEXT NOT NULL DEFAULT '',
        evidence      TEXT NOT NULL DEFAULT '[]',
        confidence    REAL NOT NULL DEFAULT 0.6,
        method        TEXT NOT NULL DEFAULT 'rule',
        status        TEXT NOT NULL DEFAULT 'active',
        superseded_by TEXT NOT NULL DEFAULT '',
        created_at    TEXT NOT NULL DEFAULT '',
        updated_at    TEXT NOT NULL DEFAULT ''
    );
CREATE TABLE IF NOT EXISTS mentions (
        owner       TEXT NOT NULL DEFAULT '',
        entity_id   TEXT NOT NULL DEFAULT '',
        source_ref  TEXT NOT NULL DEFAULT '',
        created_at  TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(entity_id, source_ref)
    );
CREATE TABLE IF NOT EXISTS brain_meta (
        owner       TEXT NOT NULL DEFAULT '',
        key         TEXT NOT NULL DEFAULT '',
        value       TEXT NOT NULL DEFAULT '',
        updated_at  TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(owner, key)
    );
CREATE TABLE IF NOT EXISTS relation_versions (version INTEGER PRIMARY KEY AUTOINCREMENT, relation_id TEXT NOT NULL, owner TEXT NOT NULL, recorded_at TEXT NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS extraction_log (
        owner        TEXT NOT NULL DEFAULT '',
        source_ref   TEXT NOT NULL DEFAULT '',
        hash         TEXT NOT NULL DEFAULT '',
        method       TEXT NOT NULL DEFAULT 'rule',
        extracted_at TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(owner, source_ref, method)
    );
CREATE TABLE IF NOT EXISTS brain_ratified (
        owner        TEXT NOT NULL DEFAULT '',
        ref          TEXT NOT NULL DEFAULT '',
        ratified_at  TEXT NOT NULL DEFAULT '',
        note         TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(owner, ref)
    );
"""
