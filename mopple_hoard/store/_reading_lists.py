"""Named lists of family references in the existing shelf store."""

from hashlib import sha256
from json import loads
from typing import Literal

from pydantic import BaseModel

from ._graph import is_visible
from ._records import DEFAULT_SCOPE, dump, instant, provenance, scope_values, string
from ._revision_contract import ReferenceQuery
from ._revisions import normalized_ref

PREFIX = "hoard://mopple/reading-list/"


class Entry(ReferenceQuery):
    title: str = ""
    scope: dict | None = None


class ReadingList(BaseModel):
    action: Literal["list", "get", "evidence", "create", "add", "import", "remove", "delete"] = "list"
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

    with store._transaction(write=action not in ("get", "evidence")) as conn:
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
        if action == "evidence":
            if row is None:
                raise ValueError("Reading list not found")
            return _evidence(conn, row, now)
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


def _passage(conn, entry, now):
    """Resolve within the list snapshot. A preview or a different revision is never a quote."""
    item = conn.execute("""
        SELECT i.title, i.sphere, i.project, i.world, i.valid_from, i.valid_to, i.silenced_at,
               substr(i.text, 1, 50001) AS text, i.meta ->> '$.locator' AS locator,
               coalesce(cast(i.meta ->> '$.revision' AS TEXT), d.revision, i.recorded_from) AS revision,
               d.revision IS NOT NULL AS indexed
        FROM items i LEFT JOIN documents d ON d.uri = i.uri AND d.recorded_from = i.recorded_from
        WHERE i.uri = ?
    """, (entry["uri"],)).fetchone()
    if not item or not is_visible(item, scope_values(entry["scope"]), now):
        return "unavailable"
    if entry["revision"] and entry["revision"] != item["revision"]:
        return "revision"

    locator, quote = entry["locator"], item["text"]
    if item["indexed"]:
        if locator:
            chunk = conn.execute("""
                SELECT substr(text, 1, 50001) FROM chunks WHERE document_uri = ? AND locator = ?
            """, (entry["uri"], locator)).fetchone()
            if chunk is None:
                return "locator"
            quote = chunk[0]
        else:
            chunks = conn.execute("""
                SELECT locator, substr(text, 1, 50001) FROM chunks WHERE document_uri = ? LIMIT 2
            """, (entry["uri"],)).fetchall()
            if len(chunks) > 1:
                return "select_passage"
            if chunks:
                locator, quote = chunks[0]
    elif locator and locator != item["locator"]:
        return "locator"
    else:
        locator = item["locator"]

    # Writer measures lengths in JavaScript UTF-16 code units. Never shorten a quotation.
    if len(entry["uri"].encode("utf-16-le")) > 4096:
        return "uri_too_long"
    if len(quote.encode("utf-16-le")) > 100_000:
        return "too_long"
    if not quote.strip():
        return "empty"
    if locator and (not isinstance(locator, str) or len(locator.encode("utf-16-le")) > 4000):
        return "locator_too_long"
    return item, locator, quote


def _evidence(conn, row, now):
    sources, claims, skipped = {}, [], []
    for entry in loads(row["items"]):
        passage = _passage(conn, entry, now)
        if isinstance(passage, str):
            skipped.append({"id": entry["id"], "title": entry["title"], "reason": passage})
            continue
        item, locator, quote = passage
        source_id = _digest([entry["uri"], item["revision"]])
        if len(claims) >= 1000 or (source_id not in sources and len(sources) >= 200):
            skipped.append({"id": entry["id"], "title": entry["title"], "reason": "pack_limit"})
            continue
        title = item["title"].strip() or entry["title"].strip() or entry["uri"]
        sources[source_id] = {"id": source_id, "title": title, "uri": entry["uri"], "revision": item["revision"]}
        claims.append({"id": entry["id"], "sourceId": source_id, "kind": "attribution",
                       "text": title, "quote": quote, **({"locator": locator} if locator else {})})
    pack = {"ref": row["uri"], "title": row["name"], "sources": list(sources.values()), "claims": claims}
    return {"ok": True, "pack": pack, "skipped": skipped}
