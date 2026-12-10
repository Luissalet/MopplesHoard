"""A small stored excerpt for inspecting an item without opening the whole page."""

from pydantic import BaseModel

from ._graph import is_visible
from ._records import instant, reference, row_scope, scope_values

EXCERPT_LENGTH = 1800


class PreviewRequest(BaseModel):
    uri: str
    locator: str | None = None
    scope: dict | None = None
    as_of: str | None = None


def preview(store, *, uri, locator=None, scope=None, as_of=None):
    uri = reference(uri).uri
    asked = scope_values(scope) if scope is not None else None
    when = instant(as_of)
    with store._transaction() as conn:
        item = conn.execute("""
            SELECT i.uri, i.title, i.kind, i.origin_app, i.sphere, i.project, i.world,
                   i.valid_from, i.valid_to, i.silenced_at, i.meta ->> '$.locator' AS item_locator,
                   substr(i.text, 1, ?) AS excerpt,
                   coalesce(cast(i.meta ->> '$.revision' AS TEXT), d.revision, i.recorded_from) AS revision
            FROM items i LEFT JOIN documents d ON d.uri = i.uri WHERE i.uri = ?
        """, (EXCERPT_LENGTH + 1, uri)).fetchone()
        if item is None or not is_visible(item, asked or row_scope(item), when):
            return {"item": None}

        excerpt, selected = item["excerpt"], None
        if locator:
            chunk = conn.execute("""
                SELECT locator, substr(text, 1, ?) AS excerpt FROM chunks WHERE document_uri = ? AND locator = ?
            """, (EXCERPT_LENGTH + 1, uri, locator)).fetchone()
        elif not excerpt:
            chunk = conn.execute("""
                SELECT locator, substr(text, 1, ?) AS excerpt FROM chunks WHERE document_uri = ? ORDER BY ordinal LIMIT 1
            """, (EXCERPT_LENGTH + 1, uri)).fetchone()
        else:
            chunk = None
        if chunk is not None:
            excerpt, selected = chunk["excerpt"], chunk["locator"]
        elif locator == item["item_locator"]:
            selected = locator
        elif locator:
            excerpt = ""

    return {"item": {
        "uri": uri, "title": item["title"], "kind": item["kind"], "app": item["origin_app"],
        "scope": {"sphere": item["sphere"], "project": item["project"] or None, "world": item["world"] or None},
        "revision": item["revision"], "locator": selected, "missing_locator": bool(locator and not selected),
        "excerpt": excerpt[:EXCERPT_LENGTH], "truncated": len(excerpt) > EXCERPT_LENGTH,
    }}
