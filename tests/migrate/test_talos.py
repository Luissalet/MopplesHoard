from __future__ import annotations

import importlib
import json
import sqlite3
from contextlib import closing

import pytest

from mopple_hoard.migrate.talos import plan, run

# Native audio schema from funes_hoard/audio_memory/db.py, migrations 1–3.
_AUDIO_DDL = """
CREATE TABLE sessions (
  id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'other' CHECK (kind IN ('meeting','interview','note','other')),
  status TEXT NOT NULL DEFAULT 'recording' CHECK (status IN ('recording','processing','done','failed')),
  started_at REAL NOT NULL, ended_at REAL,
  source_system INTEGER NOT NULL DEFAULT 0, source_mic INTEGER NOT NULL DEFAULT 1,
  language TEXT NOT NULL DEFAULT 'auto', audio_path TEXT NOT NULL DEFAULT '',
  duration_s REAL NOT NULL DEFAULT 0, notes TEXT NOT NULL DEFAULT '',
  tags TEXT NOT NULL DEFAULT '[]', error TEXT NOT NULL DEFAULT '',
  origin TEXT NOT NULL DEFAULT 'recording', stats TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE segments (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  start_s REAL NOT NULL, end_s REAL NOT NULL, speaker TEXT NOT NULL DEFAULT 'S1', text TEXT NOT NULL,
  confidence REAL NOT NULL DEFAULT 0, live INTEGER NOT NULL DEFAULT 0, words TEXT
);
CREATE TABLE minutes (
  session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
  summary TEXT NOT NULL DEFAULT '', decisions TEXT NOT NULL DEFAULT '[]',
  action_items TEXT NOT NULL DEFAULT '[]', open_questions TEXT NOT NULL DEFAULT '[]',
  participants TEXT NOT NULL DEFAULT '[]', model TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, stats TEXT NOT NULL DEFAULT '{}'
);
"""
_MEETING_URI = "hoard://talos/digest/meeting-demo-1"
_PERSONAL = {"sphere": "personal", "project": None, "world": None}
_WORK = {"sphere": "work", "project": "demo", "world": None}


@pytest.fixture
def native(tmp_path):
    audio = tmp_path / "activity/data/audio/scribe-hoard.db"
    audio.parent.mkdir(parents=True)
    with closing(sqlite3.connect(audio)) as db, db:
        db.executescript(_AUDIO_DDL)
        db.executemany(
            "INSERT INTO sessions(id,title,kind,status,started_at,ended_at,audio_path,notes,tags)"
            " VALUES (?, 'Example planning', ?, ?, 1700000000, ?,"
            " 'RAW_AUDIO_PATH', 'RAW_NOTES', '[\"RAW_TAG\"]')",
            [
                ("demo-1", "meeting", "done", 1700000600),
                ("demo-2", "meeting", "failed", 1700000600),
                ("demo-3", "interview", "done", 1700000600),
                ("demo-4", "meeting", "done", None),
                ("demo-5", "meeting", "done", 1700000600),
            ],
        )
        db.executemany(
            "INSERT INTO minutes(session_id,summary,decisions,open_questions,created_at,"
            " action_items,participants,stats,model)"
            " VALUES (?, ?, '[\"Review the mock-up\"]', '[\"Which material?\"]', 1700000700,"
            " '[{\"evidence\":{\"quote\":\"RAW_QUOTE\"}}]', '[\"RAW_PERSON\"]', '{}', 'local-test')",
            [(f"demo-{n}", "Test a cardboard prototype." if n != 5 else "") for n in range(1, 6)],
        )
        db.execute(
            "INSERT INTO segments(session_id,start_s,end_s,text) VALUES ('demo-1',0,1,'RAW_TRANSCRIPT')"
        )
    return tmp_path, audio


def _curated(kind, source_id="demo-1"):
    return {
        "id": source_id, "kind": kind, "title": "Prototype workshop", "text": "Test two shapes.",
        "scope": _WORK, "started_at": "2023-11-14T22:13:20+00:00",
        "ended_at": "2023-11-14T22:23:20+00:00", "recorded_at": "2023-11-14T22:25:00+00:00",
    }


def _write_export(root, *rows):
    export = root / "mopple-summaries.jsonl"
    export.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return export


class MemoryStore:
    """Minimal test double for the documented Store methods."""

    def __init__(self):
        self.items = {}
        self.keys = {}
        self.calls = 0

    def get_item(self, uri, *, scope, include_silenced, as_of=None):
        assert include_silenced
        item = self.items.get(uri)
        return item if item and item["scope"] == scope else None

    def put_item(self, *, idempotency_key, **item):
        self.calls += 1
        previous = self.keys.setdefault(idempotency_key, item)
        assert previous == item
        self.items.setdefault(item["uri"], item.copy())
        return previous


def test_native_plan_reads_schema_and_counts_only(native, monkeypatch):
    _, audio = native
    connect = sqlite3.connect
    reads = []

    def readonly(database, **kwargs):
        assert database.endswith("?mode=ro") and kwargs["uri"]
        db = connect(database, **kwargs)

        def authorizer(action, table, column, *_):
            if action == sqlite3.SQLITE_READ:
                reads.append((table, column))
            return sqlite3.SQLITE_OK

        db.set_authorizer(authorizer)
        return db

    monkeypatch.setattr(sqlite3, "connect", readonly)
    assert plan(audio) == {
        "candidates": 1,
        "by_kind": {"meeting_minutes": 1, "project_session": 0, "procedure": 0},
        "ineligible_minutes": 4,
        "sources": {"native_minutes": True, "curated_export": False},
    }
    assert {table for table, _ in reads} == {"minutes", "sessions"}
    assert ("minutes", "summary") in reads
    assert ("sessions", "title") not in reads
    assert ("minutes", "decisions") not in reads


