"""Persist declaration snapshots in Mopple's own SQLite database."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from pydantic import TypeAdapter

from .manifest import CatalogDeclaration, SourceId, resolve_source_path
from .profile import encode_json
from .source import SourceError, inspect_source

_SOURCE_ID = TypeAdapter(SourceId)
_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS catalog_sources (
    source_id TEXT PRIMARY KEY NOT NULL,
    engine TEXT NOT NULL CHECK (engine IN ('sqlite', 'duckdb')),
    path TEXT NOT NULL,
    declared_path TEXT NOT NULL,
    declared_tables TEXT NOT NULL,
    hidden_columns TEXT NOT NULL,
    profiled_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_tables (
    source_id TEXT NOT NULL REFERENCES catalog_sources(source_id) ON DELETE CASCADE,
    schema_name TEXT NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('table', 'view')),
    sample_rows INTEGER NOT NULL,
    primary_key TEXT NOT NULL,
    foreign_keys TEXT NOT NULL,
    PRIMARY KEY (source_id, schema_name, name)
);
CREATE TABLE IF NOT EXISTS catalog_columns (
    source_id TEXT NOT NULL,
    schema_name TEXT NOT NULL,
    table_name TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    name TEXT NOT NULL,
    data_type TEXT NOT NULL,
    nullable INTEGER NOT NULL,
    non_null_count INTEGER NOT NULL,
    distinct_count INTEGER NOT NULL,
    distinct_ratio REAL,
    is_unique INTEGER NOT NULL,
    date_format TEXT,
    distinct_values TEXT,
    PRIMARY KEY (source_id, schema_name, table_name, ordinal),
    FOREIGN KEY (source_id, schema_name, table_name)
        REFERENCES catalog_tables(source_id, schema_name, name) ON DELETE CASCADE
);
COMMIT;
"""


class Catalog:
    def __init__(self, path: Path):
        self._path = path

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def register_source(
        self, source_id: str, declaration: CatalogDeclaration | dict, *, source_data_dir: str | Path | None = None,
    ) -> dict:
        """Compile a declared source and replace its catalog snapshot after success."""
        source_id = _SOURCE_ID.validate_python(source_id, strict=True)
        declaration = CatalogDeclaration.model_validate(declaration)
        try:
            path = resolve_source_path(declaration, source_data_dir)
            if not path.is_file():
                raise SourceError("Source path must identify a database file")
            if path.samefile(self._path):
                raise SourceError("Source path points to the catalog's own database")
        except OSError as exc:
            raise SourceError(f"Cannot open declared source: {exc}") from exc

        relations = inspect_source(path, declaration)
        source = {
            "source_id": source_id,
            "engine": declaration.engine,
            "path": str(path),
            "declared_path": declaration.path,
            "declared_tables": declaration.tables,
            "hidden_columns": declaration.hidden_columns,
            "profiled_at": datetime.now(timezone.utc).isoformat(),
        }
        source_row = dict(source, declared_tables=encode_json(declaration.tables),
                          hidden_columns=encode_json(declaration.hidden_columns))
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM catalog_sources WHERE source_id = ?", (source_id,))
            connection.execute(
                """INSERT INTO catalog_sources
                   (source_id, engine, path, declared_path, declared_tables, hidden_columns, profiled_at)
                   VALUES (:source_id, :engine, :path, :declared_path, :declared_tables, :hidden_columns, :profiled_at)""",
                source_row,
            )
            for table in relations:
                context = {"source_id": source_id, "schema": table["schema"], "table_name": table["name"]}
                connection.execute(
                    """INSERT INTO catalog_tables
                       (source_id, schema_name, name, kind, sample_rows, primary_key, foreign_keys)
                       VALUES (:source_id, :schema, :name, :kind, :sample_rows, :primary_key, :foreign_keys)""",
                    dict(table, source_id=source_id, primary_key=encode_json(table["primary_key"]),
                         foreign_keys=encode_json(table["foreign_keys"])),
                )
                connection.executemany(
                    """INSERT INTO catalog_columns
                       (source_id, schema_name, table_name, ordinal, name, data_type, nullable,
                        non_null_count, distinct_count, distinct_ratio, is_unique, date_format, distinct_values)
                       VALUES (:source_id, :schema, :table_name, :ordinal, :name, :data_type, :nullable,
                               :non_null_count, :distinct_count, :distinct_ratio, :is_unique, :date_format,
                               :distinct_values)""",
                    (
                        dict(column, **context, distinct_values=encode_json(column["distinct_values"])
                             if column["distinct_values"] is not None else None)
                        for column in table["columns"]
                    ),
                )
        return dict(source, tables=relations)

    def list_sources(self) -> list[dict]:
        with closing(self._connect()) as connection:
            return [_source_row(row) for row in connection.execute(
                "SELECT * FROM catalog_sources ORDER BY source_id"
            )]

    def get_source(self, source_id: str) -> dict | None:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                "SELECT * FROM catalog_sources WHERE source_id = ?", (source_id,)
            ).fetchone()
            if row is None:
                return None
            tables = {}
            for table in connection.execute(
                """SELECT schema_name AS schema, name, kind, sample_rows, primary_key, foreign_keys
                   FROM catalog_tables WHERE source_id = ? ORDER BY schema_name, name""",
                (source_id,),
            ):
                tables[table["schema"], table["name"]] = dict(
                    table, primary_key=json.loads(table["primary_key"]),
                    foreign_keys=json.loads(table["foreign_keys"]), columns=[],
                )
            for column in connection.execute(
                """SELECT schema_name, table_name, ordinal, name, data_type, nullable,
                          non_null_count, distinct_count, distinct_ratio, is_unique, date_format, distinct_values
                   FROM catalog_columns WHERE source_id = ? ORDER BY schema_name, table_name, ordinal""",
                (source_id,),
            ):
                entry = dict(column)
                key = (entry.pop("schema_name"), entry.pop("table_name"))
                entry["nullable"] = bool(entry["nullable"])
                entry["is_unique"] = bool(entry["is_unique"])
                if entry["distinct_values"] is not None:
                    entry["distinct_values"] = json.loads(entry["distinct_values"])
                tables[key]["columns"].append(entry)
            return dict(_source_row(row), tables=list(tables.values()))


def _source_row(row: sqlite3.Row) -> dict:
    return dict(row, declared_tables=json.loads(row["declared_tables"]),
                hidden_columns=json.loads(row["hidden_columns"]))


def open_catalog(data_dir: str | Path) -> Catalog:
    """Open or initialize the catalog tables in <data_dir>/mopple.db."""
    data_dir = Path(data_dir).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    catalog = Catalog(data_dir / "mopple.db")
    with closing(catalog._connect()) as connection:
        connection.executescript(_SCHEMA)
    return catalog
