from copy import deepcopy
from hashlib import sha256
import json
import sqlite3

import pytest

from mopple_hoard.migrate.faustus_memory import plan, run


_ENGINE = """
CREATE TABLE items (
    id TEXT PRIMARY KEY, owner TEXT, project TEXT, level TEXT, text TEXT, category TEXT,
    trust_class TEXT, trust REAL, confidence REAL, status TEXT, maturity TEXT, evidence TEXT,
    helpful TEXT, harmful TEXT, inverted_from TEXT, created_at TEXT, updated_at TEXT,
    last_accessed TEXT, access_count INTEGER, type TEXT, scope TEXT, session_id TEXT,
    valid_from TEXT, valid_until TEXT, provenance TEXT, sensitivity TEXT, pinned INTEGER,
    suppressed INTEGER
);
CREATE TABLE memory_conflicts (
    id TEXT PRIMARY KEY, owner TEXT, new_id TEXT, old_id TEXT, reason TEXT, detail TEXT,
    status TEXT, created_at TEXT, resolved_at TEXT, supersede TEXT
);
CREATE TABLE tombstones (
    id TEXT PRIMARY KEY, item_id TEXT, owner TEXT, project TEXT, level TEXT, text_key TEXT,
    reason TEXT, ref TEXT, tombstoned_at TEXT
);
CREATE TABLE injected_turns (key TEXT PRIMARY KEY, event_id TEXT, ids TEXT, ts REAL);
CREATE TABLE memory_conflict_advice (
    owner TEXT, pair TEXT, verdict TEXT, confidence REAL, mass REAL, asked_at TEXT,
    PRIMARY KEY (owner, pair)
);
INSERT INTO items VALUES (
    'r1', 'test-owner', 'test-project', 'procedural', 'Polish the sample stone.', 'method',
    'human_explicit', .85, .85, 'active', 'candidate',
    '[{"kind":"file","ref":"sample","ts":"2020-01-02T00:00:00Z"}]', '[]', '[]', '',
    '2020-01-02T00:00:00Z', '2020-01-03T00:00:00Z', '', 3, 'procedure',
    'project:test-project', '', '2020-01-02T00:00:00Z', '2020-01-09T00:00:00Z',
    '{"origin":"manual"}', 'normal', 1, 0
);
INSERT INTO items SELECT 'r2', owner, project, level, 'Use fine grit.', 'method',
    trust_class, trust, confidence, status, maturity, evidence, helpful, harmful,
    inverted_from, created_at, updated_at, last_accessed, 0, type, scope, session_id,
    valid_from, NULL, provenance, sensitivity, 0, 1 FROM items WHERE id='r1';
INSERT INTO memory_conflicts VALUES
    ('c1','test-owner','r1','r2','contradiction','synthetic','open','2020-01-03',NULL,NULL);
INSERT INTO tombstones VALUES ('t1','gone','test-owner','test-project','semantic',
    'synthetic-key','forgotten','','2020-01-04');
"""
_JOURNAL = """
CREATE TABLE changes (
    id TEXT PRIMARY KEY, ts REAL NOT NULL, owner TEXT NOT NULL, store TEXT NOT NULL,
    op TEXT NOT NULL, item_id TEXT NOT NULL, label TEXT, location TEXT, before TEXT,
    after TEXT, session_id TEXT, run_id TEXT, turn_id TEXT, source TEXT,
    undone_at REAL, undone_by TEXT, purged_at REAL
);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE wipes (id INTEGER PRIMARY KEY AUTOINCREMENT, store TEXT, ts REAL);
INSERT INTO changes VALUES ('j1',1578009600,'test-owner','rules','update','r1','Sample',
    'memory_engine.db','{"text":"Before"}','{"text":"After"}','s1','run1','turn1',
    'fixture',1578096000,'test-owner',NULL);
INSERT INTO changes VALUES ('j2',1578009600,'test-owner','facts','remove','gone','',NULL,
    NULL,NULL,NULL,NULL,NULL,'fixture',NULL,NULL,1578096000);
INSERT INTO meta VALUES ('version','1');
INSERT INTO wipes (store,ts) VALUES ('rules',1578009600);
"""
_CHROMA = """
CREATE TABLE collections (id TEXT PRIMARY KEY, name TEXT, dimension INTEGER, database_id TEXT);
CREATE TABLE segments (id TEXT PRIMARY KEY, type TEXT, scope TEXT, collection TEXT);
CREATE TABLE embeddings (
    id INTEGER PRIMARY KEY, segment_id TEXT, embedding_id TEXT, seq_id BLOB,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(segment_id, embedding_id)
);
CREATE TABLE embedding_metadata (
    id INTEGER REFERENCES embeddings(id), key TEXT, string_value TEXT, int_value INTEGER,
    float_value REAL, bool_value INTEGER, PRIMARY KEY (id, key)
);
INSERT INTO collections VALUES
    ('c1','odysseus_rag_fastembed',384,'db'), ('c2','odysseus_rag_custom',768,'db'),
    ('c3','odysseus_memories',384,'db'), ('c4','unrelated',384,'db');
INSERT INTO segments VALUES
    ('s1','test','METADATA','c1'),('s2','test','METADATA','c2'),
    ('s3','test','METADATA','c3'),('s4','test','METADATA','c4');
INSERT INTO embeddings (id,segment_id,embedding_id) VALUES
    (1,'s1','piece-one'),(2,'s2','piece-one'),(3,'s1','piece-two'),
    (4,'s3','p1'),(5,'s3','removed'),(6,'s4','foreign'),
    (7,'s1','other-owner');
INSERT INTO embedding_metadata VALUES
    (1,'chroma:document','The toy mineral is blue.',NULL,NULL,NULL),
    (1,'owner','test-owner',NULL,NULL,NULL),
    (1,'source','sample.pdf',NULL,NULL,NULL),
    (1,'filename','sample.pdf',NULL,NULL,NULL),
    (1,'locator','p2#b0',NULL,NULL,NULL),
    (1,'page',NULL,2,NULL,NULL),
    (1,'pii_redacted',NULL,NULL,NULL,1),
    (3,'chroma:document','The toy mineral is solid.',NULL,NULL,NULL),
    (3,'owner','test-owner',NULL,NULL,NULL),
    (3,'source','sample.pdf',NULL,NULL,NULL),
    (3,'chunk_id',NULL,2,NULL,NULL),
    (7,'chroma:document','Separate owner has a separate document.',NULL,NULL,NULL),
    (7,'owner','another-test-owner',NULL,NULL,NULL),
    (7,'source','sample.pdf',NULL,NULL,NULL);
INSERT INTO embedding_metadata SELECT 2,key,string_value,int_value,float_value,bool_value
    FROM embedding_metadata WHERE id=1;
"""


