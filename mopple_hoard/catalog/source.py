"""Read declared relations and profiles from one read-only database snapshot."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from .manifest import CatalogDeclaration, fold_identifier as _fold
from .profile import DISTINCT_LIMIT, SAMPLE_LIMIT, categorical_values, profile_column

class SourceError(ValueError):
    """A declaration could not be cataloged."""


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


@dataclass
class Relation:
    schema: str
    name: str
    kind: str
    columns: list[dict] = field(default_factory=list)
    primary_key: list[str] = field(default_factory=list)
    foreign_keys: list[dict] = field(default_factory=list)

    @property
    def qualified_name(self) -> str:
        return f"{self.schema}.{self.name}"

    def visible_columns(self, hidden: set[str]) -> list[dict]:
        prefixes = (self.name, self.qualified_name)
        return [
            column for column in self.columns
            if not any(_fold(f"{prefix}.{column['name']}") in hidden for prefix in prefixes)
        ]


def _selected_relations(available: list[Relation], declaration: CatalogDeclaration) -> list[Relation]:
    matches = {}
    for relation in available:
        names = [relation.name] if relation.schema == "main" else []
        if declaration.engine == "duckdb":
            names.append(relation.qualified_name)
        for name in names:
            matches.setdefault(_fold(name), set()).add((relation.schema, relation.name))
    available_by_key = {(relation.schema, relation.name): relation for relation in available}
    selected = {}
    for name in declaration.tables:
        candidates = matches.get(_fold(name))
        if not candidates:
            raise SourceError(f"Declared table or view {name!r} does not exist")
        if len(candidates) != 1:
            raise SourceError(f"Declared table or view {name!r} is ambiguous")
        key = next(iter(candidates))
        if key in selected:
            raise SourceError(f"Declared table or view {name!r} identifies an already declared relation")
        selected[key] = available_by_key[key]
    return [selected[key] for key in sorted(selected)]


def _sqlite_schema(connection, declaration: CatalogDeclaration) -> list[Relation]:
    available = [
        Relation(schema, name, kind if kind == "view" else "table")
        for schema, name, kind in connection.execute(
            """SELECT schema, name, type FROM pragma_table_list
               WHERE schema = 'main' AND type IN ('table', 'view', 'virtual')
               AND substr(lower(name), 1, 7) <> 'sqlite_'"""
        )
    ]
    relations = _selected_relations(available, declaration)
    for relation in relations:
        rows = connection.execute(
            """SELECT cid, name, type, "notnull", pk FROM pragma_table_xinfo(?, 'main')
               WHERE hidden <> 1 ORDER BY cid""",
            (relation.name,),
        ).fetchall()
        key = sorted((position, name) for _, name, _, _, position in rows if position)
        relation.primary_key = [name for _, name in key]
        rowid_alias = None
        if len(key) == 1 and not connection.execute(
            "SELECT 1 FROM pragma_index_list(?, 'main') WHERE origin = 'pk'", (relation.name,)
        ).fetchone():
            rowid_alias = key[0][1]
        relation.columns = [
            {"ordinal": ordinal, "name": name, "data_type": kind,
             "nullable": not bool(required or name == rowid_alias)}
            for ordinal, name, kind, required, _ in rows
        ]
        keys = {}
        for identifier, table, column, target in connection.execute(
            """SELECT id, "table", "from", "to" FROM pragma_foreign_key_list(?, 'main')
               ORDER BY id, seq""",
            (relation.name,),
        ):
            entry = keys.setdefault(identifier, {
                "columns": [], "target_schema": "main", "target_table": table, "target_columns": [],
            })
            entry["columns"].append(column)
            entry["target_columns"].append(target)
        relation.foreign_keys = list(keys.values())
    return relations


def _duckdb_schema(connection, declaration: CatalogDeclaration) -> list[Relation]:
    available = [
        Relation(*row) for row in connection.execute(
            """SELECT schema_name, table_name, 'table' FROM duckdb_tables()
               WHERE database_name = current_database() AND NOT internal AND NOT temporary
               UNION ALL
               SELECT schema_name, view_name, 'view' FROM duckdb_views()
               WHERE database_name = current_database() AND NOT internal AND NOT temporary"""
        ).fetchall()
    ]
    relations = _selected_relations(available, declaration)
    for relation in relations:
        params = [relation.schema, relation.name]
        relation.columns = [
            {"ordinal": index - 1, "name": name, "data_type": kind, "nullable": nullable}
            for index, name, kind, nullable in connection.execute(
                """SELECT column_index, column_name, data_type, is_nullable FROM duckdb_columns()
                   WHERE database_name = current_database() AND schema_name = ? AND table_name = ?
                   ORDER BY column_index""",
                params,
            ).fetchall()
        ]
        for kind, columns, target, target_columns in connection.execute(
            """SELECT constraint_type, constraint_column_names, referenced_table, referenced_column_names
               FROM duckdb_constraints() WHERE database_name = current_database()
               AND schema_name = ? AND table_name = ? AND constraint_type IN ('PRIMARY KEY', 'FOREIGN KEY')
               ORDER BY constraint_index""",
            params,
        ).fetchall():
            if kind == "PRIMARY KEY":
                relation.primary_key = columns
            else:
                # DuckDB currently supports declared foreign keys within the same schema.
                relation.foreign_keys.append({
                    "columns": columns, "target_schema": relation.schema,
                    "target_table": target, "target_columns": target_columns,
                })
    return relations


def _visible_keys(relations: list[Relation], hidden: set[str]) -> dict:
    by_name = {(_fold(relation.schema), _fold(relation.name)): relation for relation in relations}
    visible = {
        (relation.schema, relation.name): {_fold(column["name"]): column["name"]
                                          for column in relation.visible_columns(hidden)}
        for relation in relations
    }
    keys = {}
    for relation in relations:
        relation_key = (relation.schema, relation.name)
        own_columns = visible[relation_key]
        primary = relation.primary_key if all(_fold(name) in own_columns for name in relation.primary_key) else []
        foreign = []
        for key in relation.foreign_keys:
            target = by_name.get((_fold(key["target_schema"]), _fold(key["target_table"])))
            if target is None or any(_fold(name) not in own_columns for name in key["columns"]):
                continue
            names = key["target_columns"]
            if names and all(name is None for name in names):
                names = target.primary_key  # SQLite REFERENCES <table> uses that table's PK.
            target_columns = visible[target.schema, target.name]
            if len(names) == len(key["columns"]) and all(
                name is not None and _fold(name) in target_columns for name in names
            ):
                foreign.append({
                    "columns": [own_columns[_fold(name)] for name in key["columns"]],
                    "target_schema": target.schema, "target_table": target.name,
                    "target_columns": [target_columns[_fold(name)] for name in names],
                })
        keys[relation_key] = (primary, foreign)
    return keys


def _profile(connection, declaration: CatalogDeclaration, relations: list[Relation]) -> list[dict]:
    hidden = {_fold(name) for name in declaration.hidden_columns}
    keys = _visible_keys(relations, hidden)
    database_prefix = ""
    if declaration.engine == "duckdb":
        database = connection.execute("SELECT current_database()").fetchone()[0]
        database_prefix = f"{_quote(database)}."
    result = []
    for relation in relations:
        columns = relation.visible_columns(hidden)
        primary, foreign = keys[relation.schema, relation.name]
        rows = []
        if columns:
            qualified = f"{database_prefix}{_quote(relation.schema)}.{_quote(relation.name)}"
            names = [column["name"] for column in columns]
            select = {name: f"src.{_quote(name)}" for name in names}
            order = dict.fromkeys(primary + names)
            if declaration.engine == "sqlite":
                order_exprs = {name: f"{expr} COLLATE BINARY" for name, expr in select.items()}
            else:
                order_exprs = {
                    column["name"]: select[column["name"]] + (
                        ' COLLATE "binary"' if column["data_type"] == "VARCHAR" else ""
                    )
                    for column in columns
                }
            ordering = ", ".join(f"{order_exprs[name]} ASC NULLS LAST" for name in order)
            rows = connection.execute(
                f"SELECT {', '.join(select.values())} FROM {qualified} AS src ORDER BY {ordering} LIMIT ?",
                (SAMPLE_LIMIT,),
            ).fetchall()
        for index, column in enumerate(columns):
            name, declared_type = column["name"], column["data_type"]
            profile = profile_column([row[index] for row in rows], name, declared_type)
            values = None
            if profile["distinct_count"] <= DISTINCT_LIMIT:
                identifier = order_exprs[name]
                probe = connection.execute(
                    f"SELECT DISTINCT {identifier} FROM {qualified} AS src "
                    f"WHERE {select[name]} IS NOT NULL LIMIT ?",
                    (DISTINCT_LIMIT + 1,),
                ).fetchall()
                values = categorical_values([row[0] for row in probe])
            column.update(profile, distinct_values=values)
        result.append({
            "schema": relation.schema, "name": relation.name, "kind": relation.kind, "sample_rows": len(rows),
            "primary_key": primary, "foreign_keys": foreign, "columns": columns,
        })
    return result


def inspect_source(path: Path, declaration: CatalogDeclaration) -> list[dict]:
    if declaration.engine == "sqlite":
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
                connection.execute("PRAGMA query_only = ON")
                connection.execute("PRAGMA trusted_schema = OFF")
                connection.execute("BEGIN")
                return _profile(connection, declaration, _sqlite_schema(connection, declaration))
        except sqlite3.Error as exc:
            raise SourceError(f"Cannot catalog SQLite source: {exc}") from exc

    try:
        import duckdb
    except ImportError as exc:
        raise SourceError("Cataloging a DuckDB source requires the duckdb Python package") from exc
    try:
        with closing(duckdb.connect(str(path), read_only=True, config={
            "enable_external_access": False,
            "autoload_known_extensions": False,
            "autoinstall_known_extensions": False,
        })) as connection:
            connection.execute("BEGIN TRANSACTION")
            return _profile(connection, declaration, _duckdb_schema(connection, declaration))
    except duckdb.Error as exc:
        raise SourceError(f"Cannot catalog DuckDB source: {exc}") from exc
