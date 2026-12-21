"""Store migrations, applied independently of the other SQLite users."""

from sqlite3 import Connection, complete_statement

from . import _impact
from ._revisions import SCHEMA as REVISION_EDGES

from ._vector_index import _PAGE_SIZE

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


def _vector_pages(table: str) -> str:
    def mark(row):
        return f"""
            INSERT INTO vector_index_pages(model, dim, vector_table, page, revision)
            VALUES ({row}.model, {row}.dim, '{table}', {row}.rowid / {_PAGE_SIZE}, 1)
            ON CONFLICT(model, dim, vector_table, page) DO UPDATE SET revision = revision + 1;
        """

    return f"""
        INSERT INTO vector_index_pages(model, dim, vector_table, page, revision)
        SELECT DISTINCT model, dim, '{table}', rowid / {_PAGE_SIZE}, 1 FROM {table};
        CREATE TRIGGER {table}_mark_insert AFTER INSERT ON {table} BEGIN
            {mark('new')}
        END;
        CREATE TRIGGER {table}_mark_delete AFTER DELETE ON {table} BEGIN
            {mark('old')}
        END;
        CREATE TRIGGER {table}_mark_update AFTER UPDATE OF vector, item_uri, model, dim, rowid, _rowid_, oid
        ON {table} BEGIN
            {mark('old')}
            {mark('new')}
        END;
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
    (6, REVISION_EDGES),
)

#: The version a development build gave the ensured schema for a while; a store that recorded it is accepted.
ENSURED_AS = 5
#: Schema outside the numbered migrations, created when missing every time a store is opened (each statement is
#: idempotent): the freshness of an app's copy (its newest item in a scope) in one index lookup, and the state of
#: the text indexes built on demand (the trigram index of match=substring, see _substring). Only their state is
#: created here: the trigram indexes cost too much to build for every store.
ENSURED = """
        CREATE TABLE IF NOT EXISTS darwin_workspace (
            id INTEGER PRIMARY KEY CHECK(id=1),
            profile TEXT NOT NULL,
            layout TEXT NOT NULL,
            revision INTEGER NOT NULL,
            indexed INTEGER NOT NULL DEFAULT 0,
            row_count INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS darwin_rows (
            dataset TEXT NOT NULL,
            rid INTEGER NOT NULL,
            payload TEXT NOT NULL,
            PRIMARY KEY(dataset, rid)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS personal_refresh (
            app TEXT PRIMARY KEY,
            receipts TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS items_origin_recorded ON items(origin_app, sphere, project, world, recorded_from);
        CREATE INDEX IF NOT EXISTS items_recorded ON items(recorded_from, uri);
        CREATE TABLE IF NOT EXISTS text_indexes (
            name TEXT PRIMARY KEY,
            state TEXT NOT NULL CHECK (state IN ('building', 'ready', 'failed')),
            rows_done INTEGER NOT NULL DEFAULT 0,
            rows_total INTEGER NOT NULL DEFAULT 0,
            started_at TEXT,
            finished_at TEXT,
            seconds REAL,
            error TEXT
        );
"""


_VECTOR_INDEX = """
        CREATE TABLE vector_index_pages (
            model TEXT NOT NULL,
            dim INTEGER NOT NULL,
            vector_table TEXT NOT NULL,
            page INTEGER NOT NULL,
            revision INTEGER NOT NULL,
            PRIMARY KEY (model, dim, vector_table, page)
        ) WITHOUT ROWID;
""" + _vector_pages("item_vecs") + _vector_pages("chunk_vecs")


def _run(sql: str, name: str, conn: Connection) -> None:
    statement = ""
    for line in sql.splitlines(keepends=True):
        statement += line
        if complete_statement(statement):
            conn.execute(statement)
            statement = ""
    if statement.strip():
        raise RuntimeError(f"Incomplete store migration {name}")


def migrate(conn: Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS store_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    applied = {row["version"] for row in conn.execute("SELECT version FROM store_migrations")}
    known = {version for version, _ in MIGRATIONS}
    if applied - known == {ENSURED_AS}:
        # A development build recorded the ensured schema as this numbered migration: the same objects, kept.
        conn.execute("DELETE FROM store_migrations WHERE version = ?", (ENSURED_AS,))
        applied.discard(ENSURED_AS)
    if not applied <= known:
        raise RuntimeError("The store database was migrated by a newer version")
    for version, sql in MIGRATIONS:
        if version in applied:
            continue
        _run(sql, str(version), conn)
        conn.execute("INSERT INTO store_migrations(version) VALUES (?)", (version,))
    _run(ENSURED, "ensured", conn)
    _run(_impact.INDEXES, "impact indexes", conn)
    if 2 in known and conn.execute("SELECT 1 FROM sqlite_schema WHERE name = ?", ("vector_index_pages",)).fetchone() is None:
        _run(_VECTOR_INDEX, "vector index", conn)
