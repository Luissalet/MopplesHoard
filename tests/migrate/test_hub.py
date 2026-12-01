from contextlib import closing
import json
import sqlite3

import pytest

from mopple_hoard.migrate.hub import plan, run
from mopple_hoard.store import open_store


REFS = """
CREATE TABLE edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT, from_uri TEXT NOT NULL, to_uri TEXT NOT NULL,
    rel TEXT NOT NULL, from_label TEXT NOT NULL DEFAULT '', to_label TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '', by_app TEXT NOT NULL DEFAULT 'hub', ts REAL NOT NULL,
    UNIQUE(from_uri, to_uri, rel)
);
CREATE INDEX edges_from ON edges(from_uri);
CREATE INDEX edges_to ON edges(to_uri);
"""
AGORA = """
CREATE TABLE threads (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, kind TEXT, task_id INTEGER,
    status TEXT, created_by TEXT, resolution TEXT, resolved_by TEXT, created REAL, updated REAL,
    space_id TEXT NOT NULL DEFAULT 'ecosystem'
);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id INTEGER NOT NULL, author TEXT,
    kind TEXT, body TEXT, mentions TEXT, created REAL
);
CREATE TABLE agora_decision_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id INTEGER NOT NULL REFERENCES threads(id),
    field TEXT NOT NULL CHECK (field IN ('title', 'resolution')),
    action TEXT NOT NULL CHECK (action IN ('retitle', 'amend', 'withdraw', 'undo')),
    author TEXT NOT NULL, created REAL NOT NULL, before_text TEXT, after_text TEXT,
    resolution_id INTEGER REFERENCES messages(id),
    undo_of INTEGER UNIQUE REFERENCES agora_decision_history(id),
    undo_token TEXT UNIQUE, message_id INTEGER NOT NULL REFERENCES messages(id)
);
CREATE INDEX agora_decision_history_thread ON agora_decision_history(thread_id, field, id);
CREATE TABLE agora_order_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL, gate_id INTEGER NOT NULL,
    piece_id INTEGER NOT NULL, space_id TEXT NOT NULL, decision TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '', situation TEXT NOT NULL DEFAULT '{}', created REAL NOT NULL
);
CREATE TABLE agora_order_threads (order_id INTEGER PRIMARY KEY, thread_id INTEGER NOT NULL UNIQUE);
"""

A = "hoard://orchard/note/alpha"
B = "hoard://orchard/note/beta"
SCOPE = {"sphere": "work", "project": "workshop", "world": None}
STUDIO = {**SCOPE, "project": "estudio"}
SHARED = "agora-console/studio-lessons"
LEGACY = "agora-console/faustus/faustus-aprendiz/instincts/agora-tutor"


def write_json(folder, name, data):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def snapshot(tmp_path):
    root = tmp_path / "source #1"
    root.mkdir()
    with closing(sqlite3.connect(root / "refs.db")) as db, db:
        db.executescript(REFS)
        db.execute("INSERT INTO edges VALUES (1, ?, ?, 'supports', 'Alpha', 'Beta', ?, 'orchard', 100)",
                   (A, B, "Toy edge note"))
    with closing(sqlite3.connect(root / "agora.db")) as db, db:
        db.executescript(AGORA)
        db.executemany("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
            (1, "Use a blue sample", "decision", 9, "resolved", "maker", "Use cobalt",
             "reviewer", 100, 160, "workshop"),
            (2, "Prototype", "task", 9, "resolved", "maker", "Task closed",
             "reviewer", 100, 150, "workshop"),
            (3, "Retired choice", "debate", None, "resolved", "maker", None,
             "reviewer", 100, 180, "workshop"),
            (4, "Reopened choice", "question", None, "open", "maker", "Revisit",
             "reviewer", 100, 190, "workshop"),
        ])
        db.executemany("INSERT INTO messages VALUES (?,?,?,?,?,?,?)", [
            (1, 1, "reviewer", "resolution", "Use azure", None, 130),
            (2, 1, "reviewer", "system", "Amended", None, 160),
            (3, 2, "reviewer", "resolution", "Task closed", None, 150),
            (4, 3, "reviewer", "resolution", "Discard", None, 140),
            (5, 3, "reviewer", "system", "Withdrawn", None, 180),
            (6, 4, "reviewer", "resolution", "Revisit", None, 150),
            (7, 1, "maker", "comment", "Unrelated discussion", None, 150),
            (8, 1, "reviewer", "production_decision", "Delivery notice", None, 151),
        ])
        db.executemany("INSERT INTO agora_decision_history VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", [
            (1, 1, "resolution", "amend", "reviewer", 160, "Use azure", "Use cobalt", 1, None, "fake-undo-1", 2),
            (2, 3, "resolution", "withdraw", "reviewer", 180, "Discard", None, 4, None, "fake-undo-2", 5),
        ])
        db.execute("INSERT INTO agora_order_decisions VALUES (1, 3, 5, 7, 'workshop', 'keep', ?, ?, 170)",
                   ("Accept swatch", '{"decided_by":"reviewer"}'))
        db.execute("INSERT INTO agora_order_threads VALUES (3, 1)")
    base = {"author": "maker", "thread_id": 1, "trigger": "Observe",
            "action": "Write the observation", "created": 200}
    write_json(root / LEGACY, 10, {**base, "message_id": 10})
    write_json(root / SHARED, 10, {"lesson": {**base, "message_id": 10, "trigger": "Measure"},
                                 "revision": "fake-secret", "previous": {**base, "message_id": 10}})
    write_json(root / LEGACY, 11, {**base, "message_id": 11})
    write_json(root / SHARED, 11, {"lesson": None, "previous": {**base, "message_id": 11}})
    write_json(root / LEGACY, 12, {**base, "message_id": 12})
    return root


