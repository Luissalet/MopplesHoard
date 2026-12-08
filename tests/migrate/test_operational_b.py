import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mopple_hoard.migrate.operational_b import plan, run


PROPOSALS = Path(os.environ.get("MOPPLE_MIGRATION_PROPOSALS") or "-")
MANIFEST_IDS = [
    ("silver", "silver"),
    ("dantzig", "dantzig"),
    ("maxwell", "maxwell"),
    ("shannon", "shannon"),
    ("seurat", "seurat"),
    ("nikias", "nikias"),
    ("phidias", "phidias"),
    ("vulcan", "vulcan"),
    ("baird", "baird"),
    ("cyrano", "boltagon"),
    ("kinect-hoard", "kinect-hoard"),
]


def write_manifest(root, manifest_id="dantzig", **fields):
    path = root / "faustus-plugin.json"
    payload = {"id": manifest_id, **fields}
    if manifest_id == "cyrano":
        payload["x-family"] = {"canonical_id": "boltagon"}
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


@pytest.fixture
def toy_source(tmp_path):
    path = write_manifest(tmp_path)
    data = tmp_path / "toy-data"
    data.mkdir()
    with closing(sqlite3.connect(data / "dantzig.db")) as db, db:
        # Shape from dantzig/service.py. Values are invented for this test.
        db.executescript("""
            CREATE TABLE records (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, body TEXT NOT NULL,
                created TEXT DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO records (id, kind, body) VALUES
                ('paper-plan', 'problem', '{"name":"Paper workshop"}'),
                ('paper-solve', 'solution', '{"status":"optimal"}');
        """)
    return path, data


class UnusedStore:
    def __getattribute__(self, attr):
        pytest.fail(f"Operational declarations must not touch the store: {attr}")


@pytest.mark.parametrize(("manifest_id", "source_id"), MANIFEST_IDS)
def test_shipped_proposal_matches_generator(tmp_path, manifest_id, source_id):
    if not PROPOSALS.is_dir():
        pytest.skip("MOPPLE_MIGRATION_PROPOSALS does not name a folder of proposals")
    path = write_manifest(tmp_path, manifest_id)
    expected = json.loads((PROPOSALS / f"{source_id}.json").read_text(encoding="utf-8"))
    report = plan(path)
    assert report["source"] == source_id
    assert report["manifest_patch"] == expected
    assert report["counts"]["records_to_import"] == 0
    assert report["schema"] is None
    assert report["differences"]["action"] == "add"


def test_read_only_plan_and_both_run_modes(toy_source):
    path, data = toy_source
    database = data / "dantzig.db"
    before = path.read_bytes(), database.read_bytes()
    report = plan(path.parent, data_dir=data)
    assert report["schema"] == {
        "status": "ok",
        "counts": {"records": 2},
        "missing_tables": [],
        "missing_columns": [],
        "unexpected_columns": [],
    }
    assert "Paper workshop" not in json.dumps(report)
    assert run(path, UnusedStore(), data_dir=data) == {
        **report, "dry_run": True, "records_written": 0,
    }
    applied = run(path, UnusedStore(), False, data_dir=data)
    assert applied == {**report, "dry_run": False, "records_written": 0}
    assert run(path, UnusedStore(), False, data_dir=data) == applied
    assert (path.read_bytes(), database.read_bytes()) == before

    write_manifest(path.parent, **applied["manifest_patch"])
    assert plan(path, data_dir=data)["differences"] == {
        "action": "unchanged", "fields": [],
    }


def test_reports_manifest_drift_without_echoing_old_values(tmp_path):
    path = write_manifest(tmp_path, **{
        "x-knowledge": {"writes": [], "events": ["old-event"], "obsolete": "private"}
    })
    report = plan(path)
    assert report["differences"] == {
        "action": "replace", "fields": ["catalog", "events", "obsolete"],
    }
    assert "private" not in json.dumps(report)


def test_reports_schema_drift_and_missing_database(tmp_path):
    path = write_manifest(tmp_path)
    db_path = tmp_path / "dantzig.db"
    assert plan(path, data_dir=tmp_path)["schema"]["status"] == "missing_database"
    assert not db_path.exists()

    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("CREATE VIEW records AS SELECT 'fixture' AS id")
    assert plan(path, data_dir=tmp_path)["schema"]["missing_tables"] == ["records"]

    with closing(sqlite3.connect(db_path)) as db, db:
        db.executescript("DROP VIEW records; CREATE TABLE records(id TEXT PRIMARY KEY, extra TEXT)")
    assert plan(path, data_dir=tmp_path)["schema"] == {
        "status": "schema_mismatch",
        "counts": {"records": 0},
        "missing_tables": [],
        "missing_columns": ["records.body", "records.created", "records.kind"],
        "unexpected_columns": ["records.extra"],
    }


def test_rejects_unknown_manifest_identity(tmp_path):
    path = write_manifest(tmp_path, "unrelated")
    with pytest.raises(ValueError, match="second operational group"):
        plan(path)
    path.write_text('{"id":"cyrano"}', encoding="utf-8")
    with pytest.raises(ValueError, match="canonical_id"):
        plan(path)
