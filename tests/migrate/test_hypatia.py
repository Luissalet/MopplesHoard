"""Migration contract checks against synthetic source rows and the SQLite Store."""

import json
import sqlite3
from contextlib import closing

import pytest

from mopple_hoard.migrate.hypatia import plan, run
from mopple_hoard.store import open_store

SCHEMA = """
CREATE TABLE sources(
  id TEXT PRIMARY KEY, subject_id TEXT NOT NULL, origin TEXT NOT NULL, path TEXT NOT NULL,
  filename TEXT NOT NULL, title TEXT, kind TEXT, pages INTEGER, bytes INTEGER, sha256 TEXT,
  status TEXT NOT NULL DEFAULT 'pending', error TEXT, added_at TEXT, indexed_at TEXT,
  index_version INTEGER);
CREATE INDEX sources_subject ON sources(subject_id);
CREATE INDEX sources_sha ON sources(subject_id, sha256);
CREATE TABLE source_exclusions(
  subject_id TEXT NOT NULL, path TEXT NOT NULL, excluded_at TEXT, PRIMARY KEY(subject_id, path));
CREATE TABLE chunks(
  id INTEGER PRIMARY KEY, source_id TEXT NOT NULL, ord INTEGER NOT NULL, page INTEGER,
  heading TEXT, text TEXT NOT NULL);
CREATE INDEX chunks_source ON chunks(source_id, ord);
CREATE VIRTUAL TABLE chunks_fts USING fts5(text, heading, tokenize='unicode61 remove_diacritics 2');
CREATE TABLE chunk_vecs(chunk_id INTEGER PRIMARY KEY, model TEXT, dim INTEGER, vec BLOB);
CREATE TABLE studio_items(
  id TEXT PRIMARY KEY, subject_id TEXT NOT NULL, kind TEXT NOT NULL, title TEXT, scope TEXT,
  status TEXT NOT NULL, content TEXT, data TEXT, audio_path TEXT, citations TEXT, model TEXT,
  error TEXT, note TEXT, created_at TEXT, finished_at TEXT);
CREATE INDEX studio_subject ON studio_items(subject_id, created_at);
CREATE TABLE chats(
  id TEXT PRIMARY KEY, subject_id TEXT NOT NULL, mode TEXT NOT NULL, title TEXT, topic_id TEXT,
  state TEXT, created_at TEXT, updated_at TEXT);
CREATE INDEX chats_subject ON chats(subject_id, updated_at);
CREATE TABLE chat_messages(
  id INTEGER PRIMARY KEY, chat_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT,
  citations TEXT, meta TEXT, created_at TEXT);
CREATE INDEX chat_messages_chat ON chat_messages(chat_id, id);
CREATE TABLE records(
  kind TEXT NOT NULL, id TEXT NOT NULL, subject_id TEXT, content_hash TEXT,
  updated_at TEXT, rev INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY(kind, id));
CREATE TABLE reviews(id INTEGER PRIMARY KEY, question_id TEXT, grade TEXT, result TEXT, at TEXT, via TEXT);
"""

DOC = "hoard://hypatia/document/src_demo"
PENDING = "hoard://hypatia/document/src_pending"
MESSAGE = "hoard://hypatia/citation/message%3A1"
STUDIO = "hoard://hypatia/citation/studio%3Ast_demo"
SCOPE = {"sphere": "personal", "project": "hypatia:sub_demo", "world": None}
CITATION = {"n": 1, "sourceId": "src_demo", "filename": "demo.pdf", "title": "Orbital atlas",
            "page": 7, "snippet": "Elliptic trajectories"}
EXPECTED = {"documents": 2, "chunks": 2, "silences": 1,
            "citation_items": 2, "citations": 4, "edges": 2}


