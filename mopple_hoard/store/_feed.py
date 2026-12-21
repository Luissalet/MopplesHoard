"""Everything the store holds, a page at a time, for the family's one search index (the Hub's ``/api/find``).

Two walks over ``items_recorded`` (``recorded_from, uri``): backwards from the newest the first time (``before``), then
forwards from where the first walk began (``after``). A page carries the text of each item, so nobody has to ask for it
again, and ``gone`` names what was silenced meanwhile. Every scope is walked: the index answers only the person.
"""

from __future__ import annotations

import json

from ._recent import OPERATIONAL_KINDS

MAX_PAGE = 200
MAX_TEXT = 40_000


def _cursor(value: str) -> tuple[str, str]:
    stamp, _, uri = str(value or "").partition("|")
    if not stamp:
        raise ValueError("the cursor is not one of this feed")
    return stamp, uri


def _text(conn, row) -> str:
    """The item's own text and, for a document, its fragments in order."""
    parts, size = [row["text"]] if row["text"] else [], len(row["text"] or "")
    for (text,) in conn.execute("SELECT text FROM chunks WHERE document_uri = ? ORDER BY ordinal LIMIT 400", (row["uri"],)):
        if size > MAX_TEXT:
            break
        if text and text not in parts[:1]:
            parts.append(text)
            size += len(text)
    return "\n".join(parts)[:MAX_TEXT]


def feed(conn, valid, *, before=None, after=None, limit=100) -> dict:
    marks = ", ".join("?" for _ in OPERATIONAL_KINDS)
    where, params, order = f"kind NOT IN ({marks}) AND silenced_at IS NULL AND (valid_to IS NULL OR ? < valid_to)", [*OPERATIONAL_KINDS, valid], "DESC"
    if after:
        where, params, order = "(recorded_from, uri) > (?, ?) AND " + where, [*_cursor(after), *params], "ASC"
    elif before:
        where, params = "(recorded_from, uri) < (?, ?) AND " + where, [*_cursor(before), *params]
    rows = conn.execute(f"""
        SELECT uri, origin_app, kind, title, text, meta, project, valid_from, recorded_from, created_at
        FROM items INDEXED BY items_recorded WHERE {where} ORDER BY recorded_from {order}, uri {order} LIMIT ?""", (*params, limit + 1)).fetchall()
    items = []
    for row in rows[:limit]:
        meta = json.loads(row["meta"] or "{}")
        kind = meta.get("type") if row["kind"] == "entity" and isinstance(meta.get("type"), str) else row["kind"]
        items.append({"uri": row["uri"], "app": row["origin_app"], "kind": kind, "title": row["title"], "text": _text(conn, row), "project": row["project"] or None,
                      "updated": row["valid_from"], "created": row["created_at"], "recorded": row["recorded_from"]})
    answer = {"items": items, "more": len(rows) > limit, "next": f"{items[-1]['recorded']}|{items[-1]['uri']}" if items else None}
    if after:
        answer["gone"] = [r[0] for r in conn.execute("SELECT uri FROM items WHERE silenced_at > ? LIMIT 2000", (_cursor(after)[0],))]
    else:
        newest = conn.execute("SELECT recorded_from, uri FROM items INDEXED BY items_recorded ORDER BY recorded_from DESC, uri DESC LIMIT 1").fetchone()
        answer["newest"] = f"{newest[0]}|{newest[1]}" if newest else None
    return answer


def uris(conn, valid) -> dict:
    marks = ", ".join("?" for _ in OPERATIONAL_KINDS)
    return {"uris": [r[0] for r in conn.execute(f"SELECT uri FROM items WHERE kind NOT IN ({marks}) AND silenced_at IS NULL AND (valid_to IS NULL OR ? < valid_to)",
                                                (*OPERATIONAL_KINDS, valid))]}
