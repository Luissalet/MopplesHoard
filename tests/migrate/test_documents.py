import json
import sqlite3
from contextlib import closing

import pytest

from mopple_hoard.migrate.documents import plan, run
from mopple_hoard.store import open_store


KAFKA_SCHEMA = """
CREATE TABLE series (
 id TEXT PRIMARY KEY, kind TEXT NOT NULL DEFAULT '', issuer_key TEXT NOT NULL DEFAULT '',
 ref TEXT NOT NULL DEFAULT '', label TEXT NOT NULL DEFAULT '', created_ts REAL NOT NULL
);
CREATE TABLE documents (
 id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'other',
 issuer TEXT NOT NULL DEFAULT '', issuer_key TEXT NOT NULL DEFAULT '', ref TEXT NOT NULL DEFAULT '',
 amount REAL, currency TEXT NOT NULL DEFAULT '', issue_date TEXT NOT NULL DEFAULT '',
 period_from TEXT NOT NULL DEFAULT '', period_to TEXT NOT NULL DEFAULT '', item TEXT NOT NULL DEFAULT '',
 file_sha TEXT NOT NULL DEFAULT '', file_ext TEXT NOT NULL DEFAULT '', file_name TEXT NOT NULL DEFAULT '',
 mime TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL DEFAULT 0, pages INTEGER NOT NULL DEFAULT 0,
 ocr INTEGER NOT NULL DEFAULT 0, source TEXT NOT NULL DEFAULT 'upload',
 source_ref TEXT NOT NULL DEFAULT '', mail_subject TEXT NOT NULL DEFAULT '',
 mail_from TEXT NOT NULL DEFAULT '', received_ts REAL, state TEXT NOT NULL DEFAULT 'review',
 confidence INTEGER NOT NULL DEFAULT 0, series_id TEXT REFERENCES series(id) ON DELETE SET NULL,
 tags TEXT NOT NULL DEFAULT '[]', notes TEXT NOT NULL DEFAULT '', facts TEXT NOT NULL DEFAULT '{}',
 created_ts REAL NOT NULL, updated_ts REAL NOT NULL
);
CREATE TABLE pages (
 doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
 page INTEGER NOT NULL, text TEXT NOT NULL DEFAULT '', PRIMARY KEY(doc_id,page)
);
CREATE TABLE page_structure (
 doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE, page INTEGER NOT NULL,
 data TEXT NOT NULL DEFAULT '{}', created_ts REAL NOT NULL DEFAULT 0, PRIMARY KEY(doc_id,page)
);
CREATE VIRTUAL TABLE pages_fts USING fts5(title,issuer,text,doc_id UNINDEXED,page UNINDEXED);
"""
COASE_SCHEMA = """
CREATE TABLE records (
 kind TEXT NOT NULL, id TEXT PRIMARY KEY, case_id TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE INDEX records_case ON records(kind,case_id);
"""
CICERO_SCHEMA = """
CREATE TABLE decks (
 id TEXT PRIMARY KEY, title TEXT NOT NULL, brief TEXT NOT NULL DEFAULT '',
 audience TEXT NOT NULL DEFAULT '', tone TEXT NOT NULL DEFAULT '', language TEXT NOT NULL DEFAULT 'es',
 slide_count INTEGER NOT NULL DEFAULT 10, theme TEXT NOT NULL DEFAULT 'claro',
 status TEXT NOT NULL DEFAULT 'draft', outline TEXT NOT NULL DEFAULT '[]', model_used TEXT,
 created_ts REAL NOT NULL, updated_ts REAL NOT NULL, template TEXT
);
CREATE TABLE sources (
 id INTEGER PRIMARY KEY AUTOINCREMENT, deck_id TEXT NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
 title TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'text', chars INTEGER NOT NULL DEFAULT 0,
 text TEXT NOT NULL DEFAULT '', sha256 TEXT NOT NULL DEFAULT '', truncated INTEGER NOT NULL DEFAULT 0,
 created_ts REAL NOT NULL
);
CREATE INDEX sources_deck ON sources(deck_id);
"""
EPOCH = 1735689600.0


def _db(path, ddl):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(ddl)


@pytest.fixture
def kafka(tmp_path):
    path = tmp_path / "toy papers # intro.db"
    _db(path, KAFKA_SCHEMA)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO series(id,created_ts) VALUES('sequence-1',?)", (EPOCH,))
        db.execute("""
            INSERT INTO documents(id,title,kind,issue_date,period_to,file_sha,series_id,tags,facts,created_ts,updated_ts)
            VALUES('paper-1','Sample paper','invoice','2025-01-02','2025-01-31','demo-hash',
                   'sequence-1','["sample"]','{"field":7}',?,?)
        """, (EPOCH, EPOCH))
        db.executemany("INSERT INTO pages VALUES('paper-1',?,?)", [(2, "cobalt appendix"), (1, "")])
        db.execute("INSERT INTO page_structure VALUES('paper-1',2,?,?)",
                   (json.dumps({"markdown": "| invented cell |"}), EPOCH))
        db.execute("INSERT INTO pages_fts VALUES('stale','stale','wrong index','paper-1',4)")
    return path


