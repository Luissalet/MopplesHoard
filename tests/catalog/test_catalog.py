import sqlite3
from contextlib import closing

import duckdb
import pytest

from mopple_hoard.catalog import SourceError, open_catalog


def _tables(source):
    return {table["name"]: table for table in source["tables"]}


def _columns(table):
    return {column["name"]: column for column in table["columns"]}


def test_sqlite_snapshot_profiles_and_filters_declared_schema(tmp_path):
    database = tmp_path / "source #é%.sqlite"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executescript("""
            CREATE TABLE parents (number INTEGER, region TEXT, PRIMARY KEY (region, number));
            CREATE TABLE rows (
                id INTEGER PRIMARY KEY,
                parent_number INTEGER,
                parent_region TEXT,
                distinct_95 INTEGER,
                distinct_below_95 INTEGER,
                empty TEXT,
                status TEXT,
                later_many TEXT,
                event_date TEXT,
                unclear_date TEXT,
                "private""field" TEXT,
                FOREIGN KEY (parent_region, parent_number) REFERENCES parents
            );
            CREATE TABLE unlisted (unused TEXT);
            CREATE VIEW "visible view" AS SELECT id, status FROM rows WHERE id < 10;
        """)
        connection.executemany(
            "INSERT INTO rows VALUES (?, 4, 'north', ?, ?, NULL, ?, ?, ?, ?, 'private')",
            (
                (index, index % 950, index % 949, "usual" if index < 1099 else "rare",
                 "x" if index < 1000 else str(index), "29/02/2024", "03/04/2025")
                for index in reversed(range(1100))
            ),
        )
    before = database.read_bytes()
    catalog = open_catalog(tmp_path / "mopple-data")
    declaration = {
        "engine": "sqlite",
        "path": f"{{DATA_DIR}}/{database.name}",
        "tables": ["rows", "parents", "visible view"],
        "hidden_columns": ['ROWS.Private"Field', "unlisted.unused"],
    }

    snapshot = catalog.register_source("fixture", declaration, source_data_dir=tmp_path)
    assert database.read_bytes() == before
    tables = _tables(snapshot)
    assert set(tables) == {"parents", "rows", "visible view"}
    assert tables["visible view"]["kind"] == "view"
    assert tables["visible view"]["sample_rows"] == 10
    assert tables["parents"]["primary_key"] == ["region", "number"]
    assert tables["rows"]["primary_key"] == ["id"]
    assert tables["rows"]["foreign_keys"] == [{
        "columns": ["parent_region", "parent_number"], "target_schema": "main",
        "target_table": "parents", "target_columns": ["region", "number"],
    }]
    assert tables["rows"]["sample_rows"] == 1000
    columns = _columns(tables["rows"])
    assert not columns["id"]["nullable"]
    assert 'private"field' not in columns
    assert columns["distinct_95"]["is_unique"] is True
    assert columns["distinct_95"]["distinct_ratio"] == .95
    assert columns["distinct_below_95"]["is_unique"] is False
    assert columns["distinct_below_95"]["distinct_ratio"] == .949
    assert columns["empty"]["distinct_ratio"] is None
    assert columns["empty"]["is_unique"] is False
    assert columns["empty"]["distinct_values"] == []
    assert columns["status"]["distinct_values"] == ["rare", "usual"]
    assert columns["later_many"]["distinct_count"] == 1
    assert columns["later_many"]["distinct_values"] is None
    assert columns["event_date"]["date_format"] == "%d/%m/%Y"
    assert columns["unclear_date"]["date_format"] is None
    data_dir = tmp_path / "mopple-data"
    assert open_catalog(data_dir).get_source("fixture") == snapshot
    assert catalog.register_source("fixture", declaration, source_data_dir=tmp_path)["tables"] == snapshot["tables"]
    database.unlink()
    assert catalog.get_source("fixture")["tables"] == snapshot["tables"]
    assert catalog.list_sources()[0]["source_id"] == "fixture"
    with closing(sqlite3.connect(data_dir / "mopple.db")) as connection:
        assert connection.execute("SELECT COUNT(*) FROM catalog_sources").fetchone() == (1,)
        assert connection.execute("SELECT COUNT(*) FROM catalog_tables").fetchone() == (3,)
        assert connection.execute("SELECT COUNT(*) FROM catalog_columns").fetchone() == (14,)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_duckdb_schema_and_native_values(tmp_path):
    database = tmp_path / "synthetic.duckdb"
    with closing(duckdb.connect(str(database))) as connection:
        connection.execute("""
            CREATE SCHEMA "Other";
            CREATE TABLE "Other".parents (region VARCHAR, number INTEGER, PRIMARY KEY (number, region));
            CREATE TABLE "Other".children (
                region VARCHAR, number INTEGER, dt DATE, happened TIMESTAMP, flags INTEGER[],
                FOREIGN KEY (number, region) REFERENCES "Other".parents(number, region)
            );
            INSERT INTO "Other".parents VALUES ('north', 2);
            INSERT INTO "Other".children VALUES ('north', 2, DATE '2024-12-17',
                TIMESTAMP '2024-12-17 01:02:03.123', [1, 2]);
            CREATE VIEW "Other".v AS SELECT dt, happened FROM "Other".children;
            CREATE TABLE main.unlisted (excluded BOOLEAN);
        """)
    before = database.read_bytes()
    catalog = open_catalog(tmp_path / "mopple")
    result = catalog.register_source("duck-fixture", {
        "engine": "duckdb", "path": str(database), "tables": ["other.parents", "other.children", "other.v"],
        "hidden_columns": ["Other.v.happened"],
    })
    assert database.read_bytes() == before
    tables = _tables(result)
    assert set(tables) == {"parents", "children", "v"}
    assert tables["parents"]["primary_key"] == ["number", "region"]
    assert tables["children"]["foreign_keys"] == [{
        "columns": ["number", "region"], "target_schema": "Other",
        "target_table": "parents", "target_columns": ["number", "region"],
    }]
    columns = _columns(tables["children"])
    assert columns["dt"]["date_format"] == "DATE"
    assert columns["happened"]["date_format"] == "TIMESTAMP"
    assert columns["dt"]["distinct_values"] == ["2024-12-17"]
    assert columns["flags"]["distinct_values"] == [[1, 2]]
    assert list(_columns(tables["v"])) == ["dt"]
    assert tables["v"]["schema"] == "Other"
    assert tables["v"]["kind"] == "view"
    assert catalog.get_source("duck-fixture") == result


