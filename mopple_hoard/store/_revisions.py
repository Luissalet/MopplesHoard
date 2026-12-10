"""References between specific revisions of stored or external artifacts."""

from hashlib import sha256

from ._records import dump, instant, reference, scope_values, string

RELATIONS = ("derived_from", "cites", "supersedes")

SCHEMA = """
    CREATE TABLE revision_edges (
        sequence INTEGER PRIMARY KEY,
        edge_id TEXT NOT NULL UNIQUE,
        sphere TEXT NOT NULL,
        project TEXT NOT NULL,
        world TEXT NOT NULL,
        source_uri TEXT NOT NULL,
        source_revision TEXT NOT NULL,
        source_locator TEXT,
        result_uri TEXT NOT NULL,
        result_revision TEXT NOT NULL,
        result_locator TEXT,
        relation TEXT NOT NULL,
        by_app TEXT NOT NULL,
        recorded_at TEXT NOT NULL
    );
    CREATE INDEX revision_edges_from ON revision_edges(sphere, project, world, source_uri, sequence);
    CREATE INDEX revision_edges_to ON revision_edges(sphere, project, world, result_uri, sequence);
"""


def normalized_ref(value, *, optional_revision=False):
    uri = reference(value["uri"]).uri
    locator, revision = value.get("locator"), value.get("revision")
    return {
        "uri": uri,
        "revision": None if revision is None and optional_revision else string(revision, "revision"),
        "locator": None if locator is None else string(locator, "locator"),
    }


def link_revision(store, *, request_id, scope, source, result, relation, by_app=None):
    source, result = normalized_ref(source), normalized_ref(result)
    if relation not in RELATIONS:
        raise ValueError("Unknown revision relation")
    scope = scope_values(scope)
    writer = by_app or reference(result["uri"]).app
    key = "revision:" + string(request_id, "request_id")
    fingerprint = sha256(dump([scope, source, result, relation]).encode("utf-8")).hexdigest()
    edge_id = f"hoard://mopple/revision-edge/{fingerprint}"

    def save(conn, now, _):
        conn.execute("""
            INSERT INTO revision_edges(edge_id, sphere, project, world, source_uri, source_revision, source_locator,
                                       result_uri, result_revision, result_locator, relation, by_app, recorded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(edge_id) DO NOTHING
        """, (edge_id, *scope, *source.values(), *result.values(), relation, writer, now))
        return {"edge_id": edge_id, "source": source, "result": result, "relation": relation}

    return store._write("link_revision", writer, key, (scope, source, result, relation), save)


def _endpoint_clause(side, ref):
    fields = [key for key, value in ref.items() if value is not None]
    return "(" + " AND ".join(f"e.{side}_{key} = ?" for key in fields) + ")", [ref[key] for key in fields]


def derivatives(store, *, scope, source, relation=None, cursor=None, limit=30, direction="outgoing"):
    scope = scope_values(scope)
    source = normalized_ref(source, optional_revision=True)
    sides = {"outgoing": ("source",), "incoming": ("result",), "both": ("source", "result")}
    if direction not in sides:
        raise ValueError("Unknown revision relation direction")
    if type(limit) is not int or limit < 1:
        raise ValueError("Expected a positive page size")
    cursor = int(cursor) if cursor is not None else 0
    clauses = [_endpoint_clause(side, source) for side in sides[direction]]
    endpoints = " OR ".join(clause for clause, _ in clauses)
    values = [value for _, args in clauses for value in args]
    relation_sql = " AND e.relation = ?" if relation else ""
    if relation:
        values.append(relation)
    now = instant()
    with store._transaction() as conn:
        rows = conn.execute(f"""
            SELECT e.*, s.title AS source_title, r.title AS result_title
            FROM revision_edges e
            LEFT JOIN items s ON s.uri = e.source_uri AND s.sphere = e.sphere AND s.project = e.project
                AND s.world = e.world AND s.silenced_at IS NULL AND s.valid_from <= ? AND (s.valid_to IS NULL OR ? < s.valid_to)
            LEFT JOIN items r ON r.uri = e.result_uri AND r.sphere = e.sphere AND r.project = e.project
                AND r.world = e.world AND r.silenced_at IS NULL AND r.valid_from <= ? AND (r.valid_to IS NULL OR ? < r.valid_to)
            WHERE e.sequence > ? AND e.sphere = ? AND e.project = ? AND e.world = ? AND ({endpoints}){relation_sql}
            ORDER BY e.sequence LIMIT ?
        """, (now, now, now, now, cursor, *scope, *values, limit + 1)).fetchall()

    return {
        "items": [{
            "edge_id": row["edge_id"],
            "source": {key: row[f"source_{key}"] for key in source},
            "result": {key: row[f"result_{key}"] for key in source},
            "relation": row["relation"],
            "source_title": row["source_title"],
            "result_title": row["result_title"],
        } for row in rows[:limit]],
        "next_cursor": str(rows[limit - 1]["sequence"]) if len(rows) > limit else None,
    }


