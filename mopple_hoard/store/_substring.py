"""The trigram indexes behind ``match: "substring"``, built the first time someone asks for them.

A trigram index finds a word inside any token (``agent`` in ``multiagent``), but it takes about four times the
size of the text it indexes and every later write pays for it, so it is not built by a migration. The migration
only records its state in ``text_indexes``; ``start`` builds it in a thread of its own:

1. In one short write: the two indexes (``items_tri(title, text)``, ``chunks_tri(text)``) and the triggers that
   keep them in step with ``items`` and ``chunks``, from that moment on.
2. In short writes of ``BATCH`` rows: every row written before, skipping the ones a trigger already indexed. A
   writer waits at most one batch. A build cut short (the process stopped) goes on where it was when asked again.
3. ``ready``: the state the recall checks before it reads them.

``status`` tells the state (``absent``, ``building``, ``ready`` or ``failed``) and how far the build went.
"""

from __future__ import annotations

import threading
import traceback
from time import perf_counter

from ._records import instant

NAME = "substring"
BATCH = 2000
_TABLES = (("items", "items_tri", ("title", "text")), ("chunks", "chunks_tri", ("text",)))
_RUNNING: set[str] = set()
_LOCK = threading.Lock()


class SubstringIndexNotReady(RuntimeError):
    """``match: "substring"`` was asked before its index was built; the build has started. Carries ``status``."""

    def __init__(self, status: dict):
        self.status = status
        done = status.get("rows_done") or 0
        total = status.get("rows_total") or 0
        super().__init__(f"The substring index is {status.get('state')} ({done} of {total} rows); try again shortly")


def status(conn) -> dict:
    row = conn.execute("SELECT * FROM text_indexes WHERE name = ?", (NAME,)).fetchone()
    if row is None:
        return {"state": "absent"}
    return {key: row[key] for key in ("state", "rows_done", "rows_total", "started_at", "finished_at", "seconds",
                                      "error") if row[key] is not None}


def ready(conn) -> bool:
    return conn.execute("SELECT 1 FROM text_indexes WHERE name = ? AND state = 'ready'", (NAME,)).fetchone() is not None


def _create(conn) -> None:
    for table, index, columns in _TABLES:
        fields = ", ".join(columns)
        values = ", ".join(f"new.{column}" for column in columns)
        conn.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS {index} USING fts5({fields}, "
                     "tokenize='trigram remove_diacritics 1')")
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {index}_insert AFTER INSERT ON {table} BEGIN
                         INSERT INTO {index}(rowid, {fields}) VALUES (new.rowid, {values}); END""")
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {index}_update AFTER UPDATE OF {fields} ON {table} BEGIN
                         DELETE FROM {index} WHERE rowid = old.rowid;
                         INSERT INTO {index}(rowid, {fields}) VALUES (new.rowid, {values}); END""")
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {index}_delete AFTER DELETE ON {table} BEGIN
                         DELETE FROM {index} WHERE rowid = old.rowid; END""")


def build(store) -> dict:
    """Build the indexes now, in this thread (or finish a build cut short); returns the final status."""
    started = perf_counter()
    with store._transaction(write=True) as conn:
        current = status(conn)
        if current["state"] == "ready":
            return current
        _create(conn)
        total = sum(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table, _, _ in _TABLES)
        conn.execute("""INSERT INTO text_indexes(name, state, rows_done, rows_total, started_at)
                        VALUES (?, 'building', 0, ?, ?)
                        ON CONFLICT(name) DO UPDATE SET state = 'building', rows_total = excluded.rows_total,
                          started_at = COALESCE(text_indexes.started_at, excluded.started_at), error = NULL""",
                     (NAME, total, instant()))
    try:
        done = 0
        for table, index, columns in _TABLES:
            fields = ", ".join(columns)
            last = 0
            while True:
                with store._transaction(write=True) as conn:
                    rowids = [row[0] for row in conn.execute(
                        f"SELECT rowid FROM {table} WHERE rowid > ? ORDER BY rowid LIMIT ?", (last, BATCH))]
                    if not rowids:
                        break
                    last = rowids[-1]
                    conn.execute(f"""INSERT INTO {index}(rowid, {fields})
                                     SELECT t.rowid, {', '.join('t.' + c for c in columns)} FROM {table} AS t
                                     WHERE t.rowid BETWEEN ? AND ?
                                       AND NOT EXISTS (SELECT 1 FROM {index} WHERE {index}.rowid = t.rowid)""",
                                 (rowids[0], last))
                    done += len(rowids)
                    conn.execute("UPDATE text_indexes SET rows_done = ? WHERE name = ?", (done, NAME))
        with store._transaction(write=True) as conn:
            conn.execute("""UPDATE text_indexes SET state = 'ready', rows_done = rows_total, finished_at = ?,
                            seconds = ? WHERE name = ?""", (instant(), round(perf_counter() - started, 3), NAME))
            return status(conn)
    except Exception as exc:
        with store._transaction(write=True) as conn:
            conn.execute("UPDATE text_indexes SET state = 'failed', error = ? WHERE name = ?",
                         (f"{type(exc).__name__}: {exc}"[:300], NAME))
        raise


def start(store) -> None:
    """Build the indexes in a thread of their own, unless this process is already building them."""
    key = str(store.path)
    with _LOCK:
        if key in _RUNNING:
            return
        _RUNNING.add(key)

    def run():
        try:
            build(store)
        except Exception:                                   # the state says failed; the log keeps the reason
            traceback.print_exc()
        finally:
            with _LOCK:
                _RUNNING.discard(key)

    threading.Thread(target=run, name="mopple-substring-index", daemon=True).start()