@pytest.fixture
def coase(tmp_path):
    path = tmp_path / "toy dossiers.db"
    _db(path, COASE_SCHEMA)
    body = "sample passage " + "x" * 4000 + " ending"
    entries = [
        ("case", "example", {"name": "Sample dossier", "question": "Fictional research",
                             "created_at": "2025-01-05T00:00:00Z", "as_of": "2024-12-31"}),
        ("source", "capture", {"title": "Sample source", "text": body, "focus_text": "focussing",
                              "published": "2025-01-03", "retrieved_at": "2025-01-05T00:00:00Z",
                              "original_path": "private-location", "original_sha256": "demo-sha",
                              "url": "https://example.invalid/report", "excluded": False}),
        ("source", "withheld", {"title": "Sample hidden source", "text": "neverindexed",
                               "excluded": True}),
        ("report", "snapshot", {"title": "Native snapshot"}),
        ("job", "queued", {"status": "queued"}),
    ]
    with closing(sqlite3.connect(path)) as db, db:
        db.executemany("INSERT INTO records VALUES (?,?,?,?)", [
            (kind, identifier, "example", json.dumps({"id": identifier, **payload}))
            for kind, identifier, payload in entries
        ])
    return path


@pytest.fixture
def cicero(tmp_path):
    path = tmp_path / "toy slides.db"
    _db(path, CICERO_SCHEMA)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO decks(id,title,created_ts,updated_ts) VALUES('deck-1','Demo',?,?)",
                   (EPOCH, EPOCH))
        db.execute("""
            INSERT INTO sources(deck_id,title,kind,chars,text,sha256,truncated,created_ts)
            VALUES('deck-1','Sample citations','pdf',15,'tourmaline data','sample-digest',1,?)
        """, (EPOCH,))
    return path


@pytest.fixture
def store(tmp_path):
    return open_store(tmp_path / "destination")


def test_kafka_plan_dry_run_and_pages(kafka, store):
    original = kafka.read_bytes()
    expected = {"items": 1, "documents": 1, "dossiers": 0, "chunks": 2, "edges": 1}
    assert plan(kafka)["expected"] == expected
    assert run(kafka, None)["expected"] == expected
    assert run(kafka, store)["differences"] == {"items": {"missing": 1}, "edges": {"missing": 1}}
    uri = "hoard://kafka/document/paper-1"
    assert store.get_item(uri) is None

    actual = run(kafka, store, dry_run=False)
    assert actual["differences"]["items"] == {"missing": 1, "written": 1}
    item = store.get_item(uri)
    assert item["valid_from"].startswith("2025-01-02")
    assert item["recorded_from"] > item["valid_from"]
    assert item["source"]["metadata"]["facts"] == {"field": 7}
    assert item["source"]["metadata"]["page_structure"]["page:2"]["data"] == {
        "markdown": "| invented cell |"
    }
    assert store.recall("cobalt")[0]["locator"] == "page:2"
    assert store.recall("wrong index") == []
    assert store.around(uri)["edges"][0]["to_uri"] == "hoard://kafka/series/sequence-1"
    assert run(kafka, store, dry_run=False)["differences"] == {
        "items": {"unchanged": 1}, "edges": {"unchanged": 1}
    }
    assert store.get_item(uri)["recorded_from"] == item["recorded_from"]
    assert kafka.read_bytes() == original
    assert "cobalt" not in json.dumps(actual)


def test_coase_case_source_exclusion_and_scope(coase, store):
    result = run(coase, store, dry_run=False)
    assert result["expected"] == {"items": 2, "documents": 1, "dossiers": 1, "chunks": 3, "edges": 1}
    assert result["skipped"] == {"operational_records": 2, "excluded_sources": 1}
    scope = {"sphere": "personal", "project": "coase:example", "world": None}
    uri = "hoard://coase/source/capture"
    dossier = "hoard://coase/case/example"
    source = store.get_item(uri, scope=scope)
    assert source["source"]["metadata"]["original_sha256"] == "demo-sha"
    assert "original_path" not in source["source"]["metadata"]
    assert source["valid_from"].startswith("2025-01-03")
    assert store.get_item(dossier, scope=scope)["text"] == "Fictional research"
    assert store.around(uri, scope=scope)["edges"][0]["to_uri"] == dossier
    assert store.recall("focussing", scope=scope)[0]["locator"] == "focus:0-9"
    assert store.recall("focussing") == []
    assert store.get_item("hoard://coase/source/withheld", scope=scope) is None