@pytest.fixture
def source(tmp_path):
    source = tmp_path / "toy # study.db"
    with closing(sqlite3.connect(source)) as db, db:
        db.executescript(SCHEMA)
        db.executescript("""
            INSERT INTO sources VALUES (
              'src_demo', 'sub_demo', 'path', 'example/demo.pdf', 'demo.pdf', 'Orbital atlas',
              'pdf', 9, 100, 'invented-digest', 'indexed', NULL, '2024-01-02T03:04:05Z',
              '2024-01-03T03:04:05Z', 2);
            INSERT INTO sources(id, subject_id, origin, path, filename)
              VALUES ('src_pending', 'sub_demo', 'repo', 'example/pending.txt', 'pending.txt');
            INSERT INTO chunks VALUES (42, 'src_demo', 1, NULL, NULL, 'Inclination and nodes');
            INSERT INTO chunks VALUES (31, 'src_demo', 0, 7, 'Flight paths', 'Elliptic trajectories');
            INSERT INTO chunks_fts(rowid, text, heading) SELECT id, text, heading FROM chunks;
            INSERT INTO chunk_vecs VALUES (31, 'toy-legacy', 1, X'0000803F');
            INSERT INTO source_exclusions VALUES ('sub_demo', 'example/excluded.md', NULL);
            INSERT INTO chats(id, subject_id, mode) VALUES ('chat_demo', 'sub_demo', 'sources');
            INSERT INTO records(kind, id, subject_id, rev, data)
              VALUES ('question', 'question_demo', 'sub_demo', 1, '{"prompt":"BANK_SENTINEL"}');
            INSERT INTO reviews(question_id, grade) VALUES ('question_demo', 'good');
        """)
        db.execute("""
            INSERT INTO chat_messages(chat_id, role, content, created_at, citations)
            VALUES ('chat_demo', 'assistant', 'CHAT_SENTINEL', '2024-02-01', ?)
        """, (json.dumps([CITATION, {**CITATION, "n": 2}, {**CITATION, "n": 3, "sourceId": "removed"}]),))
        db.execute("""
            INSERT INTO studio_items(id, subject_id, kind, status, content, citations)
            VALUES ('st_demo', 'sub_demo', 'faq', 'done', 'STUDIO_SENTINEL', ?)
        """, (json.dumps([CITATION]),))
    return source


class ToyEmbedder:
    def embed_texts(self, texts, *, kind):
        assert kind == "document"
        return {"ok": True, "model": "toy-current", "dim": 2, "vectors": [[1, 0] for _ in texts]}

    def embed_query(self, text):
        return {"ok": True, "model": "toy-current", "dim": 2, "vector": [1, 0]}


def test_plan_and_default_run_are_read_only(source):
    before = source.read_bytes()
    proposed = plan(source)
    assert proposed["expected"] == EXPECTED
    assert proposed["source"]["chunk_vecs"] == 1
    assert proposed["source"]["records"] == 1
    assert proposed["source_differences"]["unresolved_citations"] == 1
    assert run(source, object()) == {"dry_run": True, **proposed}
    assert source.read_bytes() == before
    missing = source.with_name("missing.db")
    with pytest.raises(sqlite3.OperationalError):
        plan(missing)
    assert not missing.exists()


def test_import_and_scoped_recall_with_real_store(source, tmp_path):
    before = source.read_bytes()
    store = open_store(tmp_path / "destination", embedder=ToyEmbedder())
    first = run(source, store, dry_run=False)
    assert first["ok"] and first["acknowledged"] == EXPECTED
    assert not any(first["differences"].values())
    item = store.get_item(DOC, scope=SCOPE)
    assert item["valid_from"].startswith("2024-01-02T03:04:05")
    assert item["recorded_from"] > item["valid_from"]
    assert item["source"]["indexed_at"] == "2024-01-03T03:04:05Z"
    assert item["source"]["headings"] == {"ord:0/chunk:31/page:7": "Flight paths"}
    assert store.get_item(DOC) is None
    assert store.get_item(PENDING, scope=SCOPE) is None
    assert store.get_item(PENDING, scope=SCOPE, include_silenced=True)["source"]["status"] == "pending"
    hits = store.recall("Elliptic", scope=SCOPE, kinds=["document"], source_app="hypatia")
    assert hits[0]["uri"] == DOC and hits[0]["locator"] == "ord:0/chunk:31/page:7"
    citations = store.get_item(MESSAGE, scope=SCOPE)["meta"]["references"]
    assert citations[0] == {"citation": CITATION, "document_uri": DOC}
    assert citations[2]["document_uri"] is None
    assert store.get_item(STUDIO, scope=SCOPE)["meta"]["references"] == citations[:1]
    assert [edge["to_uri"] for edge in store.around(MESSAGE, scope=SCOPE)["edges"]] == [DOC]
    assert run(source, open_store(tmp_path / "destination"), dry_run=False) == first
    with closing(sqlite3.connect(tmp_path / "destination" / "mopple.db")) as db:
        assert db.execute("SELECT ordinal, text FROM chunks ORDER BY ordinal").fetchall() == [
            (0, "Elliptic trajectories"), (1, "Inclination and nodes")
        ]
        assert db.execute("SELECT DISTINCT model, dim FROM chunk_vecs").fetchall() == [("toy-current", 2)]
        assert db.execute("SELECT count(*) FROM edges").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM items").fetchone()[0] == 4
        assert not any(sentinel in "\n".join(db.iterdump()) for sentinel in
                       ("BANK_SENTINEL", "CHAT_SENTINEL", "STUDIO_SENTINEL", "example/excluded.md"))
    assert source.read_bytes() == before


