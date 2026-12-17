"""Exercise the migration contract with disposable, legacy-shaped databases."""

import sqlite3

import pytest

from mopple_hoard.migrate.writer_library import plan, run

_LIBRARY_DDL = """
PRAGMA foreign_keys=ON;
CREATE TABLE collections (
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
 include TEXT NOT NULL DEFAULT '', exclude TEXT NOT NULL DEFAULT '',
 enabled INTEGER NOT NULL DEFAULT 1, watch INTEGER NOT NULL DEFAULT 0,
 code INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, last_indexed_at REAL
);
CREATE TABLE documents (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
 rel_path TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL,
 size INTEGER NOT NULL DEFAULT 0, mtime REAL NOT NULL DEFAULT 0, hash TEXT NOT NULL DEFAULT '',
 pages INTEGER NOT NULL DEFAULT 0, units INTEGER NOT NULL DEFAULT 0, chunks INTEGER NOT NULL DEFAULT 0,
 chars INTEGER NOT NULL DEFAULT 0, needs_ocr INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'ok',
 error TEXT, indexed_at REAL, UNIQUE(collection_id, rel_path)
);
CREATE TABLE units (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
 ordinal INTEGER NOT NULL, kind TEXT NOT NULL, number INTEGER NOT NULL,
 title TEXT NOT NULL DEFAULT '', line_start INTEGER, text TEXT NOT NULL
);
CREATE TABLE chunks (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
 unit_id INTEGER NOT NULL REFERENCES units(id) ON DELETE CASCADE,
 ordinal INTEGER NOT NULL, page INTEGER, section TEXT NOT NULL DEFAULT '', line INTEGER,
 char_start INTEGER NOT NULL, char_end INTEGER NOT NULL, text TEXT NOT NULL
);
CREATE VIRTUAL TABLE chunks_fts USING fts5(
 text, section, content='chunks', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TABLE embeddings (
 chunk_id INTEGER PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
 model TEXT NOT NULL, dim INTEGER NOT NULL, vector BLOB NOT NULL
);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
_LATEST = """
ALTER TABLE documents ADD COLUMN index_version INTEGER NOT NULL DEFAULT 0;
ALTER TABLE collections ADD COLUMN kind TEXT NOT NULL DEFAULT 'folder';
ALTER TABLE collections ADD COLUMN config TEXT NOT NULL DEFAULT '{}';
ALTER TABLE collections ADD COLUMN sync_status TEXT NOT NULL DEFAULT '{}';
ALTER TABLE documents ADD COLUMN meta TEXT NOT NULL DEFAULT '{}';
CREATE TABLE chunk_questions (
 id INTEGER PRIMARY KEY AUTOINCREMENT, chunk_id INTEGER NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
 question TEXT NOT NULL
);
CREATE VIRTUAL TABLE questions_fts USING fts5(
 question, content='chunk_questions', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TABLE question_embeddings (
 question_id INTEGER PRIMARY KEY REFERENCES chunk_questions(id) ON DELETE CASCADE,
 model TEXT NOT NULL, dim INTEGER NOT NULL, vector BLOB NOT NULL
);
CREATE TABLE chunk_question_state (
 chunk_id INTEGER PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
 state TEXT NOT NULL, model TEXT NOT NULL DEFAULT '', generated_at REAL NOT NULL
);
"""
_WORLDS = """
CREATE TABLE worlds (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, genre TEXT NOT NULL DEFAULT '',
 tone TEXT NOT NULL DEFAULT '', premise TEXT NOT NULL DEFAULT '', rules_text TEXT NOT NULL DEFAULT '',
 ruleset TEXT NOT NULL DEFAULT '', content_lines TEXT NOT NULL DEFAULT '', content_veils TEXT NOT NULL DEFAULT '',
 calendar_json TEXT NOT NULL DEFAULT '{}', style_notes TEXT NOT NULL DEFAULT '', language TEXT NOT NULL DEFAULT 'es',
 current_session_id TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
INSERT INTO worlds (id, name, genre, rules_text, created_at, updated_at)
 VALUES ('atlas/2', 'Glass Archipelago', 'fantasy', 'Private rule', 1704067200, 1704153600);
"""


def _create_library(path, latest=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.executescript(_LIBRARY_DDL)
        db.executescript("""
            INSERT INTO collections (name, path, created_at) VALUES ('Sample', '/invented', 1704067200);
            INSERT INTO documents (collection_id, rel_path, title, kind, units, chunks, pages)
                VALUES (1, 'map.pdf', 'An imaginary map', 'pdf', 2, 1, 2);
            INSERT INTO units (document_id, ordinal, kind, number, title, text)
                VALUES (1, 1, 'page', 1, '', '  Exact page text.  '), (1, 2, 'page', 2, '', '');
            INSERT INTO chunks (document_id, unit_id, ordinal, page, char_start, char_end, text)
                VALUES (1, 1, 0, 1, 2, 18, 'Exact page text.');
        """)
        if latest:
            db.executescript(_LATEST)
            db.executescript("""
                INSERT INTO collections (name, path, created_at, kind, config)
                    VALUES ('Pages', 'links:hub', 1704067200, 'links', '{"token":"toy-secret"}'),
                           ('Chats', 'faustus:loopback', 1704067200, 'faustus', '{}');
                INSERT INTO documents (collection_id, rel_path, title, kind, units, chunks, meta)
                    VALUES (2, 'sample-page', 'A saved page', 'link', 1, 1,
                            '{"link_id":"sample-page","url":"https://example.test","site":"example.test"}'),
                           (3, 'sample-chat', 'A chat', 'chat', 0, 0, '{}');
                INSERT INTO units (document_id, ordinal, kind, number, title, text)
                    VALUES (2, 1, 'section', 1, 'Lead', 'Web passage');
                INSERT INTO chunks (document_id, unit_id, ordinal, section, char_start, char_end, text)
                    VALUES (2, 3, 0, 'Lead', 0, 11, 'Web passage');
                INSERT INTO embeddings VALUES (1, 'toy', 1, X'0000803F');
                INSERT INTO chunk_questions (chunk_id, question) VALUES (1, 'Where is the map?');
                INSERT INTO settings VALUES ('question_keys.api_key', 'toy-secret');
            """)


@pytest.fixture
def profile(tmp_path):
    root = tmp_path / "source #1"
    library = root / "publishing/data/library/borges-hoard.db"
    _create_library(library)
    fiction = root / "fiction/data/scheherazade.db"
    fiction.parent.mkdir(parents=True)
    with sqlite3.connect(fiction) as db:
        db.executescript(_WORLDS)
    return root, library, fiction


class ContractStore:
    """Capture writes and emulate the documented stable receipts."""

    def __init__(self):
        self.items = {}
        self.documents = {}
        self.memberships = set()
        self.receipts = {}
        self.interrupt_link = False

    def get_item(self, uri, *, scope, include_silenced):
        assert include_silenced
        item = self.items.get(uri)
        return item if item and item["scope"] == scope else None

    def put_item(self, uri, kind, title, text="", *, scope, source, by_app, idempotency_key, valid_from=None):
        if idempotency_key in self.receipts:
            return self.receipts[idempotency_key]
        result = self.items[uri] = dict(uri=uri, kind=kind, title=title, text=text, scope=scope,
                                        source=source, by_app=by_app, valid_from=valid_from)
        self.receipts[idempotency_key] = result
        return result

    def add_document(self, uri, title, origin, chunks, scope=None, *, by_app, idempotency_key):
        if idempotency_key in self.receipts:
            return self.receipts[idempotency_key]
        self.items[uri] = dict(uri=uri, title=title, scope=scope, source=origin, by_app=by_app)
        result = self.documents[uri] = dict(origin=origin, chunks=chunks, chunk_count=len(chunks))
        self.receipts[idempotency_key] = result
        return result

    def link(self, from_uri, to_uri, rel, *, scope, by_app, source, idempotency_key):
        if self.interrupt_link:
            raise OSError("Synthetic interruption after document commit")
        assert self.items[from_uri]["scope"] == self.items[to_uri]["scope"] == scope
        self.memberships.add((from_uri, to_uri, rel))
        self.receipts[idempotency_key] = {}
        return {}


def test_plan_and_default_dry_run_do_not_touch_store_or_return_content(profile):
    root, _, _ = profile
    expected = plan(root)
    assert expected["planned"] == dict(collections=2, documents=2, units=3, chunks=2,
                                      world_references=1, memberships=2)
    assert expected["excluded_chats"]["documents"] == 1
    assert expected["regenerated_or_retained"]["embeddings"] == 1
    assert not any(expected["source_differences"].values())
    result = run(root, object())
    assert result["dry_run"] and result["remaining"] == expected["planned"]
    assert "imaginary" not in repr(result)
    assert "toy-secret" not in repr(result)


def test_import_preserves_exact_units_locations_and_provenance(profile):
    root, library, fiction = profile
    before = library.read_bytes(), fiction.read_bytes()
    store = ContractStore()
    result = run(root, store, dry_run=False)
    assert result["confirmed"] == result["planned"]
    assert result["written"] == dict(collections=2, documents=2, world_references=1)
    assert before == (library.read_bytes(), fiction.read_bytes())
    pdf = store.documents["hoard://borges/document/1"]
    assert pdf["chunks"] == [{"locator": "unit/1/chunk/0", "text": "Exact page text."}]
    assert [unit["text"] for unit in pdf["origin"]["units"]] == ["  Exact page text.  ", ""]
    assert pdf["origin"]["locators"]["unit/1/chunk/0"]["page"] == 1
    assert pdf["origin"]["locators"]["unit/1/chunk/0"]["id"] == 1
    saved = store.documents["hoard://borges/document/2"]
    assert saved["origin"]["canonical_ref"] == "hoard://links/page/sample-page"
    assert saved["origin"]["url"] == "https://example.test"
    world = store.items["hoard://scheherazade/world/atlas%2F2"]
    assert world["scope"] == dict(sphere="personal", project=None, world=world["uri"])
    assert world["valid_from"] == "2024-01-01T00:00:00+00:00"
    assert len(store.items) == 5 and len(store.memberships) == 2
    assert "Private rule" not in repr(store.items)
    assert "toy-secret" not in repr(store.items)


def test_resume_partial_writes_and_repeat_the_frozen_snapshot(profile):
    root, _, _ = profile
    store = ContractStore()
    store.interrupt_link = True
    with pytest.raises(OSError):
        run(root, store, dry_run=False)
    assert len(store.documents) == 1 and not store.memberships
    store.interrupt_link = False
    result = run(root, store, dry_run=False)
    assert result["replayed"] == dict(collections=1, documents=1, world_references=0)
    assert not any(result["remaining"].values())
    receipts = store.receipts.copy()
    result = run(root, store, dry_run=False)
    assert result["replayed"] == dict(collections=2, documents=2, world_references=1)
    assert not any(result["written"].values())
    assert receipts == store.receipts


def test_reports_source_drift_and_destination_conflicts(profile):
    root, library, _ = profile
    store = ContractStore()
    run(root, store, dry_run=False)
    with sqlite3.connect(library) as db:
        db.execute("UPDATE chunks SET text='New text' WHERE id=1")
    changed = run(root, store, dry_run=False)
    assert changed["conflicts"]["documents"] == 1
    assert changed["remaining"]["chunks"] == 1
    assert store.documents["hoard://borges/document/1"]["chunks"][0]["text"] == "Exact page text."
    with sqlite3.connect(library) as db:
        db.execute("UPDATE chunks SET unit_id=3 WHERE id=1")
    broken = run(root, object(), dry_run=False)
    assert broken["source_differences"]["invalid_chunk_unit"] == 1
    assert broken["remaining"] == broken["planned"]


def test_legacy_folder_snapshot_and_missing_database(tmp_path):
    library = tmp_path / "borges-hoard.db"
    with pytest.raises(FileNotFoundError):
        plan(library)
    assert not library.exists()
    _create_library(library, latest=False)
    store = ContractStore()
    result = run(library, store, dry_run=False)
    assert result["planned"]["documents"] == 1 and not any(result["remaining"].values())
    assert not result["world_indexes"]
    assert store.documents["hoard://borges/document/1"]["origin"]["metadata"] == {}


def test_desktop_export_has_distinct_project_world_scope(profile):
    root, _, _ = profile
    with sqlite3.connect(root / "writer-world-index.db") as db:
        db.execute("CREATE TABLE worlds (id TEXT PRIMARY KEY, name TEXT, genre TEXT, created_at REAL, updated_at REAL)")
        db.execute("INSERT INTO worlds VALUES ('desktop', 'Paper Planet', '', 1704067200, 1704153600)")
    store = ContractStore()
    report = run(root, store, dry_run=False)
    assert report["world_indexes"] == {"scheherazade": 1, "writer": 1}
    assert report["confirmed"]["world_references"] == 2
    world = store.items["hoard://writer/project/desktop"]
    assert world["scope"]["world"] == world["uri"]
    assert world["by_app"] == "writer"


def test_library_search_through_agent_with_filters_and_snapshot(profile, tmp_path):
    import hashlib
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from mopple_hoard.store import open_store
    from mopple_hoard.tools import install_agent_routes

    root, library, _ = profile
    with sqlite3.connect(library) as db:
        db.execute("""UPDATE documents SET meta='{"date":"2026-03-20"}' WHERE kind='link'""")
    store = open_store(tmp_path / "store")
    run(root, store, dry_run=False)
    app = FastAPI()
    install_agent_routes(app, data_dir=tmp_path, store=store)
    client = TestClient(app)

    def call(query="page", **args):
        return client.post("/api/agent/mopple_library_search", json={"query": query, **args}).json()

    digest = hashlib.sha256(b"1:1::1\n2:2::1").hexdigest()
    result = call(expected_digest=digest)
    assert result["ready"] and result["mode"] == "bm25" and not result["dense_available"]
    assert result["hits"] == [{"document_id": 1, "chunk_id": 1, "score": pytest.approx(0, abs=.01),
                               "text_hash": hashlib.sha256(b"Exact page text.").hexdigest()}]
    assert not call(expected_digest="f" * 64)["ready"]
    assert call(collection_id=2)["hits"] == []
    assert call("Web", source="links", until="2026-03-19")["hits"] == []
    assert call("Web", since="2026-03-20")["hits"][0]["document_id"] == 2
    assert call("Web", source="folder")["hits"] == []
    assert client.post("/api/agent/mopple_library_search", json={"query": "q", "source": "faustus"}).status_code == 422
    store.silence("hoard://borges/document/1")
    assert call(expected_digest=digest)["excluded_document_ids"] == [1]
    assert "excluded_document_ids" not in call() and not call()["hits"]


def test_library_dense_and_hybrid_keep_original_chunk_ids(profile, tmp_path):
    from mopple_hoard.store import open_store
    from mopple_hoard.store._writer_library import search

    class Vectors:
        def embed_texts(self, texts, **kwargs):
            return dict(ok=True, model="toy", dim=2, vectors=[[1., 0.] if "Web" in t else [0., 1.] for t in texts])

        def embed_query(self, query):
            return dict(ok=True, model="toy", dim=2, vector=[1., 0.])

    store = open_store(tmp_path / "store", embedder=Vectors())
    run(profile[0], store, dry_run=False)
    for mode in ("dense", "hybrid"):
        answer = search(store, query="unrelated", mode=mode)
        assert answer["dense_available"] and answer["mode"] == mode
        assert [(hit["document_id"], hit["chunk_id"]) for hit in answer["hits"]] == [(2, 2)]
    assert not search(store, query="unrelated", mode="bm25")["hits"]
    assert not search(store, query="unrelated", collection_id=1)["hits"]


def test_live_library_refresh_updates_reverts_retires_and_restores(profile, tmp_path):
    from mopple_hoard.store import open_store
    from mopple_hoard.store._writer_library import search

    root, library, _ = profile
    store = open_store(tmp_path / "store")
    run(root, store, dry_run=False)
    assert run(root, store, dry_run=False, sync=True)["replayed"]["documents"] == 2
    for text in ("Revision two", "Exact page text."):
        with sqlite3.connect(library) as db:
            db.execute("UPDATE chunks SET text=? WHERE id=1", (text,))
            db.execute("UPDATE units SET text=? WHERE id=1", (text,))
        result = run(root, store, dry_run=False, sync=True)
        assert result["complete"] and result["written"]["documents"] == 1
        assert search(store, query=text, mode="bm25")["hits"][0]["chunk_id"] == 1
    assert not search(store, query="Revision")["hits"]
    store.silence("hoard://borges/document/2")
    with sqlite3.connect(library) as db:
        db.execute("UPDATE collections SET kind='faustus' WHERE id=1")
    result = run(root, store, dry_run=False, sync=True)
    assert result["retired"] == 2
    assert store.get_item("hoard://borges/document/1") is None
    assert not search(store, query="page")["hits"]
    with sqlite3.connect(library) as db:
        db.execute("UPDATE collections SET kind='folder' WHERE id=1")
    assert run(root, store, dry_run=False, sync=True)["complete"]
    assert search(store, query="page")["hits"][0]["chunk_id"] == 1
    assert store.get_item("hoard://borges/document/2") is None
    assert store.get_item("hoard://borges/document/2", include_silenced=True)


def test_refresh_does_not_replace_an_unmanaged_item_or_retire_on_conflict(profile, tmp_path):
    from mopple_hoard.store import open_store

    root, library, _ = profile
    store = open_store(tmp_path / "store")
    store.put_item("hoard://borges/document/1", "note", "Other")
    run(root, store, dry_run=False, sync=True)
    with sqlite3.connect(library) as db:
        db.execute("UPDATE collections SET kind='faustus' WHERE id=2")
    result = run(root, store, dry_run=False, sync=True)
    assert not result["complete"] and result["conflicts"]["documents"] == 1
    assert store.get_item("hoard://borges/document/1")["title"] == "Other"
    assert store.get_item("hoard://borges/document/2")


def test_sync_recovers_missing_membership_and_reports_world_conflicts(profile, tmp_path, monkeypatch):
    from mopple_hoard.store import open_store

    root, _, _ = profile
    store = open_store(tmp_path / "store")
    with monkeypatch.context() as patch:
        def interrupted(*args, **kwargs):
            raise RuntimeError("interrupted")

        patch.setattr(store, "link", interrupted)
        with pytest.raises(RuntimeError, match="interrupted"):
            run(root, store, dry_run=False, sync=True)
    assert run(root, store, dry_run=False, sync=True)["complete"]
    with store._transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM edges WHERE rel='in_collection' AND valid_to IS NULL").fetchone()[0] == 2
    store.put_item("hoard://scheherazade/world/atlas%2F2", "world", "changed",
                   scope={"sphere": "personal", "world": "hoard://scheherazade/world/atlas%2F2"})
    assert not run(root, store, dry_run=False, sync=True)["complete"]


def test_scheduled_refresh_tracks_writer_db_and_wal(profile, tmp_path):
    import json
    from mopple_hoard.migrate import refresh

    _, library, _ = profile
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / refresh.PLAN_FILE).write_text(json.dumps({"sources": [
        {"name": "library", "source": "writer-library", "files": [{"from": str(library)}]}
    ]}))
    first = refresh.refresh(dest)
    assert first["ok"] and first["ran"] == ["library"]
    assert not refresh.status(dest)["sources"][0]["due"]
    with sqlite3.connect(library) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("UPDATE documents SET title='Updated' WHERE id=2")
        db.commit()
        assert refresh.status(dest)["sources"][0]["due"]
        assert refresh.refresh(dest)["ran"] == ["library"]
    from mopple_hoard.store import open_store
    assert open_store(dest).get_item("hoard://borges/document/2")["title"] == "Updated"
