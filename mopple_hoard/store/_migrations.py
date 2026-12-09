"""Store migrations, applied independently of the other SQLite users."""

from sqlite3 import Connection, complete_statement

_PROVENANCE = """
    by_app TEXT NOT NULL,
    source_uri TEXT NOT NULL REFERENCES sources(uri),
    created_at TEXT NOT NULL,
    recorded_from TEXT NOT NULL,
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    CHECK (valid_to IS NULL OR valid_from < valid_to)
"""
_SCOPE = """
    sphere TEXT NOT NULL CHECK (sphere IN ('personal', 'work', 'freelance')),
    project TEXT NOT NULL,
    world TEXT NOT NULL
"""


def _fts(table: str, *columns: str) -> str:
    index = f"{table}_fts"
    fields = ", ".join(columns)
    values = ", ".join(f"new.{column}" for column in columns)
    return f"""
        CREATE VIRTUAL TABLE {index} USING fts5({fields}, tokenize='unicode61 remove_diacritics 2');
        INSERT INTO {index}(rowid, {fields}) SELECT rowid, {fields} FROM {table};
        CREATE TRIGGER {table}_fts_insert AFTER INSERT ON {table} BEGIN
            INSERT INTO {index}(rowid, {fields}) VALUES (new.rowid, {values});
        END;
        CREATE TRIGGER {table}_fts_update AFTER UPDATE OF {fields} ON {table} BEGIN
            DELETE FROM {index} WHERE rowid = old.rowid;
            INSERT INTO {index}(rowid, {fields}) VALUES (new.rowid, {values});
        END;
        CREATE TRIGGER {table}_fts_delete AFTER DELETE ON {table} BEGIN
            DELETE FROM {index} WHERE rowid = old.rowid;
        END;
    """


def _vectors(table: str, parent: str) -> str:
    return f"""
        CREATE TABLE {table} (
            uri TEXT PRIMARY KEY,
            item_uri TEXT NOT NULL REFERENCES {parent}(uri) ON DELETE CASCADE,
            model TEXT NOT NULL,
            dim INTEGER NOT NULL CHECK (dim > 0),
            vector BLOB NOT NULL CHECK (length(vector) = dim * 4),
            {_PROVENANCE},
            UNIQUE (item_uri, model, dim)
        );
        CREATE INDEX {table}_space ON {table}(model, dim, item_uri);
    """


MIGRATIONS = (
    (1, f"""
        CREATE TABLE sources (
            uri TEXT PRIMARY KEY,
            payload TEXT NOT NULL,
            {_PROVENANCE},
            UNIQUE (by_app, payload)
        );
        CREATE TABLE items (
            uri TEXT PRIMARY KEY,
            origin_app TEXT NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            text TEXT NOT NULL,
            meta TEXT NOT NULL,
            silenced_at TEXT,
            {_SCOPE},
            {_PROVENANCE}
        );
        CREATE INDEX items_visibility ON items(sphere, project, world, silenced_at, valid_from);
        CREATE TABLE edges (
            uri TEXT PRIMARY KEY,
            from_uri TEXT NOT NULL,
            to_uri TEXT NOT NULL,
            rel TEXT NOT NULL,
            from_label TEXT NOT NULL,
            to_label TEXT NOT NULL,
            {_SCOPE},
            {_PROVENANCE},
            UNIQUE (from_uri, to_uri, rel, sphere, project, world)
        );
        CREATE INDEX edges_to ON edges(to_uri, sphere, project, world, valid_from);
        CREATE TABLE facts (
            uri TEXT PRIMARY KEY,
            entity_uri TEXT NOT NULL,
            attribute TEXT NOT NULL,
            value TEXT NOT NULL,
            evidence TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('proposed', 'ratified', 'superseded')),
            supersedes TEXT REFERENCES facts(uri),
            recorded_to TEXT,
            {_SCOPE},
            {_PROVENANCE},
            CHECK (recorded_to IS NULL OR recorded_from < recorded_to)
        );
        CREATE INDEX facts_time ON facts(entity_uri, sphere, project, world, attribute,
                                         recorded_to, valid_from);
        CREATE TABLE documents (
            uri TEXT PRIMARY KEY REFERENCES items(uri),
            revision TEXT NOT NULL,
            {_PROVENANCE}
        );
        CREATE TABLE chunks (
            uri TEXT PRIMARY KEY,
            document_uri TEXT NOT NULL REFERENCES documents(uri),
            ordinal INTEGER NOT NULL,
            locator TEXT NOT NULL,
            text TEXT NOT NULL,
            {_PROVENANCE},
            UNIQUE (document_uri, locator)
        );
    """),
    (2, _fts("items", "title", "text") + _fts("chunks", "text")
        + _vectors("item_vecs", "items") + _vectors("chunk_vecs", "chunks")),
    (3, f"""
        CREATE TABLE usage (
            uri TEXT PRIMARY KEY,
            actor TEXT NOT NULL,
            item_uri TEXT NOT NULL,
            action TEXT NOT NULL,
            context TEXT NOT NULL,
            {_PROVENANCE}
        );
        CREATE INDEX usage_item ON usage(item_uri, action, recorded_from);
        CREATE TABLE shelves (
            uri TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            items TEXT NOT NULL DEFAULT '[]',
            query TEXT,
            {_SCOPE},
            {_PROVENANCE}
        );
        CREATE TABLE outbox_seen (
            uri TEXT PRIMARY KEY,
            key TEXT NOT NULL,
            operation TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            result TEXT NOT NULL,
            {_PROVENANCE},
            UNIQUE (by_app, key)
        );
    """),
    # Recall checks whether many known items pass its filter (search by meaning, graph neighbors). The filtered
    # columns sit after the text of an item, so each check read the whole row; with them all in one index next to
    # the uri the check reads the index alone, about three times faster on a large store.
    (4, """
        CREATE INDEX items_recall_filter ON items(uri, sphere, project, world, silenced_at, valid_from, valid_to,
                                                  kind, origin_app);
    """),
)


def migrate(conn: Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS store_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    applied = {row["version"] for row in conn.execute("SELECT version FROM store_migrations")}
    known = {version for version, _ in MIGRATIONS}
    if not applied <= known:
        raise RuntimeError("The store database was migrated by a newer version")
    for version, sql in MIGRATIONS:
        if version in applied:
            continue
        statement = ""
        for line in sql.splitlines(keepends=True):
            statement += line
            if complete_statement(statement):
                conn.execute(statement)
                statement = ""
        if statement.strip():
            raise RuntimeError(f"Incomplete store migration {version}")
        conn.execute("INSERT INTO store_migrations(version) VALUES (?)", (version,))
