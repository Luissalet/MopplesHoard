"""Half-open valid and recorded intervals for entity assertions."""

from datetime import datetime, timedelta

from ._records import (
    SCOPE_SQL, STATES, VALID_SQL, instant, local_uri, provenance, record, row_scope,
)

_JSON_FIELDS = ("value", "evidence")


def _insert(conn, entity, attribute, value, evidence, state, scope, fields, supersedes=None):
    uri = local_uri("fact")
    conn.execute("""
        INSERT INTO facts(uri, entity_uri, attribute, value, evidence, state, supersedes,
                          sphere, project, world,
                          by_app, source_uri, created_at, recorded_from, valid_from, valid_to)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (uri, entity, attribute, value, evidence, state, supersedes, *scope, *fields))
    return uri


def _slice(conn, old, start, end, recorded, state):
    fields = (old["by_app"], old["source_uri"], old["created_at"], recorded, start, end)
    return _insert(conn, old["entity_uri"], old["attribute"], old["value"], old["evidence"],
                   state, row_scope(old), fields, supersedes=old["uri"])


def write_fact(conn, entity, attribute, value, evidence, state, scope, writer, source, now, start, end):
    latest = conn.execute(f"""
        SELECT max(recorded_from) FROM facts WHERE entity_uri = ? AND {SCOPE_SQL} AND attribute = ?
    """, (entity, *scope, attribute)).fetchone()[0]
    recorded = now
    if latest is not None and latest >= now:
        recorded = instant(datetime.fromisoformat(latest) + timedelta(microseconds=1))
    start = start or now
    if end is not None and end <= start:
        raise ValueError("valid_to must be later than valid_from")

    retired = []
    if state != "proposed":
        condition = ("(state = 'ratified' OR (state = 'proposed' AND value = ?))"
                     if state == "ratified" else "(state IN ('proposed', 'ratified') AND value = ?)")
        old_rows = conn.execute(f"""
            SELECT * FROM facts
            WHERE entity_uri = ? AND attribute = ? AND {SCOPE_SQL} AND recorded_to IS NULL
              AND {condition} AND (valid_to IS NULL OR ? < valid_to)
              AND (? IS NULL OR valid_from < ?)
            ORDER BY state DESC, valid_from, uri
        """, (entity, attribute, *scope, value, start, end, end)).fetchall()
        for old in old_rows:
            conn.execute("UPDATE facts SET recorded_to = ? WHERE uri = ?", (recorded, old["uri"]))
            old_start, old_end = old["valid_from"], old["valid_to"]
            if old_start < start:
                _slice(conn, old, old_start, start, recorded, old["state"])
            if end is not None and (old_end is None or end < old_end):
                _slice(conn, old, end, old_end, recorded, old["state"])
            overlap_start = max(start, old_start)
            overlap_end = min(end, old_end) if end and old_end else end or old_end
            if state == "ratified":
                _slice(conn, old, overlap_start, overlap_end, recorded, "superseded")
                retired.append(old["uri"])
            else:
                fields = provenance(conn, writer, source, recorded, overlap_start, overlap_end)
                retired.append(_insert(conn, entity, attribute, value, evidence, state, scope, fields,
                                       supersedes=old["uri"]))

    if state == "superseded":
        if not retired:
            raise ValueError("No matching assertion overlaps the supplied valid interval")
        uri = retired[0]
    else:
        fields = provenance(conn, writer, source, recorded, start, end)
        uri = _insert(conn, entity, attribute, value, evidence, state, scope, fields,
                      supersedes=retired[0] if retired else None)
    return record(conn, conn.execute("SELECT * FROM facts WHERE uri = ?", (uri,)).fetchone(),
                  _JSON_FIELDS)


def read_facts(conn, entity, scope, valid, believed_at, states):
    if states is None:
        states = ("proposed", "ratified")
    if not isinstance(states, (list, tuple)) or any(state not in STATES for state in states):
        raise ValueError("states must be a list of fact states")
    if not states:
        return []
    recorded = "recorded_to IS NULL"
    params = ()
    if believed_at is not None:
        recorded = "recorded_from <= ? AND (recorded_to IS NULL OR ? < recorded_to)"
        params = (believed_at, believed_at)
    placeholders = ", ".join("?" for _ in states)
    rows = conn.execute(f"""
        SELECT * FROM facts WHERE entity_uri = ? AND {SCOPE_SQL} AND {VALID_SQL}
          AND {recorded} AND state IN ({placeholders})
        ORDER BY attribute, recorded_from DESC, valid_from DESC, uri
    """, (entity, *scope, valid, valid, *params, *states))
    return [record(conn, row, _JSON_FIELDS) for row in rows]
