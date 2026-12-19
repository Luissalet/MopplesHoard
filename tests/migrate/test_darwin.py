"""Test the import against a disposable database with Darwin's 17-table schema."""

import json
import sqlite3
from contextlib import closing

import pytest

from mopple_hoard.migrate.darwin import RECEIPT_URI, plan, run
from mopple_hoard.store import open_store
from mopple_hoard.migrate import refresh


def test_workspace_refresh_without_original_database(source, tmp_path):
    destination = tmp_path / "central"
    store = open_store(destination)
    with closing(sqlite3.connect(source)) as db, store._transaction(write=True) as dst:
        db.row_factory = sqlite3.Row
        layout = {}
        for name, in db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
            layout[name] = [row[1] for row in db.execute(f'PRAGMA table_info("{name}")')]
            for row in db.execute(f'SELECT rowid AS _row, * FROM "{name}"'):
                data = {k: row[k] for k in layout[name]}
                dst.execute("INSERT INTO darwin_rows VALUES (?,?,?)", (name, row["_row"], json.dumps(data)))
        dst.execute("INSERT INTO darwin_workspace VALUES(1,'sample',?,1,0,(SELECT count(*) FROM darwin_rows))",
                    (json.dumps(layout),))
    with pytest.raises(ValueError, match="central"):
        run(source, store, dry_run=False)
    source.unlink()
    with closing(sqlite3.connect(store.path.with_suffix(".darwin.lock"))) as lock:
        lock.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            run(store.path, store, dry_run=False)
        assert run(store.path, store)["workspace_revision"] == 1
    report = run(store.path, store, dry_run=False)
    assert report["status"] == "complete", report
    assert report["workspace_revision"] == 1
    assert report["excluded_meta_rows"] == 1
    assert store.get_item("hoard://darwin/source/1")["meta"]["legacy"]["key"] == "source:example"
    with store._transaction(write=True) as db:
        assert db.execute("SELECT indexed FROM darwin_workspace").fetchone()[0] == 1
        db.execute("""UPDATE darwin_rows SET payload=json_set(payload,'$.title','Revised')
                      WHERE dataset='sources' AND rid=1""")
        db.execute("UPDATE darwin_workspace SET revision=2")
    entry = {"name": "darwin", "source": "darwin", "files": [{"from": str(source), "as": "darwin.db"}],
             "prepare": ["unused"]}
    (destination / refresh.PLAN_FILE).write_text(json.dumps({"sources": [entry]}), encoding="utf-8")

    def index(key, path, data):
        assert key == "darwin" and path == store.path.resolve()
        assert run(path, store, dry_run=False)["status"] == "complete"
        return {"exit_code": 0}

    result = refresh.refresh(destination, force=True, runner=index,
                             prepare_runner=lambda cmd: pytest.fail("stale source"), publisher=lambda *a: None)
    assert result["ran"] == ["darwin"], result
    assert store.get_item("hoard://darwin/source/1")["title"] == "Revised"
    with store._transaction(write=True) as db:
        assert db.execute("SELECT indexed FROM darwin_workspace").fetchone()[0] == 2
        db.execute("DELETE FROM darwin_rows")
    with pytest.raises(ValueError, match="Incomplete"):
        run(store.path, store)


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sources(
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT 'repo', url TEXT, repo TEXT, github_id INTEGER,
  title TEXT, summary TEXT, license TEXT, stars TEXT, legacy_radar_no INTEGER, first_seen REAL, last_seen REAL,
  captures INTEGER NOT NULL DEFAULT 0, created REAL, updated REAL, meta TEXT);
CREATE INDEX IF NOT EXISTS sources_radar ON sources(legacy_radar_no);
CREATE TABLE IF NOT EXISTS source_aliases(alias TEXT PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id));
CREATE TABLE IF NOT EXISTS captures(
  id INTEGER PRIMARY KEY, capture_key TEXT NOT NULL UNIQUE, channel TEXT NOT NULL, source_id INTEGER REFERENCES sources(id),
  at REAL, author TEXT, chat TEXT, text TEXT, url TEXT, attachment TEXT, provenance TEXT, declared TEXT, created REAL);
