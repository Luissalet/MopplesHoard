"""Normalization and serialization shared by the store queries."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, time, timezone
from sqlite3 import Connection, Row
from uuid import uuid4

from ..hoard_link.artifacts import ArtifactRef, parse_ref

DEFAULT_SCOPE = ("personal", "", "")
STATES = ("proposed", "ratified", "superseded")
Scope = tuple[str, str, str]
SCOPE_SQL = "sphere = ? AND project = ? AND world = ?"
VALID_SQL = "valid_from <= ? AND (valid_to IS NULL OR ? < valid_to)"


class IdempotencyConflict(ValueError):
    """The writer already used the idempotency key for a different request."""


def string(value, name: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or (not empty and not value.strip()) or "\x00" in value:
        raise ValueError(f"{name} must be a {'string' if empty else 'nonempty string'} without NUL")
    return value


def reference(value: str) -> ArtifactRef:
    return parse_ref(string(value, "uri"))


def local_uri(kind: str) -> str:
    return ArtifactRef("mopple", kind, uuid4().hex).uri


def instant(value=None) -> str:
    if value is None:
        dt = datetime.now(timezone.utc)
    elif isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime.combine(value, time.min, timezone.utc)
    else:
        try:
            dt = datetime.fromisoformat(value)
        except (ValueError, TypeError) as exc:
            raise ValueError("Expected an ISO 8601 date or timestamp") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def interval(start, end) -> tuple[str | None, str | None]:
    start = instant(start) if start is not None else None
    end = instant(end) if end is not None else None
    if start is not None and end is not None and end <= start:
        raise ValueError("valid_to must be later than valid_from")
    return start, end


def scope_values(scope) -> Scope:
    if scope is None:
        return DEFAULT_SCOPE
    if not isinstance(scope, dict) or set(scope) - {"sphere", "project", "world"}:
        raise ValueError("scope must contain only sphere, project and world")
    sphere = scope.get("sphere", "personal")
    if sphere not in ("personal", "work", "freelance"):
        raise ValueError("sphere must be personal, work or freelance")
    project, world = (scope.get(name) for name in ("project", "world"))
    return (
        sphere,
        "" if project is None else string(project, "project"),
        "" if world is None else string(world, "world"),
    )


def row_scope(row: Row) -> Scope:
    return row["sphere"], row["project"], row["world"]


def dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def provenance(conn: Connection, writer: str, source, now: str, start: str, end: str | None) -> tuple:
    payload = dump(source)
    identifier = hashlib.sha256(dump([writer, source]).encode("utf-8")).hexdigest()
    uri = ArtifactRef("mopple", "source", identifier).uri
    conn.execute("""
        INSERT INTO sources(uri, payload, by_app, source_uri, created_at, recorded_from, valid_from)
        VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(uri) DO NOTHING
    """, (uri, payload, writer, uri, now, now, now))
    return writer, uri, now, now, start, end


def keyed(conn: Connection, table: str, uris, where: str = "1", params=(), columns: str = "",
          alias: str = "t") -> list[Row]:
    """The rows of ``table AS alias`` with these uris that pass ``where``, read in one query.

    Each uri is looked up by its key: given the uris in an ``IN`` list next to a filter on other indexed columns, the
    planner may walk every row the filter allows instead, which is tens of times slower on a large store."""
    uris = list(uris)
    if not uris:
        return []
    return conn.execute(f"""SELECT {columns or alias + '.*'} FROM json_each(?) AS k
                            CROSS JOIN {table} AS {alias} ON {alias}.uri = k.value
                            WHERE {where}""", (json.dumps(uris), *params)).fetchall()


def payloads(conn: Connection, rows) -> dict[str, str]:
    """The source payloads the given rows point to, read in one query, for ``record``."""
    return {row["uri"]: row["payload"] for row in keyed(
        conn, "sources", {row["source_uri"] for row in rows if row is not None}, columns="t.uri, t.payload")}


def record(conn: Connection, row: Row | None, json_fields=(), sources: dict[str, str] | None = None) -> dict | None:
    if row is None:
        return None
    result = dict(row)
    if "sphere" in result:
        result["scope"] = {
            "sphere": result.pop("sphere"),
            "project": result.pop("project") or None,
            "world": result.pop("world") or None,
        }
    uri = result.pop("source_uri")
    if sources is not None and uri in sources:
        payload = sources[uri]
    else:
        payload = conn.execute("SELECT payload FROM sources WHERE uri = ?", (uri,)).fetchone()["payload"]
    result["source"] = json.loads(payload)
    for field in json_fields:
        result[field] = json.loads(result[field])
    return result