def test_resume_after_lost_link_response(source, tmp_path, monkeypatch):
    destination = tmp_path / "destination"
    store = open_store(destination)
    link = store.link

    def lost_response(*args, **kwargs):
        link(*args, **kwargs)
        raise TimeoutError("synthetic private path")

    monkeypatch.setattr(store, "link", lost_response)
    partial = run(source, store, dry_run=False)
    assert not partial["ok"]
    assert partial["error"] == {"operation": "link", "type": "TimeoutError"}
    assert partial["acknowledged"]["documents"] == 2
    assert partial["differences"]["edges"] == 2
    assert "synthetic private path" not in repr(partial)
    resumed = run(source, open_store(destination), dry_run=False)
    assert resumed["ok"] and resumed["acknowledged"] == EXPECTED
    assert len(open_store(destination).around(MESSAGE, scope=SCOPE)["edges"]) == 1


def test_a_changed_snapshot_brings_the_store_up_to_date(source, tmp_path):
    store = open_store(tmp_path / "destination")
    assert run(source, store, dry_run=False)["ok"]
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("UPDATE chunks SET text = 'Changed revision' WHERE id = 31")
    report = run(source, store, dry_run=False)
    assert report["ok"] and report["acknowledged"]["documents"] == 2
    assert store.recall("Elliptic", scope=SCOPE, kinds=["document"]) == []
    assert store.recall("Changed", scope=SCOPE)[0]["uri"] == DOC
    recorded = store.get_item(DOC, scope=SCOPE)["recorded_from"]
    assert run(source, store, dry_run=False)["ok"]
    assert store.get_item(DOC, scope=SCOPE)["recorded_from"] == recorded     # nothing is written twice


def test_visibility_follows_the_source_and_removed_sources_are_hidden(source, tmp_path):
    store = open_store(tmp_path / "destination")
    assert run(source, store, dry_run=False)["ok"]
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("UPDATE sources SET status = 'indexed' WHERE id = 'src_pending'")
        db.execute("UPDATE sources SET status = 'error' WHERE id = 'src_demo'")
    assert run(source, store, dry_run=False)["ok"]
    assert store.get_item(DOC, scope=SCOPE) is None
    assert store.get_item(PENDING, scope=SCOPE)["source"]["status"] == "indexed"
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("DELETE FROM sources WHERE id = 'src_pending'")
    assert run(source, store, dry_run=False)["acknowledged"]["removed"] == 1
    assert store.get_item(PENDING, scope=SCOPE) is None


def test_preflight_reports_bad_citations_and_orphans(source, tmp_path):
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("UPDATE studio_items SET citations = 'x'")
        db.execute("UPDATE chat_messages SET citations = '[42]'")
        db.execute("INSERT INTO chunks VALUES (50, 'lost', 0, NULL, NULL, 'orphan')")
    store = open_store(tmp_path / "destination")
    report = run(source, store, dry_run=False)
    assert report["source_differences"]["malformed_citation_arrays"] == 1
    assert report["source_differences"]["invalid_citations"] == 1
    assert report["source_differences"]["orphan_chunks"] == 1
    assert report["error"] == {"operation": "preflight", "type": "SourceIntegrityError"}
    assert store.get_item(DOC, scope=SCOPE) is None


def test_legacy_sources_without_index_version_or_citation_tables(tmp_path):
    source = tmp_path / "legacy.db"
    with closing(sqlite3.connect(source)) as db, db:
        db.executescript(SCHEMA)
        db.executescript("""
            ALTER TABLE sources DROP COLUMN index_version;
            DROP TABLE chats;
            DROP TABLE chat_messages;
            DROP TABLE studio_items;
            INSERT INTO sources(id, subject_id, origin, path, filename, status)
              VALUES ('src_demo', 'sub_demo', 'path', 'example/demo.md', 'demo.md', 'indexed');
        """)
    store = open_store(tmp_path / "destination")
    report = run(source, store, dry_run=False)
    assert report["ok"] and report["acknowledged"]["citation_items"] == 0
    assert store.get_item(DOC, scope=SCOPE)["source"]["index_version"] is None