CREATE INDEX IF NOT EXISTS captures_source ON captures(source_id);
CREATE INDEX IF NOT EXISTS captures_channel ON captures(channel, at);
CREATE TABLE IF NOT EXISTS capture_sources(capture_id INTEGER NOT NULL, source_id INTEGER NOT NULL, PRIMARY KEY(capture_id, source_id));
CREATE TABLE IF NOT EXISTS ideas(
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, source_id INTEGER REFERENCES sources(id), title TEXT, benefit TEXT,
  created REAL, updated REAL);
CREATE TABLE IF NOT EXISTS proposals(
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, source_id INTEGER REFERENCES sources(id), idea_id INTEGER REFERENCES ideas(id),
  target TEXT, capability_key TEXT, state TEXT NOT NULL DEFAULT 'pendiente', reason TEXT, origin TEXT,
  agora_space TEXT, agora_task INTEGER, agora_thread INTEGER, declared TEXT, created REAL, updated REAL);
CREATE INDEX IF NOT EXISTS proposals_source ON proposals(source_id);
CREATE INDEX IF NOT EXISTS proposals_target ON proposals(target, state);
CREATE TABLE IF NOT EXISTS deliveries(
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, proposal_id INTEGER REFERENCES proposals(id), source_id INTEGER REFERENCES sources(id),
  target TEXT, capability_key TEXT, repo TEXT, commit_sha TEXT, relation TEXT NOT NULL DEFAULT 'desconocida',
  implementation TEXT NOT NULL DEFAULT 'sin_implementar', verification TEXT NOT NULL DEFAULT 'desconocida', evidence TEXT,
  agora_space TEXT, agora_task INTEGER, declared TEXT, created REAL, updated REAL);
CREATE INDEX IF NOT EXISTS deliveries_source ON deliveries(source_id);
CREATE TABLE IF NOT EXISTS capabilities(
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, parent_key TEXT, level TEXT NOT NULL, name TEXT, app_id TEXT, detail TEXT,
  evidence TEXT NOT NULL DEFAULT 'declarada', operation TEXT NOT NULL DEFAULT 'desconocida', since REAL, seen REAL, meta TEXT);
CREATE INDEX IF NOT EXISTS capabilities_parent ON capabilities(parent_key);
CREATE INDEX IF NOT EXISTS capabilities_app ON capabilities(app_id);
CREATE TABLE IF NOT EXISTS gaps(
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, detail TEXT, target TEXT, capability_key TEXT, state TEXT NOT NULL DEFAULT 'abierta',
  watch TEXT, created REAL, updated REAL);
CREATE TABLE IF NOT EXISTS history(
  id INTEGER PRIMARY KEY, entity TEXT NOT NULL, entity_id INTEGER NOT NULL, field TEXT NOT NULL, old TEXT, new TEXT,
  at REAL NOT NULL, by TEXT, note TEXT);
CREATE INDEX IF NOT EXISTS history_entity ON history(entity, entity_id);
CREATE TABLE IF NOT EXISTS imports(id INTEGER PRIMARY KEY, name TEXT, file TEXT, sha256 TEXT, at REAL, counts TEXT);
CREATE TABLE IF NOT EXISTS capability_backing(
  capability_key TEXT PRIMARY KEY, evidence TEXT NOT NULL, note TEXT, by TEXT, created REAL, updated REAL);
CREATE TABLE IF NOT EXISTS suits(
  id INTEGER PRIMARY KEY, slug TEXT NOT NULL UNIQUE, name TEXT NOT NULL, objective TEXT, inputs TEXT, concepts TEXT, operations TEXT,
  views TEXT, acceptance TEXT, recipe TEXT, judgement TEXT, origin TEXT, proposal TEXT, created REAL, updated REAL);
CREATE TABLE IF NOT EXISTS suit_evaluations(
  id INTEGER PRIMARY KEY, suit_id INTEGER NOT NULL REFERENCES suits(id) ON DELETE CASCADE, eval_id TEXT NOT NULL, payload TEXT NOT NULL,
  sha256 TEXT, backing_at_import TEXT, imported REAL, UNIQUE(suit_id, eval_id));
