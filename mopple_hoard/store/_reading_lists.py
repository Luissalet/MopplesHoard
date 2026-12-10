"""Named lists of family references in the existing shelf store."""

from hashlib import sha256
from json import loads
from typing import Literal

from pydantic import BaseModel

from ._records import DEFAULT_SCOPE, dump, instant, provenance, scope_values, string
from ._revision_contract import ReferenceQuery
from ._revisions import normalized_ref

PREFIX = "hoard://mopple/reading-list/"


class Entry(ReferenceQuery):
    title: str = ""
    scope: dict | None = None


class ReadingList(BaseModel):
    action: Literal["list", "get", "create", "add", "import", "remove", "delete"] = "list"
    id: str = ""
    name: str = ""
    entry: Entry | None = None
    entry_id: str = ""
    entries: list[Entry] | None = None


class SendReadingList(BaseModel):
    list_id: str
    project_id: str
    entry_ids: list[str] | None = None


def _digest(value):
    return sha256(dump(value).encode()).hexdigest()


def _summary(row):
    ident = row["uri"].removeprefix(PREFIX)
    return {"id": ident, "uri": row["uri"], "name": row["name"], "count": row["count"]}


def _entry(entry):
    ref = normalized_ref({
        **entry, "locator": entry.get("locator") or None, "revision": entry.get("revision") or None,
    }, optional_revision=True)
    scope = dict(zip(("sphere", "project", "world"), scope_values(entry["scope"]), strict=True)) if entry["scope"] else None
    if scope:
        scope["project"] = scope["project"] or None
        scope["world"] = scope["world"] or None
    return {"id": _digest([ref, scope]), **ref, "scope": scope, "title": entry["title"] or ref["uri"]}


def reading_lists(store, *, action="list", id="", name="", entry=None, entry_id="", entries=None):
    if action == "list":
        with store._transaction() as conn:
            return {"lists": [_summary(row) for row in conn.execute("""
                SELECT uri, name, json_array_length(items) AS count FROM shelves
                WHERE uri GLOB ? ORDER BY name COLLATE NOCASE, uri
            """, (PREFIX + "*",))]}

    incoming = []
    if action == "add":
        if entry is None:
            raise ValueError("An entry is needed to add a reference")
        incoming = [_entry(entry)]
    elif action == "import":
        incoming = [_entry(reference) for reference in entries or []]
    create = action == "create" or (action in ("add", "import") and not id)
    if create:
        name = string(name.strip(), "name")
        id = _digest(name)
    uri = PREFIX + id

    with store._transaction(write=action != "get") as conn:
        now = instant()
        if create:
            fields = provenance(conn, "mopple", uri, now, now, None)
            conn.execute("""
                INSERT INTO shelves(uri, name, sphere, project, world,
                                    by_app, source_uri, created_at, recorded_from, valid_from, valid_to)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(uri) DO NOTHING
            """, (uri, name, *DEFAULT_SCOPE, *fields))
        row = conn.execute("SELECT uri, name, items, json_array_length(items) AS count FROM shelves WHERE uri = ?",
                           (uri,)).fetchone()
        if row is None:
            return {"list": None}
        if action == "delete":
            conn.execute("DELETE FROM shelves WHERE uri = ?", (uri,))
            return {"deleted": True}

        items = {item["id"]: item for item in loads(row["items"])}
        for reference in incoming:
            items[reference["id"]] = reference
        if action == "remove":
            items.pop(entry_id, None)
        entries = list(items.values())
        if action in ("add", "import", "remove"):
            conn.execute("UPDATE shelves SET items = ?, recorded_from = ? WHERE uri = ?", (dump(entries), now, uri))
        return {"list": {**_summary(row), "count": len(entries), "entries": entries}}