def ref_status(store, *, scope, refs):
    refs = [normalized_ref(ref, optional_revision=True) for ref in refs]
    if not refs:
        return {"items": []}
    scope = scope_values(scope)
    now = instant()
    with store._transaction() as conn:
        rows = conn.execute("""
            WITH requests AS (
                SELECT key AS position, value ->> '$.uri' AS uri, value ->> '$.revision' AS wanted,
                       value ->> '$.locator' AS locator FROM json_each(?)
            )
            SELECT i.uri AS present,
                   coalesce(cast(i.meta ->> '$.revision' AS TEXT), d.revision, i.recorded_from) AS current_revision,
                   c.uri IS NOT NULL OR q.locator = i.meta ->> '$.locator' AS locator_present,
                   CASE WHEN i.uri IS NOT NULL AND q.wanted IS NOT NULL THEN (
                       EXISTS (SELECT 1 FROM revision_edges e
                               WHERE e.sphere = i.sphere AND e.project = i.project AND e.world = i.world
                                   AND e.source_uri = q.uri AND e.source_revision = q.wanted
                                   AND (q.locator IS NULL OR e.source_locator = q.locator))
                       OR EXISTS (SELECT 1 FROM revision_edges e
                                  WHERE e.sphere = i.sphere AND e.project = i.project AND e.world = i.world
                                      AND e.result_uri = q.uri AND e.result_revision = q.wanted
                                      AND (q.locator IS NULL OR e.result_locator = q.locator))
                   ) ELSE 0 END AS recorded_revision
            FROM requests q
            LEFT JOIN items i ON i.uri = q.uri AND i.sphere = ? AND i.project = ? AND i.world = ?
                AND i.silenced_at IS NULL AND i.valid_from <= ? AND (i.valid_to IS NULL OR ? < i.valid_to)
            LEFT JOIN documents d ON d.uri = i.uri
            LEFT JOIN chunks c ON c.document_uri = i.uri AND c.locator = q.locator
            ORDER BY q.position
        """, (dump(refs), *scope, now, now)).fetchall()

    items = []
    for ref, row in zip(refs, rows, strict=True):
        current = None
        state = "missing"
        if row["present"]:
            current = {
                "uri": ref["uri"], "revision": row["current_revision"],
                "locator": ref["locator"] if row["locator_present"] else None,
            }
            if ref["revision"] is None or ref["revision"] == current["revision"]:
                if ref["locator"] is None or row["locator_present"]:
                    state = "present"
            elif row["recorded_revision"]:
                state = "superseded"
        items.append({"ref": ref, "state": state, **({"current": current} if current else {})})
    return {"items": items}


def revision_impact(store, *, source, scope=None):
    """Walk recorded dependencies breadth-first within one scope and one snapshot."""
    root = normalized_ref(source)
    scope_key, now = scope_values(scope), instant()
    level, frontier, visited, items = 1, [root], {tuple(root.values())}, []
    with store._transaction() as conn:
        while frontier:
            rows = conn.execute("""
                SELECT e.*, i.title AS title, parent.title AS parent_title
                FROM json_each(?) AS step
                JOIN revision_edges e ON e.source_uri = step.value ->> '$.uri'
                    AND e.source_revision = step.value ->> '$.revision'
                    AND (step.value ->> '$.locator' IS NULL OR e.source_locator IS NULL
                         OR e.source_locator = step.value ->> '$.locator')
                    AND e.sphere = ? AND e.project = ? AND e.world = ?
                LEFT JOIN items i ON i.uri = e.result_uri AND i.sphere = e.sphere AND i.project = e.project
                    AND i.world = e.world AND i.silenced_at IS NULL
                    AND i.valid_from <= ? AND (i.valid_to IS NULL OR ? < i.valid_to)
                LEFT JOIN items parent ON parent.uri = e.source_uri AND parent.sphere = e.sphere
                    AND parent.project = e.project AND parent.world = e.world AND parent.silenced_at IS NULL
                    AND parent.valid_from <= ? AND (parent.valid_to IS NULL OR ? < parent.valid_to)
                ORDER BY e.sequence
            """, (dump(frontier), *scope_key, now, now, now, now))
            frontier = []
            for row in rows:
                result = {key: row[f"result_{key}"] for key in root}
                identity = tuple(result.values())
                if identity in visited:
                    continue
                visited.add(identity)
                frontier.append(result)
                items.append({
                    "reference": result, "title": row["title"], "depth": level, "relation": row["relation"],
                    "via": {key: row[f"source_{key}"] for key in root}, "via_title": row["parent_title"],
                })
            level += 1
    return {"source": root, "items": items}