CREATE TABLE IF NOT EXISTS gap_flags(
  gap_id INTEGER PRIMARY KEY REFERENCES gaps(id) ON DELETE CASCADE, status TEXT NOT NULL, capability_key TEXT, evidence TEXT, reason TEXT,
  matched TEXT, flagged REAL, updated REAL);
CREATE TABLE IF NOT EXISTS watches(
  id INTEGER PRIMARY KEY, question TEXT NOT NULL, note TEXT, target TEXT, state TEXT NOT NULL DEFAULT 'activa',
  seen TEXT, last_checked REAL, last_news TEXT, last_news_at REAL, created REAL, updated REAL);
"""


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "synthetic # snapshot.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.executescript("""
            INSERT INTO sources (id, key, title, first_seen, last_seen, created)
                VALUES (1, 'source:example', 'Example source', 1600000000, 1600000900, 1600000005),
                       (2, 'source:second', 'Second source', 1600000100, 1600000200, 1600000105);
            INSERT INTO source_aliases VALUES ('https://example.test/alias', 1);
            INSERT INTO captures (id, capture_key, channel, source_id, at, text, created)
                VALUES (2, 'seed', 'fixture', 1, 1600000010, 'Amber quotation', 1600000050);
            INSERT INTO captures (id, capture_key, channel, declared)
                VALUES (12, 'reply', 'fixture', '{"reply_to":{"capture_id":2}}');
            INSERT INTO capture_sources VALUES (2, 1), (2, 2);
            INSERT INTO ideas (id, key, source_id, title) VALUES (3, 'idea:example', 1, 'Example idea');
            INSERT INTO proposals (id, key, source_id, idea_id, capability_key, state)
                VALUES (4, 'proposal:example', 1, 3, 'branch', 'aceptada');
            INSERT INTO deliveries (id, key, proposal_id, source_id, capability_key, verification, implementation)
                VALUES (5, 'delivery:example', 4, 1, 'branch', 'probada', 'integrada');
            INSERT INTO capabilities (id, key, parent_key, level, name, operation, since, seen)
                VALUES (6, 'root', NULL, 'app', 'Example root', 'disponible', 1600000000, 1600000010),
                       (7, 'branch', 'root', 'capability', 'Example branch', 'detenida', 1600000000, 1600000010);
            INSERT INTO capability_backing (capability_key, evidence) VALUES ('branch', '{"example":true}');
            INSERT INTO gaps (id, title, capability_key) VALUES (8, 'Example gap', 'missing-capability');
            INSERT INTO gap_flags (gap_id, status, capability_key) VALUES (8, 'possibly_stale', 'branch');
            INSERT INTO history (id, entity, entity_id, field, old, new, at, by)
                VALUES (9, 'proposals', 4, 'state', 'pendiente', 'aceptada', 1600000400, 'fixture'),
                       (19, 'sources', 99, 'correction', 'old', 'new', 1600000500, 'fixture');
            INSERT INTO imports VALUES (1, 'example', 'fixture.md', 'abc', 1600000400, '{"sources":1}');
            INSERT INTO suits (id, slug, name) VALUES (1, 'example', 'Example suit');
            INSERT INTO suit_evaluations (id, suit_id, eval_id, payload) VALUES (1, 1, 'example', '{}');
            INSERT INTO watches (id, question) VALUES (1, 'Example question?');
            INSERT INTO meta VALUES ('saved_filters', '{"example":{"kind":"example"}}'), ('cursor', '"private"');
        """)
    return path


def _open_edges(destination, from_uri):
    with sqlite3.connect(destination / "mopple.db") as db:
        return {rel for rel, in db.execute(
            "SELECT rel FROM edges WHERE from_uri = ? AND valid_to IS NULL", (from_uri,))}


def test_plan_and_dry_run_write_nothing(source, tmp_path):
    before = source.read_bytes()
    store = open_store(tmp_path / "destination")
    details = plan(source)
    assert len(details["source_rows"]) == 17
    assert details["source_rows"]["captures"] == 2
    assert details["excluded_meta_rows"] == 1
    assert details["documents"] == details["chunks"] == 1
    assert run(source, None)["status"] == "dry_run"
    report = run(source, store)
    assert report["status"] == "dry_run"
    assert report["differences"]["unresolved_links"] == {"gaps:capability": 1, "history:history-of": 1}
    assert report["reconcile"]["added"]["captures"] == 2
    assert report["reconcile"]["added"]["documents"] == 1
    assert report["changes"]["added"] == details["items"] + 1 + 1 + sum(
        count for category, count in report["reconcile"]["added"].items()
        if category.startswith("edges:") or category == "facts")
    assert report["acknowledged"] == {}
    assert store.get_item(RECEIPT_URI) is None
    assert source.read_bytes() == before


def test_first_load_carries_order_fields_and_replays_nothing(source, tmp_path):
    store = open_store(tmp_path / "destination")
    result = run(source, store, dry_run=False)
    assert result["status"] == "complete", result
    assert result["acknowledged"] == result["expected"]
    discovery = store.get_item("hoard://darwin/source/1")
    assert discovery["meta"]["legacy"]["key"] == "source:example"
    assert discovery["valid_from"] == "2020-09-13T12:26:40.000000+00:00"
    assert discovery["meta"]["first_seen"] == "2020-09-13T12:26:40.000000+00:00"
    assert discovery["meta"]["last_seen"] == "2020-09-13T12:41:40.000000+00:00"
    assert discovery["source"]["legacy_recorded_at"] == "2020-09-13T12:26:45.000000+00:00"
    capture = store.get_item("hoard://darwin/capture/2")
    assert capture["meta"]["source_ids"] == [1, 2]
    assert capture["meta"]["source_uris"] == ["hoard://darwin/source/1", "hoard://darwin/source/2"]
    assert store.get_item("hoard://darwin/capture/12")["meta"]["source_ids"] == []
    event = store.get_item("hoard://darwin/history/9")
    assert event["meta"]["legacy"]["new"] == "aceptada"
    assert store.get_item("hoard://darwin/entity/7")["meta"]["entity_type"] == "capability"

    proposal = "hoard://darwin/proposal/4"
    assert [(fact["attribute"], fact["value"]) for fact in store.facts(proposal)] == [
        ("darwin.state", "aceptada")
    ]
    assert {"captured-source", "primary-source", "transcript"} <= _open_edges(
        tmp_path / "destination", "hoard://darwin/capture/2")
    assert _open_edges(tmp_path / "destination", "hoard://darwin/capture/12") == {"reply-to"}
    assert any(hit["locator"] == "capture:text" for hit in store.recall("Amber", kinds=["document"]))

    replay = run(source, store, dry_run=False)
    assert replay["status"] == "complete", replay
    assert replay["acknowledged"] == replay["expected"] == {}
    assert set(replay["changes"]) == {"unchanged"}
    assert len(store.facts(proposal)) == 1
    with sqlite3.connect(tmp_path / "destination" / "mopple.db") as db:
        assert db.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 1


def test_later_snapshot_is_reconciled_not_a_conflict(source, tmp_path):
    destination = tmp_path / "destination"
    store = open_store(destination)
    assert run(source, store, dry_run=False)["status"] == "complete"
    with sqlite3.connect(source) as db:
        db.executescript("""
            UPDATE sources SET title = 'Changed source', last_seen = 1600009000 WHERE id = 1;
            UPDATE proposals SET state = 'rechazada' WHERE id = 4;
            DELETE FROM capture_sources WHERE capture_id = 2;
            DELETE FROM captures WHERE id = 2;
            DELETE FROM history WHERE id = 9;
            DELETE FROM capabilities WHERE id = 7;
            INSERT INTO ideas (id, key, source_id, title) VALUES (30, 'idea:new', 2, 'New idea');
        """)
    preview = run(source, store)
    assert preview["status"] == "dry_run" and preview["acknowledged"] == {}
    assert store.get_item("hoard://darwin/source/1")["title"] == "Example source"

    changed = run(source, store, dry_run=False)
    assert changed["status"] == "complete", changed
    assert changed["acknowledged"] == changed["expected"]
    assert changed["reconcile"]["changed"]["sources"] == 1
    assert changed["reconcile"]["added"]["ideas"] == 1
    assert changed["reconcile"]["removed"]["captures"] == 1
    assert changed["reconcile"]["removed"]["documents"] == 1
    discovery = store.get_item("hoard://darwin/source/1")
    assert discovery["title"] == "Changed source"
    assert discovery["valid_from"] == "2020-09-13T12:26:40.000000+00:00"
    assert discovery["meta"]["last_seen"] == "2020-09-13T14:56:40.000000+00:00"
    assert store.get_item("hoard://darwin/idea/30")["title"] == "New idea"
    assert store.get_item("hoard://darwin/capture/2") is None
    assert store.get_item("hoard://darwin/capture/2", include_silenced=True) is not None
    assert store.get_item("hoard://darwin/document/capture-2") is None
    assert store.get_item("hoard://darwin/history/9") is None
    assert _open_edges(destination, "hoard://darwin/capture/2") == set()
    assert [fact["value"] for fact in store.facts("hoard://darwin/proposal/4")] == ["rechazada"]
    assert store.facts("hoard://darwin/entity/7") == []
    with sqlite3.connect(destination / "mopple.db") as db:
        current = db.execute("""SELECT count(*) FROM facts WHERE entity_uri = 'hoard://darwin/entity/7'
                                AND state = 'ratified' AND recorded_to IS NULL AND valid_to IS NULL""").fetchone()[0]
    assert current == 0

    again = run(source, store, dry_run=False)
    assert again["status"] == "complete" and again["expected"] == {}, again

    with sqlite3.connect(source) as db:
        db.execute("INSERT INTO captures (id, capture_key, channel, source_id, at, text, created) "
                   "VALUES (2, 'seed', 'fixture', 1, 1600000010, 'Amber quotation', 1600000050)")
    back = run(source, store, dry_run=False)
    assert back["status"] == "complete", back
    assert back["reconcile"]["restored"] == {"captures": 1, "documents": 1}
    assert store.get_item("hoard://darwin/capture/2")["meta"]["source_ids"] == [1]
    assert store.get_item("hoard://darwin/document/capture-2") is not None
    assert "primary-source" in _open_edges(destination, "hoard://darwin/capture/2")


def test_resume_after_lost_document_reply(source, tmp_path, monkeypatch):
    store = open_store(tmp_path / "destination")
    add_document = store.add_document

    def missing_reply(**kwargs):
        add_document(**kwargs)
        raise TimeoutError("Do not echo this error or source information")

    monkeypatch.setattr(store, "add_document", missing_reply)
    interrupted = run(source, store, dry_run=False)
    assert interrupted["status"] == "partial"
    assert interrupted["error"] == "TimeoutError"
    assert interrupted["failed_stage"] == "add_document"
    assert "Do not echo" not in str(interrupted)
    monkeypatch.setattr(store, "add_document", add_document)

    result = run(source, store, dry_run=False)
    assert result["status"] == "complete", result
    assert result["acknowledged"] == result["expected"]
    assert "documents" not in result["expected"]
    assert run(source, store, dry_run=False)["expected"] == {}


def test_foreign_rows_under_the_app_are_left_alone(source, tmp_path):
    store = open_store(tmp_path / "destination")
    store.put_item("hoard://darwin/note/1", "note", "Not from the snapshot")
    store.put_item("hoard://darwin/source/1", "source", "Drifted copy")
    result = run(source, store, dry_run=False)
    assert result["status"] == "complete", result
    assert result["reconcile"]["changed"]["sources"] == 1
    assert store.get_item("hoard://darwin/source/1")["title"] == "Example source"
    assert store.get_item("hoard://darwin/note/1")["title"] == "Not from the snapshot"


def test_missing_source_does_not_create_database(tmp_path):
    absent = tmp_path / "absent.db"
    with pytest.raises(FileNotFoundError):
        plan(absent)
    assert not absent.exists()
