import os
import json
import sqlite3
from pathlib import Path

import pytest

from mopple_hoard.migrate import operational_a


def _write(path, body):
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


@pytest.fixture
def source(tmp_path):
    manifests = tmp_path / "source"
    manifests.mkdir()
    # Synthetic slice of server/db.js (Ledger): same columns, types, keys and defaults.
    # This database is deliberately outside the generator's input directory.
    with sqlite3.connect(tmp_path / "ledgers-hoard.db") as db:
        db.executescript("""
        CREATE TABLE accounts (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL DEFAULT 'bank',
            currency TEXT NOT NULL DEFAULT 'EUR', opening_balance INTEGER NOT NULL DEFAULT 0,
            archived INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
        );
        CREATE TABLE categories (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'expense',
            parent_id TEXT NULL REFERENCES categories(id) ON DELETE SET NULL,
            monthly_budget INTEGER NULL, color TEXT NULL, archived INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE entries (
            id TEXT PRIMARY KEY, date TEXT NOT NULL, amount_cents INTEGER NOT NULL,
            account_id TEXT NOT NULL REFERENCES accounts(id),
            category_id TEXT NULL REFERENCES categories(id) ON DELETE SET NULL,
            counterparty TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
            tags TEXT NOT NULL DEFAULT '[]', source TEXT NOT NULL DEFAULT 'manual',
            import_hash TEXT NULL UNIQUE, transfer_id TEXT NULL, created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL, source_ref TEXT NULL
        );
        INSERT INTO accounts (id, name, created_at) VALUES ('toy', 'Synthetic', '2020-01-01');
        INSERT INTO entries (id, date, amount_cents, account_id, note, created_at, updated_at)
            VALUES ('e1', '2020-01-01', 9, 'toy', 'synthetic-only', '2020-01-01', '2020-01-01');
        """)
    _write(manifests / "ledger.json", {
        "id": "ledger",
        "x-knowledge": {
            "events": ["ledger.mail.recorded", "ledger.budget.over"],
            "catalog": {
                "path": "{DATA_DIR}/ledgers-hoard.db", "engine": "sqlite",
                "tables": ["entries", "accounts"], "hidden_columns": ["entries.note"],
            },
            "writes": [],
        },
    })
    _write(manifests / "cookhoard.json", {
        "x-knowledge": {"writes": ["recipe"], "events": ["cookhoard.recipe.imported"]},
    })
    return manifests


def test_plan_and_dry_run_do_not_open_operational_data(source, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("the generator opened an operational database")

    monkeypatch.setattr(sqlite3, "connect", forbidden)
    result = operational_a.plan(source)
    assert result["counts"] == {
        "apps": 2, "files": 2, "operational_rows": 0, "writes": 1, "events": 3,
        "catalog_tables": 2, "hidden_columns": 1,
    }
    output = tmp_path / "output"
    preview = operational_a.run(source, output)
    assert preview["apps"] == result["apps"]
    assert [change["status"] for change in preview["changes"]] == ["create", "create"]
    assert not output.exists()


def test_generate_update_and_replay(source, tmp_path):
    output = tmp_path / "output"
    operational_a.run(source, output, dry_run=False)
    ledger = output / "ledger.json"
    assert "synthetic-only" not in ledger.read_text(encoding="utf-8")
    catalog = json.loads(ledger.read_bytes())["x-knowledge"]["catalog"]
    assert catalog["tables"] == ["accounts", "entries"]
    assert catalog["hidden_columns"] == ["entries.note"]
    assert operational_a.plan(output) == operational_a.plan(source)
    assert "catalog" not in json.loads((output / "cookhoard.json").read_bytes())["x-knowledge"]
    original = json.loads(ledger.read_bytes())
    original["x-knowledge"]["events"] = []
    _write(ledger, original)
    assert operational_a.run(source, output)["changes"][1]["fields"] == ["events"]
    assert json.loads(ledger.read_bytes()) == original
    other = _write(output / "unrelated.json", {"keep": True})
    ledger.write_text("{}", encoding="utf-8")
    changes = operational_a.run(source, output, dry_run=False)["changes"]
    assert [change["status"] for change in changes] == ["unchanged", "update"]
    assert changes[1]["fields"] == ["x-knowledge"]
    assert json.loads(other.read_bytes()) == {"keep": True}
    assert [change["status"] for change in operational_a.run(source, output)["changes"]] == [
        "unchanged", "unchanged",
    ]


def test_retry_after_a_partial_write(source, tmp_path, monkeypatch):
    output = tmp_path / "output"
    replace = operational_a.os.replace

    def stop_after_first(temp, target):
        if target.name == "ledger.json":
            raise OSError("test I/O failure")
        replace(temp, target)

    with monkeypatch.context() as patch:
        patch.setattr(operational_a.os, "replace", stop_after_first)
        with pytest.raises(OSError, match="test I/O failure"):
            operational_a.run(source, output, dry_run=False)
    assert [file.name for file in output.iterdir()] == ["cookhoard.json"]
    assert [change["status"] for change in operational_a.run(source, output, False)["changes"]] == [
        "unchanged", "create",
    ]


@pytest.mark.parametrize(("changes", "message"), [
    ({"events": ["ledger.*"]}, "events"),
    ({"writes": ["recipe", "recipe"]}, "distinct"),
    ({"catalog": None}, "catalog"),
    ({"catalog": {"engine": "sqlite", "path": "{DATA_DIR}/../private.db", "tables": ["t"]}}, "path"),
    ({"catalog": {"engine": "sqlite", "path": "{DATA_DIR}/toy.db", "tables": ["t", "T"]}}, "distinct"),
    ({"catalog": {"engine": "sqlite", "path": "{DATA_DIR}/toy.db", "tables": ["t"],
                  "hidden_columns": ["u.payload"]}}, "declared table"),
])
def test_bad_proposal_stops_before_writing(source, tmp_path, changes, message):
    _write(source / "invalid.json", {"x-knowledge": changes})
    output = tmp_path / "output"
    with pytest.raises(ValueError, match=message):
        operational_a.run(source, output, dry_run=False)
    assert not output.exists()


def test_duplicate_application_and_source_overwrite_are_rejected(source, tmp_path):
    with pytest.raises(ValueError, match="overwrite"):
        operational_a.run(source, source, dry_run=False)
    _write(source / "copy.json", {"id": "ledger", "x-knowledge": {}})
    with pytest.raises(ValueError, match="duplicate application ID"):
        operational_a.plan(source)


def test_checked_in_proposals_are_canonical(tmp_path):
    source = Path(os.environ.get("MOPPLE_MIGRATION_PROPOSALS") or "-")
    if not source.is_dir():
        pytest.skip("MOPPLE_MIGRATION_PROPOSALS does not name a folder of proposals")
    assert operational_a.plan(source)["counts"]["apps"] >= 11
    result = operational_a.run(source, tmp_path, dry_run=False)
    first_group = {"ledger", "hermes", "mercator", "cookhoard", "homehoard", "gamerhoard", "jobhunter", "drucker",
                   "prometheus", "pygmalion", "prospero"}
    for change in result["changes"]:
        file = change["file"]
        if Path(file).stem not in first_group:
            continue
        assert (tmp_path / file).read_text(encoding="utf-8") == (source / file).read_text(encoding="utf-8")
