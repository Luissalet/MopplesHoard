from collections import Counter
from contextlib import closing
import json
import sqlite3

import pytest

from mopple_hoard.migrate.personal import plan, run


PEOPLE_SCHEMA = """
CREATE TABLE people (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, nickname TEXT NOT NULL, circles TEXT NOT NULL,
    birthday TEXT, location TEXT NOT NULL, how_met TEXT NOT NULL, summary TEXT NOT NULL,
    notes TEXT NOT NULL, contact_every_days INTEGER, last_contact_at TEXT, archived INTEGER NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE aliases (
    id TEXT PRIMARY KEY, person_id TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    kind TEXT NOT NULL, value TEXT NOT NULL, created_at TEXT NOT NULL, norm TEXT
);
CREATE UNIQUE INDEX aliases_kind_value ON aliases(kind, value COLLATE NOCASE);
CREATE TABLE facts (
    id TEXT PRIMARY KEY, person_id TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    key TEXT NOT NULL, value TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX facts_person_key_value ON facts(person_id, key COLLATE NOCASE, value COLLATE NOCASE);
CREATE TABLE interactions (
    id TEXT PRIMARY KEY, person_id TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    at TEXT NOT NULL, channel TEXT NOT NULL, summary TEXT NOT NULL, source TEXT NOT NULL,
    created_at TEXT NOT NULL, ref TEXT
);
CREATE VIRTUAL TABLE people_fts USING fts5(person_id UNINDEXED, name, nickname, aliases, summary, notes, facts);
INSERT INTO people VALUES
    ('p/1','Fixture contact','Tinker','["club"]','--01-02','North','At a fair','Builds kits',
     'Prefers short notes',30,'2022-01-03T10:00:00Z',0,'2022-01-01T10:00:00Z','2022-01-04T10:00:00Z'),
    ('p2','Archived contact','','[]',NULL,'','','','',NULL,NULL,1,'2022-01-01','2022-01-02');
INSERT INTO aliases VALUES ('a1','p/1','email','fixture@example.invalid','2022-01-02','fixture@example.invalid');
INSERT INTO facts VALUES
    ('f1','p/1','hobby','origami','2022-01-02'),
    ('f2','p/1','hobby','kinetic sculpture','2022-01-03');
INSERT INTO interactions VALUES ('i1','p/1','2022-01-03','email','Fixture appointment','mail','2022-01-04','test:1');
"""

DORIAN_SCHEMA = """
CREATE TABLE sources (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, text TEXT NOT NULL, kind TEXT NOT NULL,
    author TEXT NOT NULL, created_at TEXT NOT NULL, digest TEXT NOT NULL UNIQUE
);
CREATE TABLE claims (
    id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    text TEXT NOT NULL, quote TEXT NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL,
    state TEXT NOT NULL, valid_from TEXT, valid_to TEXT, created_at TEXT NOT NULL
);
CREATE TABLE dependencies (
    child TEXT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    parent TEXT NOT NULL REFERENCES claims(id) ON DELETE CASCADE, PRIMARY KEY(child,parent)
);
CREATE TABLE events (
    id TEXT PRIMARY KEY, claim_id TEXT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
    action TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE persona (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL, revision TEXT NOT NULL);
CREATE TABLE cards (
    id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    payload TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE card_claims (
    card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    claim_id TEXT NOT NULL REFERENCES claims(id) ON DELETE CASCADE, PRIMARY KEY(card_id,claim_id)
);
CREATE TABLE conversations (id TEXT PRIMARY KEY, audience TEXT NOT NULL, created_at TEXT NOT NULL);
INSERT INTO sources VALUES ('s1','Fixture entry','I built a model.','owner_statement','owner','2020-04-04','digest');
INSERT INTO claims VALUES
    ('c1','s1','I built a model.','I built a model.','owner_statement','owner','confirmed',NULL,'2020-04-01','2020-04-04'),
    ('c2','s1','A proposed reading','I built a model.','inference','other','proposed',NULL,NULL,'2020-04-04'),
    ('c3','s1','A rejected reading','I built a model.','inference','owner','rejected',NULL,NULL,'2020-04-04');
INSERT INTO dependencies VALUES ('c2','c1');
INSERT INTO events VALUES ('r1','c3','rejected','Fixture decision','2020-04-06');
INSERT INTO persona VALUES (1,'{"consent":false}', 'test-revision');
INSERT INTO cards VALUES ('k1','s1','{"title":"Model","text":"I built a model.","audiences":["demo"]}','confirmed','2020-04-04');
INSERT INTO card_claims VALUES ('k1','c1');
INSERT INTO conversations VALUES ('chat1','owner','2020-04-07');
"""


@pytest.fixture
def source(tmp_path):
    for name, schema in (("peoples-hoard.db", PEOPLE_SCHEMA), ("personal.sqlite3", DORIAN_SCHEMA)):
        with closing(sqlite3.connect(tmp_path / name)) as db:
            db.executescript(schema)
    return tmp_path


class IdempotencyConflict(Exception):
    pass


class RecordingStore:
    """Minimal receipt contract for exercises independent of the store release."""

    def __init__(self):
        self.writes = {}
        self.fail_once = None

    def __getattr__(self, method):
        def write(**kwargs):
            key = kwargs["idempotency_key"]
            receipt = (method, kwargs)
            if key in self.writes and self.writes[key] != receipt:
                raise IdempotencyConflict("Do not include arguments in a report")
            if self.fail_once == method:
                self.fail_once = None
                raise RuntimeError("Sensitive synthetic value")
            self.writes[key] = receipt
            return {"ok": True}

        return write


