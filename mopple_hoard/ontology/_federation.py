"""One read-only place to ask several declared databases at once.

SQLite sources are attached to an empty in-memory database, each under its source id. An authorizer lets a statement
read only the tables and columns the catalog lists, so hidden columns and undeclared tables cannot be reached, and
nothing can be written, attached or configured. A statement stops at a row limit and at a time limit.
"""

from __future__ import annotations

import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

ROW_LIMIT = 100
TIME_LIMIT_S = 8.0
_ALIAS = re.compile(r"[^0-9a-zA-Z_]")
_FIRST = re.compile(r"^\s*(?:--[^\n]*\n|/\*.*?\*/|\s)*(select|with)\b", re.I | re.S)


class QueryError(ValueError):
    """The statement was refused or failed; the message says why in words the writer of the SQL can act on."""


def alias(source_id: str) -> str:
    name = _ALIAS.sub("_", str(source_id))
    return name if name[:1].isalpha() or name[:1] == "_" else "s_" + name


def allowed(sources: list[dict]) -> dict[str, dict[str, set[str]]]:
    """alias -> table (folded) -> columns (folded) the catalog shows."""
    out: dict[str, dict[str, set[str]]] = {}
    for source in sources:
        tables = out.setdefault(alias(source["source_id"]), {})
        for table in source["tables"]:
            tables[table["name"].casefold()] = {c["name"].casefold() for c in table["columns"]}
    return out


def _authorizer(permitted: dict[str, dict[str, set[str]]]):
    ok, deny = sqlite3.SQLITE_OK, sqlite3.SQLITE_DENY

    def check(action, first, second, database, _trigger):
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
            return ok
        if action == sqlite3.SQLITE_READ:
            if database in (None, "temp", "main"):       # the empty database of the session: only names a WITH made
                return deny if str(first or "").casefold().startswith("sqlite_") else ok
            columns = permitted.get(database or "", {}).get(str(first or "").casefold())
            if columns is None:
                return deny
            return ok if not second or str(second).casefold() in columns else deny
        return deny

    return check


def run(sources: list[dict], sql: str, *, row_limit: int = ROW_LIMIT, time_limit_s: float = TIME_LIMIT_S,
        tables_shown: set[tuple[str, str]] | None = None) -> dict:
    """Run one SELECT over the declared SQLite sources. ``tables_shown`` narrows what may be read to (alias, table)
    pairs. Returns ``{columns, rows, truncated, ms}``."""
    statement = str(sql or "").strip().rstrip(";").strip()
    if not _FIRST.match(statement):
        raise QueryError("Only one SELECT statement can be run.")
    if ";" in statement:
        raise QueryError("Run one statement at a time.")
    usable = [s for s in sources if s["engine"] == "sqlite"]
    if not usable:
        raise QueryError("No declared SQLite source to ask.")
    permitted = allowed(usable)
    if tables_shown is not None:
        permitted = {a: {t: c for t, c in tables.items() if (a, t) in tables_shown} for a, tables in permitted.items()}
    started = time.monotonic()
    with closing(sqlite3.connect("file::memory:?cache=private", uri=True)) as conn:
        for source in usable:
            path = Path(source["path"])
            if not path.is_file():
                raise QueryError(f"The database of {source['source_id']} is not where it was declared.")
            conn.execute(f"ATTACH DATABASE ? AS {alias(source['source_id'])}", (path.as_uri() + "?mode=ro",))
        conn.execute("PRAGMA query_only = ON")
        conn.set_authorizer(_authorizer(permitted))
        conn.set_progress_handler(lambda: 1 if time.monotonic() - started > time_limit_s else 0, 20000)
        try:
            cursor = conn.execute(statement)
            rows = cursor.fetchmany(row_limit + 1)
        except sqlite3.OperationalError as exc:
            if "interrupted" in str(exc):
                raise QueryError(f"The statement took more than {time_limit_s:g} seconds.") from exc
            raise QueryError(_explain(str(exc))) from exc
        except sqlite3.DatabaseError as exc:
            raise QueryError(_explain(str(exc))) from exc
        columns = [d[0] for d in cursor.description or []]
    return {"columns": columns, "rows": [list(r) for r in rows[:row_limit]], "truncated": len(rows) > row_limit,
            "ms": int((time.monotonic() - started) * 1000)}


def _explain(message: str) -> str:
    low = message.lower()
    if "not authorized" in low or "access to" in low and "prohibited" in low:
        return "The statement reads a table or column the catalog does not show, or tries to change something."
    return message[:300]

