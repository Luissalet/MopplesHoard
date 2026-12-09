"""Recorded procedure runs and their checked outputs."""

from hashlib import sha256
from json import loads

from ._graph import is_visible
from ._records import dump, instant, keyed, row_scope, scope_values, string
from ._revisions import normalized_ref

KIND = "procedure-example"


def record_example(store, *, request_id, scope, goal, result_kind, procedure, run, output, checks, by_app=None):
    goal = string(goal, "goal")
    result_kind = string(result_kind, "result_kind")
    procedure, run, output = (normalized_ref(value) for value in (procedure, run, output))
    example = {"procedure": procedure, "run": run, "output": output, "checks": checks}
    key = sha256(dump([scope_values(scope), procedure, run, output]).encode("utf-8")).hexdigest()
    uri = f"hoard://mopple/{KIND}/{key}"
    verified = bool(checks) and all(check["passed"] for check in checks)
    item = store.put_item(
        uri, KIND, goal, scope=scope, source=run, by_app=by_app,
        idempotency_key="procedure-example:" + string(request_id, "request_id"),
        meta={"goal": goal, "result_kind": result_kind, "verified": verified, **example},
    )
    return {"uri": item["uri"], "verified": verified, **example}


def procedure_examples(store, *, scope, scope_mode, goal, result_kind=None, limit=20):
    from . import _read_scope

    scoped = _read_scope(scope, scope_mode)
    now = instant()
    if type(limit) is not int or limit < 1:
        raise ValueError("Expected a positive page size")
    # Keep unsuccessful runs in memory, but do not offer them as examples to follow.
    meta = {"verified": True}
    if result_kind:
        meta["result_kind"] = result_kind
    if goal.strip():
        result = store.recall_details(goal, scope=scope, kinds=[KIND], match="all", as_of=now,
                                      meta=meta, limit=limit, with_title=True, scope_mode=scope_mode)
        uris = [hit["uri"] for hit in result["hits"]]
        with store._transaction() as conn:
            rows = {row["uri"]: row for row in keyed(conn, "items", uris)}
        ordered = [rows[uri] for uri in uris if uri in rows]
    else:
        scope_sql = "".join(f" AND {column} = ?" for column in ("sphere", "project", "world")[:len(scoped)])
        with store._transaction() as conn:
            ordered = conn.execute(f"""
                SELECT * FROM items
                WHERE kind = ?{scope_sql} AND silenced_at IS NULL
                    AND valid_from <= ? AND (valid_to IS NULL OR ? < valid_to)
                    AND json_extract(meta, '$.verified') = 1
                    AND (? IS NULL OR json_extract(meta, '$.result_kind') = ?)
                ORDER BY recorded_from DESC, uri LIMIT ?
            """, (KIND, *scoped, now, now, result_kind or None, result_kind, limit)).fetchall()

    examples = []
    for row in ordered:
        row_keys = row_scope(row)
        if row_keys[:len(scoped)] != scoped or not is_visible(row, row_keys, now):
            continue
        entry = loads(row["meta"])
        if entry.get("verified") is True and (not result_kind or entry.get("result_kind") == result_kind):
            examples.append({"uri": row["uri"], **entry, "scope": {
                "sphere": row_keys[0], "project": row_keys[1] or None, "world": row_keys[2] or None,
            }})
    return {"items": examples}