def counts(store):
    path = (store.path.resolve()).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(path, uri=True)) as db:
        return tuple(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                     for table in ("items", "edges", "sources", "outbox_seen"))


def test_plan_and_default_dry_run_do_not_read_payloads_or_write(snapshot):
    before = {p.relative_to(snapshot): p.read_bytes() for p in snapshot.rglob("*") if p.is_file()}
    inventory = plan(snapshot)
    assert inventory == {
        "candidates": {"refs": 1, "decisions": 3, "production_decisions": 1, "lesson_files": 3},
        "details": {"currently_resolved": 2, "resolution_messages": 3, "decision_edits": 2},
    }
    assert run(snapshot, object())["candidates"] == inventory["candidates"]
    assert {p.relative_to(snapshot): p.read_bytes() for p in snapshot.rglob("*") if p.is_file()} == before
    (snapshot / SHARED / "10.json").write_text("{ malformed", encoding="utf-8")
    assert plan(snapshot) == inventory


def test_import_and_replay_through_store(snapshot, tmp_path):
    store = open_store(tmp_path / "destination")
    report = run(snapshot, store, dry_run=False)
    assert report["differences"] == []
    assert set(report["unverified"].values()) == {0}
    assert report["withdrawn_lessons"] == 1
    assert report["verified"] == report["candidates"]
    edge, = store.around(A)["edges"]
    assert (edge["from_uri"], edge["to_uri"], edge["rel"], edge["by_app"]) == (A, B, "supports", "orchard")
    assert edge["source"]["note"] == "Toy edge note"
    assert edge["source"]["id"] == 1
    assert edge["valid_from"] == "1970-01-01T00:01:40.000000+00:00"
    assert edge["recorded_from"] > edge["valid_from"]

    uri = "hoard://agora/decision/thread-1"
    decision = store.get_item(uri, scope=SCOPE)
    assert decision["text"] == "Use cobalt"
    assert decision["source"]["table"] == "threads"
    assert [r["action"] for r in decision["meta"]["history"]] == ["recorded", "amend"]
    assert decision["meta"]["history"][1]["before_text"] == "Use azure"
    assert "fake-undo" not in repr(decision)
    assert store.get_item(uri) is None
    assert store.get_item("hoard://agora/decision/thread-2", scope=SCOPE) is None
    for thread, state in ((3, "withdrawn"), (4, "reopened")):
        hidden = f"hoard://agora/decision/thread-{thread}"
        assert store.get_item(hidden, scope=SCOPE) is None
        assert store.get_item(hidden, scope=SCOPE, include_silenced=True)["meta"]["state"] == state
    assert {e["to_uri"] for e in store.around(uri, scope=SCOPE)["edges"]} == {
        "hoard://agora/task/9", "hoard://agora/thread/1",
    }
    production = store.get_item("hoard://agora/decision/production-1", scope=SCOPE)
    assert production["text"] == "Accept swatch"
    assert production["meta"]["situation"] == {"decided_by": "reviewer"}
    lesson = store.get_item("hoard://agora/lesson/10", scope=STUDIO)
    assert lesson["title"] == "Measure"
    assert "fake-secret" not in repr(lesson)
    assert store.get_item("hoard://agora/lesson/11", scope=STUDIO, include_silenced=True) is None
    assert store.get_item("hoard://agora/lesson/12", scope=STUDIO)["title"] == "Observe"

    baseline = counts(store)
    assert run(snapshot, store, dry_run=False) == report
    assert counts(store) == baseline
    assert store.get_item(uri, scope=SCOPE)["recorded_from"] == decision["recorded_from"]


def test_resume_after_lost_acknowledgement(snapshot, tmp_path, monkeypatch):
    store = open_store(tmp_path / "destination")
    link = store.link

    def interrupt(**args):
        link(**args)
        if args["from_uri"] == "hoard://agora/decision/thread-1":
            raise RuntimeError("interrupted after link commit")

    with monkeypatch.context() as patch:
        patch.setattr(store, "link", interrupt)
        with pytest.raises(RuntimeError, match="after link commit"):
            run(snapshot, store, dry_run=False)
    assert counts(store)[:2] == (1, 2)
    assert run(snapshot, store, dry_run=False)["differences"] == []
    assert counts(store)[:2] == (6, 13)


def test_differences_are_counted_without_payloads(snapshot, tmp_path):
    store = open_store(tmp_path / "destination")
    store.link(A, B, "supports", source="Existing edge", valid_from="1970-01-01")
    (snapshot / SHARED / "10.json").write_text("{ private fixture", encoding="utf-8")
    report = run(snapshot, store, dry_run=False)
    assert report["differences"] == [
        {"group": "refs", "id": 1, "reason": "existing_edge_differs"},
        {"group": "lesson_files", "id": 10, "reason": "JSONDecodeError"},
    ]
    assert report["unverified"] == {"refs": 1, "decisions": 0, "production_decisions": 0, "lesson_files": 1}
    assert store.around(A)["edges"][0]["source"] == "Existing edge"


def test_invalid_snapshot_cannot_create_database_or_start_import(snapshot, tmp_path):
    other = tmp_path / "missing"
    other.mkdir()
    store = open_store(tmp_path / "destination")
    with pytest.raises(sqlite3.OperationalError):
        run(other, store, dry_run=False)
    assert not list(other.iterdir())
    with closing(sqlite3.connect(snapshot / "agora.db")) as db, db:
        db.execute("DROP TABLE agora_order_decisions")
    with pytest.raises(sqlite3.OperationalError):
        run(snapshot, store, dry_run=False)
    assert counts(store) == (0, 0, 0, 0)