@pytest.fixture
def source(tmp_path):
    data = tmp_path / "source"
    data.mkdir()
    (data / "chroma").mkdir()
    (data / "personal_docs").mkdir()
    (data / "memory.json").write_text(json.dumps([
        {"id": "p1", "text": "Remember the sample color.", "owner": "test-owner",
         "timestamp": 1577836800, "source": "user", "category": "fact", "uses": 2,
         "kind": "preference", "lease_until": 1578009600},
        {"text": "Another synthetic entry with a legacy identity."},
    ]), encoding="utf-8")
    (data / "personal_docs/indexed_directories.json").write_text('["samples"]', encoding="utf-8")
    (data / "personal_docs/excluded_files.json").write_text('[]', encoding="utf-8")
    for filename, schema in (
        ("memory_engine.db", _ENGINE), ("memory_journal.db", _JOURNAL),
        ("chroma/chroma.sqlite3", _CHROMA),
    ):
        db = sqlite3.connect(data / filename)
        try:
            db.executescript(schema)
        finally:
            db.close()
    return data


class StoreDouble:
    """Store contract double with receipt replay and scoped reads."""

    def __init__(self):
        self.items = {}
        self.documents = {}
        self.edges = {}
        self.receipts = {}
        self.interrupt_silence = False

    def _write(self, idempotency_key, arguments, mutate):
        if idempotency_key not in self.receipts:
            self.receipts[idempotency_key] = deepcopy(arguments), deepcopy(mutate())
        original, result = self.receipts[idempotency_key]
        assert original == arguments
        return deepcopy(result)

    def get_item(self, uri, *, scope, as_of=None, include_silenced=False):
        item = self.items.get(uri)
        if item is None or item["scope"] != scope or (item.get("silenced_at") and not include_silenced):
            return None
        return deepcopy(item)

    def put_item(self, *, idempotency_key, **item):
        return self._write(idempotency_key, item, lambda: self.items.setdefault(item["uri"], deepcopy(item)))

    def add_document(self, *, idempotency_key, **document):
        def add():
            uri = document["uri"]
            self.documents[uri] = deepcopy(document)
            self.items[uri] = {**document, "kind": "document", "source": document["origin"]}
            return {"chunk_count": len(document["chunks"])}
        return self._write(idempotency_key, document, add)

    def silence(self, uri, *, scope, by_app, idempotency_key):
        def hide():
            if self.interrupt_silence:
                self.interrupt_silence = False
                raise RuntimeError("Injected store interruption")
            self.items[uri]["silenced_at"] = "2021-01-01"
            return self.items[uri]
        return self._write(idempotency_key, [uri, scope, by_app], hide)

    def link(self, *, idempotency_key, **edge):
        return self._write(idempotency_key, edge, lambda: self.edges.setdefault(idempotency_key, edge))


def fingerprint(root):
    return {path.relative_to(root): sha256(path.read_bytes()).digest()
            for path in root.rglob("*") if path.is_file()}


def test_plan_and_default_dry_run_only_report_structure(source):
    before = fingerprint(source)
    proposal = plan(source)
    assert proposal["missing"] == []
    assert proposal["counts"]["memory.json"] == 2
    assert proposal["counts"]["memory_engine.db"]["items"] == 2
    assert proposal["counts"]["memory_journal.db"]["changes"] == 2
    assert proposal["counts"]["chroma/chroma.sqlite3"] == {"rag": 4, "personal_vector": 2, "unrelated": 1}
    dry_run = run(source, None)
    assert dry_run["counts"] == proposal["counts"]
    assert dry_run["dry_run"] is True
    assert "test-owner" not in repr(dry_run)
    assert fingerprint(source) == before


