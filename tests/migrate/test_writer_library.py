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