def test_cicero_retries_after_edge_failure(cicero, store, monkeypatch):
    uri = "hoard://cicero/source/1"
    scope = {"sphere": "personal", "project": "cicero:deck-1", "world": None}

    def unavailable(*args, **kwargs):
        raise RuntimeError("Simulated interruption after writing the document")

    with monkeypatch.context() as patch:
        patch.setattr(store, "link", unavailable)
        with pytest.raises(RuntimeError, match="Simulated interruption"):
            run(cicero, store, dry_run=False)
    initial = store.get_item(uri, scope=scope)
    assert initial["source"]["metadata"]["truncated"] == 1
    assert run(cicero, store)["differences"] == {"items": {"unchanged": 1}, "edges": {"missing": 1}}
    assert run(cicero, store, dry_run=False)["differences"]["edges"]["acknowledged"] == 1
    assert store.get_item(uri, scope=scope) == initial
    assert store.around(uri, scope=scope)["edges"][0]["to_uri"] == "hoard://cicero/deck/deck-1"
    assert store.recall("tourmaline", scope=scope)[0]["uri"] == uri


def test_changed_reverted_and_silenced_document(kafka, store):
    uri = "hoard://kafka/document/paper-1"
    run(kafka, store, dry_run=False)
    original_title = store.get_item(uri)["title"]
    for title in ("Changed title", original_title):
        with closing(sqlite3.connect(kafka)) as db, db:
            db.execute("UPDATE documents SET title=?", (title,))
        assert run(kafka, store)["differences"]["items"] == {"changed": 1}
        assert store.get_item(uri)["title"] != title
        run(kafka, store, dry_run=False)
        assert store.get_item(uri)["title"] == title
    store.silence(uri)
    with closing(sqlite3.connect(kafka)) as db, db:
        db.execute("UPDATE documents SET title='Silenced revision'")
    run(kafka, store, dry_run=False)
    assert store.get_item(uri) is None
    assert store.get_item(uri, include_silenced=True)["title"] == "Silenced revision"
    assert store.recall("cobalt") == []


def test_foreign_target_conflict_is_reported(kafka, store):
    uri = "hoard://kafka/document/paper-1"
    store.put_item(uri, "document", "Existing item", by_app="mopple")
    result = run(kafka, store, dry_run=False)
    assert result["differences"] == {"items": {"conflicts": 1}, "edges": {"blocked": 1}}
    assert store.get_item(uri)["title"] == "Existing item"


def test_invalid_origin_reports_anomaly_before_writing(coase, store):
    with closing(sqlite3.connect(coase)) as db, db:
        db.execute("INSERT INTO records VALUES('source','bad','other','{')")
    result = run(coase, store, dry_run=False)
    assert result["anomalies"] == {"invalid_dossier_payloads": 1, "orphan_sources": 1}
    assert result["differences"] is None
    assert store.get_item("hoard://coase/case/example", scope={"project": "coase:example"}) is None


def test_unsupported_schema_and_missing_file(tmp_path):
    unrelated = tmp_path / "unrelated.db"
    _db(unrelated, "CREATE TABLE unrelated(id INTEGER PRIMARY KEY);")
    with pytest.raises(ValueError, match="supported document database"):
        plan(unrelated)
    missing = tmp_path / "missing.db"
    with pytest.raises(FileNotFoundError):
        plan(missing)
    assert not missing.exists()


def test_document_metadata_issuer_search_and_state_changes(kafka, coase, cicero, store):
    uri = "hoard://kafka/document/paper-1"
    with closing(sqlite3.connect(kafka)) as db, db:
        db.execute("UPDATE documents SET issuer='Quillmoor Utilities', state='ok'")
    run(kafka, store, dry_run=False)
    item = store.get_item(uri)
    assert item["meta"] == {"issuer": "Quillmoor Utilities", "state": "ok", "kind": "invoice", "year": 2025}
    assert item["text"] == "Quillmoor Utilities"
    assert uri in [hit["uri"] for hit in store.recall("Quillmoor")]
    assert run(kafka, store, dry_run=False)["differences"]["items"] == {"unchanged": 1}

    for state in ("archived", "ok"):
        with closing(sqlite3.connect(kafka)) as db, db:
            db.execute("UPDATE documents SET state=?", (state,))
        assert run(kafka, store, dry_run=False)["differences"]["items"] == {"changed": 1, "written": 1}
        assert store.get_item(uri)["meta"]["state"] == state
        assert store.recall("cobalt")[0]["locator"] == "page:2"

    run(coase, store, dry_run=False)
    scope = {"sphere": "personal", "project": "coase:example", "world": None}
    assert store.get_item("hoard://coase/case/example", scope=scope)["meta"] == {
        "issuer": None, "state": None, "kind": "case", "year": 2025}
    assert store.get_item("hoard://coase/source/capture", scope=scope)["meta"]["year"] == 2025
    run(cicero, store, dry_run=False)
    scope = {"sphere": "personal", "project": "cicero:deck-1", "world": None}
    assert store.get_item("hoard://cicero/source/1", scope=scope)["meta"] == {
        "issuer": None, "state": None, "kind": "pdf", "year": 2025}