def test_duckdb_view_cannot_read_outside_the_declared_source(tmp_path):
    database = tmp_path / "synthetic.duckdb"
    csv = tmp_path / "synthetic.csv"
    csv.write_text("external\nfixture\n", encoding="utf-8")
    with closing(duckdb.connect(str(database))) as connection:
        connection.execute(f"CREATE VIEW v AS SELECT * FROM read_csv_auto('{csv.as_posix()}')")
    catalog = open_catalog(tmp_path / "mopple")
    with pytest.raises(SourceError, match="disabled by configuration"):
        catalog.register_source("duck-fixture", {"engine": "duckdb", "path": str(database), "tables": ["v"]})
    assert catalog.list_sources() == []


def test_failed_registration_preserves_existing_snapshot(tmp_path):
    database = tmp_path / "source.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.executescript("""
            CREATE TABLE p (k INTEGER, hidden INTEGER, PRIMARY KEY (k, hidden));
            CREATE TABLE c (k INTEGER, p_hidden INTEGER, FOREIGN KEY (k, p_hidden) REFERENCES p(k, hidden));
            INSERT INTO p VALUES (123, 456);
            INSERT INTO c VALUES (123, 456);
        """)
    catalog = open_catalog(tmp_path / "mopple")
    declaration = {"engine": "sqlite", "path": str(database), "tables": ["p", "c"]}
    original = catalog.register_source("fixture", declaration)
    missing = tmp_path / "missing.sqlite"
    with pytest.raises(SourceError, match="Cannot open declared source"):
        catalog.register_source("fixture", dict(declaration, path=str(missing)))
    assert not missing.exists()
    with pytest.raises(SourceError, match="does not exist"):
        catalog.register_source("fixture", dict(declaration, tables=["p", "missing"]))
    assert catalog.get_source("fixture") == original

    replacement = catalog.register_source("fixture", dict(declaration, hidden_columns=["p.hidden"]))
    tables = _tables(replacement)
    assert tables["p"]["primary_key"] == []
    assert tables["c"]["foreign_keys"] == []
    assert "hidden" not in _columns(tables["p"])
    assert catalog.get_source("fixture") == replacement


def test_sqlite_source_connection_is_read_only(tmp_path, monkeypatch):
    database = tmp_path / "source.sqlite"
    connect = sqlite3.connect  # Retain the real driver for the source and Mopple databases.
    with closing(connect(database)) as source:
        source.execute("CREATE TABLE t (x INTEGER)")
    opened = []

    def observe_connect(path, **kwargs):
        connection = connect(path, **kwargs)
        if str(path).startswith("file:"):
            opened.append(path)
            try:
                with pytest.raises(sqlite3.OperationalError, match="readonly"):
                    connection.execute("CREATE TABLE must_fail (id INTEGER)")
            except BaseException:
                connection.close()
                raise
        return connection

    monkeypatch.setattr(sqlite3, "connect", observe_connect)
    catalog = open_catalog(tmp_path / "mopple")
    catalog.register_source("fixture", {"engine": "sqlite", "path": str(database), "tables": ["t"]})
    assert opened == [database.as_uri() + "?mode=ro"]


def test_duckdb_schema_can_share_the_database_name(tmp_path):
    database = tmp_path / "fixture.duckdb"
    with closing(duckdb.connect(str(database))) as connection:
        connection.execute("""
            CREATE SCHEMA fixture;
            CREATE TABLE fixture.main.entries (id INTEGER);
            CREATE TABLE fixture.fixture.entries (id INTEGER PRIMARY KEY);
            INSERT INTO fixture.main.entries VALUES (1);
            INSERT INTO fixture.fixture.entries VALUES (2);
        """)
    before = database.read_bytes()
    result = open_catalog(tmp_path / "mopple").register_source("fixture", {
        "engine": "duckdb", "path": str(database), "tables": ["fixture.entries", "entries"],
    })
    assert {table["schema"]: table["columns"][0]["distinct_values"] for table in result["tables"]} == {
        "fixture": [2], "main": [1],
    }
    assert database.read_bytes() == before