def test_dry_run_apply_and_rerun(native):
    root, audio = native
    _write_export(root, _curated("project_session"), _curated("procedure"))
    before = audio.read_bytes()
    store = MemoryStore()
    assert run(root, store)["missing"] == 3
    assert store.calls == 0
    applied = run(root, store, dry_run=False)
    assert applied["inserted"] == 3
    assert applied["different"] == 0
    assert run(root, store, dry_run=False)["unchanged"] == 3
    assert store.calls == 3
    assert audio.read_bytes() == before
    meeting = store.items[_MEETING_URI]
    assert meeting["scope"] == _PERSONAL
    assert meeting["valid_from"] == "2023-11-14T22:13:20+00:00"
    assert meeting["meta"]["window_end"] == "2023-11-14T22:23:20+00:00"
    assert meeting["meta"]["source_recorded_at"] == "2023-11-14T22:25:00+00:00"
    assert meeting["source"] == {"uri": "hoard://talos/audio-session/demo-1"}
    assert "Review the mock-up" in meeting["text"]
    assert "Which material?" in meeting["text"]
    assert "RAW_" not in json.dumps(store.items)
    assert store.items["hoard://talos/digest/session-demo-1"]["scope"] == _WORK
    assert store.items["hoard://talos/procedure/procedure-demo-1"]["kind"] == "procedure"


def test_resume_preserves_destination_edit(native, monkeypatch):
    root, _ = native
    _write_export(root, _curated("project_session"), _curated("procedure"))
    store = MemoryStore()
    write = store.put_item

    def fail_on_second(**kwargs):
        if store.calls == 1:
            raise OSError("test interruption")
        return write(**kwargs)

    monkeypatch.setattr(store, "put_item", fail_on_second)
    with pytest.raises(OSError, match="test interruption"):
        run(root, store, dry_run=False)
    assert len(store.items) == 1
    monkeypatch.setattr(store, "put_item", write)
    assert run(root, store, dry_run=False)["inserted"] == 2

    store.items[_MEETING_URI]["text"] = "Existing edited summary."
    store.items[_MEETING_URI]["silenced_at"] = "2024-01-01T00:00:00+00:00"
    result = run(root, store, dry_run=False)
    assert result["unchanged"] == 2
    assert result["different"] == 1
    assert result["differing_fields"] == {"text": 1}
    assert store.items[_MEETING_URI]["text"] == "Existing edited summary."
    assert store.items[_MEETING_URI]["silenced_at"]
    assert store.calls == 3


@pytest.mark.parametrize("defect", ["duplicate", "missing_project", "raw_field", "bad_dates"])
def test_invalid_exports_stop_before_writing(native, defect):
    root, _ = native
    row = _curated("project_session")
    rows = [row]
    if defect == "duplicate":
        rows.append(row)
    elif defect == "missing_project":
        row["scope"] = {"sphere": "work", "project": None, "world": None}
    elif defect == "raw_field":
        row["transcript"] = "Private example."
    else:
        row["ended_at"] = row["started_at"]
    _write_export(root, *rows)
    store = MemoryStore()
    with pytest.raises(ValueError):
        run(root, store, dry_run=False)
    assert store.calls == 0


def test_export_without_native_storage(tmp_path):
    export = _write_export(tmp_path, _curated("procedure"))
    assert plan(export)["by_kind"]["procedure"] == 1
    assert plan(tmp_path)["sources"] == {"native_minutes": False, "curated_export": True}
    assert run(export, MemoryStore(), dry_run=False)["inserted"] == 1


def test_native_and_curated_minutes_keep_their_scopes(native):
    root, audio = native
    with closing(sqlite3.connect(audio)) as db, db:
        db.execute("ALTER TABLE sessions ADD COLUMN sphere TEXT")
        db.execute("ALTER TABLE sessions ADD COLUMN project TEXT")
        db.execute("UPDATE sessions SET sphere = 'work', project = 'demo'")
    _write_export(root, _curated("meeting_minutes", "exported"))
    store = MemoryStore()
    assert plan(root)["by_kind"]["meeting_minutes"] == 2
    report = run(root, store, dry_run=False)
    assert report["ineligible_minutes"] == 4
    assert report["inserted"] == 2
    assert all(item["scope"] == _WORK for item in store.items.values())
    assert run(root, store, dry_run=False)["unchanged"] == 2
    # The curated version takes precedence if the same session appears in both inputs.
    _write_export(root, _curated("meeting_minutes", "demo-1"))
    assert plan(root)["candidates"] == 1
    fresh = MemoryStore()
    assert run(root, fresh, dry_run=False)["inserted"] == 1
    assert fresh.items[_MEETING_URI]["title"] == "Prototype workshop"


def test_store_round_trip(native, tmp_path):
    open_store = importlib.import_module("mopple_hoard.store").open_store
    root, _ = native
    _write_export(root, _curated("project_session"))
    store = open_store(tmp_path / "mopple")
    assert run(root, store)["missing"] == 2
    assert run(root, store, dry_run=False)["inserted"] == 2
    assert run(root, store, dry_run=False)["unchanged"] == 2
    assert store.get_item(_MEETING_URI)["meta"]["summary_type"] == "meeting_minutes"
    assert store.recall("cardboard")[0]["uri"] == _MEETING_URI
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from mopple_hoard.store.routes import router

    app = FastAPI()
    app.state.store = store
    app.include_router(router)
    with TestClient(app) as client:
        read = client.post("/api/store/get_item", json={
            "uri": "hoard://talos/digest/session-demo-1", "scope": _WORK,
        })
        assert read.status_code == 200
        assert read.json()["meta"]["summary_type"] == "project_session"