def test_import_preserves_scope_temporality_evidence_citations_and_retry(source):
    before = fingerprint(source)
    store = StoreDouble()
    first = run(source, store, dry_run=False)
    assert first["failed"] is None
    assert first["written"] == {
        "personal": 2, "learned": 2, "tombstones": 1, "memory_conflicts": 1,
        "changes": 2, "wipes": 1, "rag": 2,
    }
    assert first["edge_receipts"] == 1
    assert len(store.edges) == 1
    assert first["differences"]["personal_vector"] == {"logical_ids": 2, "orphan_ids": 1}
    assert first["differences"]["rag"] == {"lane_replicas": 1}
    items = list(store.items.values())
    personal = next(i for i in items if i["text"] == "Remember the sample color.")
    assert personal["valid_from"] == "2020-01-01T00:00:00+00:00"
    assert personal["valid_to"] is None
    assert personal["meta"]["legacy"]["lease_until"] == 1578009600
    learned = next(i for i in items if i["text"] == "Polish the sample stone.")
    assert learned["valid_to"] == "2020-01-09T00:00:00+00:00"
    assert json.loads(learned["meta"]["legacy"]["evidence"])[0]["ref"] == "sample"
    assert learned["scope"]["project"] == "test-project"
    assert learned["scope"]["world"] == personal["scope"]["world"]
    assert next(i for i in items if i["text"] == "Use fine grit.")["silenced_at"]
    journal = next(i for i in items if i.get("meta", {}).get("legacy", {}).get("id") == "j1")
    assert journal["silenced_at"]
    assert journal["meta"]["legacy"]["undone_at"] == 1578096000
    assert journal["meta"]["legacy"]["before"] == '{"text":"Before"}'
    doc, = [d for d in store.documents.values() if len(d["chunks"]) == 2]
    assert doc["origin"]["source"] == "sample.pdf"
    assert doc["origin"]["chunks"]["p2#b0"]["metadata"]["page"] == 2
    assert doc["origin"]["chunks"]["p2#b0"]["metadata"]["pii_redacted"] is True
    assert {chunk["locator"] for chunk in doc["chunks"]} == {"p2#b0", "chunk:2"}
    assert len({d["scope"]["world"] for d in store.documents.values()}) == 2
    frozen = deepcopy(store.items), deepcopy(store.documents), len(store.receipts)
    second = run(source, store, dry_run=False)
    assert second["written"] == {}
    assert second["already_present"] == first["written"]
    assert second["failed"] is None
    assert (store.items, store.documents, len(store.receipts)) == frozen
    assert fingerprint(source) == before


def test_interruption_resumes_and_preserves_a_destination_edit(source):
    store = StoreDouble()
    store.interrupt_silence = True
    first = run(source, store, dry_run=False)
    assert first["failed"] == {"family": "learned", "operation": "put_item", "error": "RuntimeError"}
    assert store.documents == {}
    second = run(source, store, dry_run=False)
    assert second["failed"] is None
    assert second["already_present"]["learned"] == 2
    assert len(store.documents) == 2
    edited = next(i for i in store.items.values() if i.get("text") == "Remember the sample color.")
    edited["text"] = "A later edit in the destination."
    third = run(source, store, dry_run=False)
    assert third["differences"]["personal"] == {"destination_changed": 1}
    assert edited["text"] == "A later edit in the destination."


def test_divergent_replicas_are_reported_without_publishing_conflicting_text(source):
    db = sqlite3.connect(source / "chroma/chroma.sqlite3")
    try:
        db.execute("UPDATE embedding_metadata SET string_value='Different' WHERE id=2 AND key='chroma:document'")
        db.commit()
    finally:
        db.close()
    store = StoreDouble()
    result = run(source, store, dry_run=False)
    assert result["differences"]["rag"]["divergent_replicas"] == 1
    assert all(c["locator"] != "p2#b0" for d in store.documents.values() for c in d["chunks"])
    assert "Different" not in repr(result)


def test_partial_snapshot_is_explicit(source):
    (source / "chroma/chroma.sqlite3").unlink()
    result = run(source, StoreDouble(), dry_run=False)
    assert result["failed"] is None
    assert result["missing"] == ["chroma/chroma.sqlite3"]
    assert "rag" not in result["written"]


def test_reopen_and_replay_through_the_sqlite_store(source, tmp_path):
    store_module = pytest.importorskip("mopple_hoard.store")
    destination = tmp_path / "target"
    store = store_module.open_store(destination)
    first = run(source, store, dry_run=False)
    assert first["failed"] is None
    assert first["written"]["rag"] == 2

    reopened = store_module.open_store(destination)
    second = run(source, reopened, dry_run=False)
    assert second["failed"] is None
    assert second["written"] == {}
    assert second["already_present"] == first["written"]
    assert second["edge_receipts"] == first["edge_receipts"] == 1