def test_plan_and_default_run_only_query_schema_and_counts(source, monkeypatch):
    connect = sqlite3.connect
    statements = []

    def spy(database, *args, **kwargs):
        assert database.endswith("?mode=ro") and kwargs["uri"]
        db = connect(database, *args, **kwargs)
        db.set_trace_callback(statements.append)
        return db

    monkeypatch.setattr(sqlite3, "connect", spy)
    report = plan(source)
    assert report == run(source, None)["sources"]
    assert report["people"]["importable"] == {"people": 2, "aliases": 1, "facts": 2}
    assert report["people"]["retained"] == {"interactions": 1}
    assert "people_fts" in report["people"]["ignored_tables"]
    assert report["dorian"]["importable"]["claims"] == 3
    assert report["dorian"]["retained"] == {"conversations": 1}
    assert any("COUNT(*)" in statement for statement in statements)
    assert all(not statement.startswith("SELECT") or "sqlite_schema" in statement or "COUNT(*)" in statement
               for statement in statements)


def test_snapshot_mapping_and_resume(source):
    store = RecordingStore()
    store.fail_once = "put_fact"
    first = run(source, store, dry_run=False)
    assert first["differences"] == {"people.aliases": {"operation": "put_fact", "error": "write_failed"}}
    assert first["operations"]["people.aliases"] == {"expected": 1, "accepted": 0, "remaining": 1}
    second = run(source, store, dry_run=False)
    assert not second["differences"]
    assert all(row["remaining"] == 0 for row in second["operations"].values())
    size = len(store.writes)
    assert run(source, store, dry_run=False) == second
    assert len(store.writes) == size
    assert "fixture@example.invalid" not in json.dumps(second)
    assert "Fixture decision" not in json.dumps(second)
    assert "Sensitive synthetic value" not in json.dumps(first)
    ops = Counter(method for method, _ in store.writes.values())
    assert ops["put_fact"] == 5
    assert ops["link"] == 2
    assert ops["silence"] == 1
    facts = {args["attribute"]: args for method, args in store.writes.values() if method == "put_fact"}
    assert facts["alias:email:a1"]["entity_uri"] == "hoard://people/person/p%2F1"
    assert facts["alias:email:a1"]["evidence"]["norm"] == "fixture@example.invalid"
    assert facts["claim:c1"]["state"] == "ratified"
    assert facts["claim:c1"]["valid_to"] == "2020-04-02"
    assert facts["claim:c2"]["entity_uri"] == "hoard://dorian/subject/other"
    assert facts["claim:c2"]["evidence"]["kind"] == "inference"
    items = {args["uri"]: args for method, args in store.writes.values() if method == "put_item"}
    assert items["hoard://dorian/claim/c3"]["meta"]["state"] == "rejected"
    assert items["hoard://dorian/source/s1"]["text"] == ""
    assert items["hoard://dorian/card/k1"]["meta"]["payload"]["audiences"] == ["demo"]
    assert items["hoard://dorian/persona/1"]["meta"]["payload"]["consent"] is False
    assert not any(uri.startswith("hoard://people/interaction/") for uri in items)


@pytest.mark.parametrize("sql", [
    "UPDATE facts SET value='changed' WHERE id='f1'",
    "DELETE FROM facts WHERE id='f1'",
    "INSERT INTO facts VALUES ('f3','p/1','hobby','new','2022-01-03')",
])
def test_changed_snapshot_conflicts_before_row_writes(source, sql):
    store = RecordingStore()
    path = source / "peoples-hoard.db"
    run(path, store, dry_run=False)
    before = dict(store.writes)
    with closing(sqlite3.connect(path)) as db:
        db.execute(sql)
        db.commit()
    report = run(path, store, dry_run=False)
    assert report["differences"] == {"people.snapshot": {"operation": "put_item", "error": "snapshot_conflict"}}
    assert store.writes == before


def test_broken_imported_reference_blocks_both_snapshots_before_writes(source):
    with closing(sqlite3.connect(source / "personal.sqlite3")) as db:
        db.execute("INSERT INTO card_claims VALUES ('k1','missing')")
        db.commit()
    store = RecordingStore()
    report = run(source, store, dry_run=False)
    assert report["differences"] == {"dorian.card_claims": {"error": "broken_reference"}}
    assert store.writes == {}


def test_missing_source_is_not_created(tmp_path):
    path = tmp_path / "missing.sqlite3"
    with pytest.raises(ValueError, match="No personal migration SQLite snapshot"):
        plan(path)
    assert not path.exists()


def test_real_store_round_trip(source, tmp_path):
    open_store = pytest.importorskip("mopple_hoard.store").open_store
    store = open_store(tmp_path / "destination")
    report = run(source, store, dry_run=False)
    assert not report["differences"]
    assert run(source, store, dry_run=False) == report
    record = store.get_item("hoard://people/person/p%2F1")
    assert record["meta"]["circles"] == ["club"]
    assert record["by_app"] == "people"
    assert store.get_item("hoard://people/person/p2") is None
    assert len(store.facts(record["uri"], states=["proposed"])) == 3
    scope = {"sphere": "personal", "project": "dorian-archive"}
    owner = "hoard://dorian/person/owner"
    assert store.get_item(owner) is None
    assert len(store.facts(owner, scope=scope, as_of="2020-04-01")) == 1
    assert store.facts(owner, scope=scope, as_of="2020-04-02") == []
    assert store.get_item("hoard://dorian/card/k1", scope=scope)["meta"]["state"] == "confirmed"
    assert store.around("hoard://dorian/card/k1", scope=scope)["edges"][0]["rel"] == "supported-by"
