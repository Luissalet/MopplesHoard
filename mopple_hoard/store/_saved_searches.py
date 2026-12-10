"""Named recall configurations stored in the knowledge shelves."""

from hashlib import sha256
from json import loads
from typing import Any, Literal

from pydantic import BaseModel

from ._records import dump, instant, provenance, scope_values, string

_PREFIX = "hoard://mopple/search/"


class SavedSearch(BaseModel):
    action: Literal["list", "save", "remove"] = "list"
    name: str = ""
    search: dict[str, Any] | None = None
    id: str = ""


def _entry(row):
    return {"id": row["uri"].removeprefix(_PREFIX), "name": row["name"], "search": loads(row["query"])}


def saved_searches(store, *, action="list", name="", search=None, id=""):
    if action == "list":
        with store._transaction() as conn:
            return {"items": [_entry(row) for row in conn.execute("""
                SELECT uri, name, query FROM shelves WHERE uri GLOB ? AND query IS NOT NULL
                ORDER BY recorded_from DESC, name COLLATE NOCASE, uri
            """, (_PREFIX + "*",))]}
    if action == "remove":
        with store._transaction(write=True) as conn:
            deleted = conn.execute("DELETE FROM shelves WHERE uri = ?", (_PREFIX + id,)).rowcount
        return {"removed": bool(deleted)}

    name = string(name.strip(), "name")
    if not isinstance(search, dict) or not search.get("query"):
        raise ValueError("A saved search needs a query")
    uri = _PREFIX + sha256(dump([name, search]).encode()).hexdigest()
    scope = scope_values(search.get("scope"))
    now = instant()
    with store._transaction(write=True) as conn:
        fields = provenance(conn, "mopple", uri, now, now, None)
        conn.execute("""
            INSERT INTO shelves(uri, name, query, sphere, project, world,
                                by_app, source_uri, created_at, recorded_from, valid_from, valid_to)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(uri) DO NOTHING
        """, (uri, name, dump(search), *scope, *fields))
        row = conn.execute("SELECT uri, name, query FROM shelves WHERE uri = ?", (uri,)).fetchone()
        return {"item": _entry(row)}
