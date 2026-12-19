"""Import frozen personal knowledge snapshots through the Store API."""

from collections import Counter
from contextlib import ExitStack, closing
from datetime import date, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from urllib.parse import quote


_FILES = ("peoples-hoard.db", "personal.sqlite3")
_PEOPLE = {
    "people": "id name nickname circles birthday location how_met summary notes contact_every_days "
              "last_contact_at archived created_at updated_at",
    "aliases": "id person_id kind value created_at",
    "facts": "id person_id key value created_at",
    "interactions": "id person_id at channel summary source created_at",
}
_DORIAN = {
    "sources": "id title text kind author created_at digest",
    "claims": "id source_id text quote kind subject state valid_from valid_to created_at",
    "dependencies": "child parent",
    "events": "id claim_id action reason created_at",
}
_REFLECTION = {
    "persona": "id payload revision",
    "cards": "id source_id payload state created_at",
    "card_claims": "card_id claim_id",
}
_RETAINED = {
    "people": ("interactions", "reminders", "commitments", "commitment_review", "gift_ideas",
               "person_dates", "contexts", "context_members", "context_items", "settings",
               "message_ledger"),
    "dorian": ("conversations", "packets", "packet_sources", "turns", "interview_log",
               "episodes", "episode_features", "preference_models", "model_episodes"),
}
_SCOPE = {
    "people": {"sphere": "personal"},
    "dorian": {"sphere": "personal", "project": "dorian-archive"},
}
_STATES = {"confirmed": "ratified", "proposed": "proposed"}


def _inputs(source_path):
    path = Path(source_path).resolve()
    if path.is_file():
        return [path]
    inputs = [path / name for name in _FILES if (path / name).is_file()]
    if not inputs:
        raise ValueError("No personal migration SQLite snapshot found")
    return inputs


def _open(path, stack):
    db = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)))
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    people = "people" in tables
    dorian = "claims" in tables and "sources" in tables
    if people == dorian:
        raise ValueError("Unsupported or ambiguous personal migration schema")
    app = "people" if people else "dorian"
    expected = _PEOPLE if people else _DORIAN | {k: v for k, v in _REFLECTION.items() if k in tables}
    if not people and ("cards" in tables) != ("card_claims" in tables):
        raise ValueError("Incomplete reflection schema")
    for table, columns in expected.items():
        actual = {r[1] for r in db.execute(f'PRAGMA table_info("{table}")')}
        if not set(columns.split()) <= actual:
            raise ValueError(f"Incomplete schema for {app}.{table}")
    return app, db, tables, expected


def _snapshots(source_path, stack):
    snapshots = {}
    report = {"sources": {}, "differences": {}, "operations": {}}
    for path in _inputs(source_path):
        app, db, tables, expected = _open(path, stack)
        if app in snapshots:
            raise ValueError("Multiple snapshots for one source")
        retained = set(_RETAINED[app]) & tables
        imported = set(expected) - retained
        counts = {table: db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                  for table in sorted(imported | retained)}
        report["sources"][app] = {
            "importable": {t: counts[t] for t in sorted(imported)},
            "retained": {t: counts[t] for t in sorted(retained)},
            "ignored_tables": sorted(tables - imported - retained),
        }
        snapshots[app] = (db, tables)
    return snapshots, report


def plan(source_path) -> dict:
    """Count importable, retained and derived tables without fetching source rows."""
    with ExitStack() as stack:
        _, report = _snapshots(source_path, stack)
    return report["sources"]


def _uri(app, kind, key):
    return f"hoard://{app}/{kind}/{quote(str(key), safe='')}"


def _rows(db, table, order="id"):
    declared = (_PEOPLE | _DORIAN | _REFLECTION)[table].split()
    if table == "aliases" and any(row[1] == "norm" for row in db.execute("PRAGMA table_info(aliases)")):
        declared.append("norm")
    columns = ", ".join(f'"{name}"' for name in declared)
    return [dict(row) for row in db.execute(f'SELECT {columns} FROM "{table}" ORDER BY {order}')]


def _payload(raw, kind):
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        raise ValueError(f"Invalid JSON in {kind}") from None
    if not isinstance(value, dict if kind != "people.circles" else list):
        raise ValueError(f"Invalid JSON shape in {kind}")
    return value


class _Batch:
    def __init__(self, app):
        self.app = app
        self.entries = []

    def op(self, table, key, method, **kwargs):
        # The key identifies a source row and operation, independent of file location.
        # Changed arguments with the same key are reported as snapshot drift by Store.
        token = json.dumps([self.app, table, key, method], separators=(",", ":"))
        ref = "personal-v1:" + sha256(token.encode()).hexdigest()
        self.entries.append((f"{self.app}.{table}", method, {
            **kwargs, "scope": _SCOPE[self.app], "by_app": self.app, "idempotency_key": ref,
        }))

    def item(self, table, key, uri, kind, title, *, source=None, text="", valid_from=None, meta):
        self.op(table, key, "put_item", uri=uri, kind=kind, title=title, text=text,
                source=source or uri, valid_from=valid_from, meta=meta)

    def edge(self, table, key, a, b, rel):
        self.op(table, key, "link", from_uri=a, to_uri=b, rel=rel, source=a)


def _seal(batch):
    # A single receipt also detects missing or added rows, before any row writes.
    encoded = json.dumps(batch.entries, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    fingerprint = sha256(encoded.encode()).hexdigest()
    marker = _Batch(batch.app)
    marker.item("snapshot", "v1", _uri(batch.app, "migration", "personal-v1"), "migration",
                "Personal migration snapshot", meta={"fingerprint": fingerprint})
    return marker.entries


def _people(db):
    batch = _Batch("people")
    people = _rows(db, "people")
    person_ids = {row["id"] for row in people}
    aliases = _rows(db, "aliases")
    facts = _rows(db, "facts")
    search_text = {key: [] for key in person_ids}
    for table, rows in (("aliases", aliases), ("facts", facts)):
        for row in rows:
            if row["person_id"] not in person_ids:
                raise ValueError(f"Missing person reference in people.{table}")
            if table == "aliases":
                search_text[row["person_id"]].append(row["value"])
            else:
                search_text[row["person_id"]].extend((row["key"], row["value"]))
    for row in people:
        key = row["id"]
        uri = _uri("people", "person", key)
        meta = {**row, "circles": _payload(row["circles"], "people.circles"),
                "archived": bool(row["archived"])}
        text = "\n".join(filter(None, [row["nickname"], row["summary"], row["notes"], *search_text[key]]))
        batch.item("people", key, uri, "person", row["name"], text=text, meta=meta)
        if row["archived"]:
            batch.op("people", key, "silence", uri=uri)
    for row in aliases:
        key = row["id"]
        batch.op("aliases", key, "put_fact", entity_uri=_uri("people", "person", row["person_id"]),
                 attribute=f"alias:{row['kind']}:{key}", value=row["value"], valid_from=date.min.isoformat(),
                 evidence={**row, "norm": row.get("norm")}, source=_uri("people", "alias", key))
    for row in facts:
        key = row["id"]
        batch.op("facts", key, "put_fact", entity_uri=_uri("people", "person", row["person_id"]),
                 attribute=f"fact:{row['key']}:{key}", value=row["value"], valid_from=date.min.isoformat(),
                 evidence=row, source=_uri("people", "fact", key))
    return batch


def _claim_interval(row):
    start, stop = row["valid_from"], row["valid_to"]
    try:
        first = date.fromisoformat(start) if start else date.min
        last = date.fromisoformat(stop) if stop else date.max
        if last < first:
            raise ValueError
        return first.isoformat(), (last + timedelta(days=1)).isoformat() if last < date.max else None
    except (TypeError, ValueError):
        raise ValueError("Invalid date interval in dorian.claims") from None


def _dorian(db, tables):
    batch = _Batch("dorian")
    owner = _uri("dorian", "person", "owner")
    batch.item("subjects", "owner", owner, "person", "Owner", valid_from=date.min.isoformat(), meta={"subject": "owner"})
    for row in _rows(db, "sources"):
        key = row["id"]
        uri = _uri("dorian", "source", key)
        batch.item("sources", key, uri, "source", "Evidence source", meta=row)

    if "persona" in tables:
        for row in _rows(db, "persona"):
            key = row["id"]
            batch.item("persona", key, _uri("dorian", "persona", key), "persona",
                       "Persona profile", meta={**row, "payload": _payload(row["payload"], "dorian.persona")})
    claims = _rows(db, "claims")
    subject_ids = {row["subject"] for row in claims}
    if not subject_ids <= {"owner", "other"}:
        raise ValueError("Unknown subject in dorian.claims")
    other = _uri("dorian", "subject", "other")
    if "other" in subject_ids:
        batch.item("subjects", "other", other, "subject", "Attributed to others",
                   valid_from=date.min.isoformat(), meta={"subject": "other"})

    for row in claims:
        key = row["id"]
        uri, source = _uri("dorian", "claim", key), _uri("dorian", "source", row["source_id"])
        start, stop = _claim_interval(row)
        batch.item("claims", key, uri, "claim", "Reviewed assertion", source=source, meta=row)
        if row["state"] in _STATES:
            batch.op("claims", key, "put_fact", entity_uri=owner if row["subject"] == "owner" else other,
                     attribute=f"claim:{key}", value=row["text"], valid_from=start, valid_to=stop,
                     evidence={"claim": uri, "quote": row["quote"], "kind": row["kind"],
                               "subject": row["subject"], "state": row["state"],
                               "legacy_recorded_at": row["created_at"]},
                     source=source, state=_STATES[row["state"]])
    for row in _rows(db, "events", "created_at, id"):
        key = row["id"]
        claim = _uri("dorian", "claim", row["claim_id"])
        batch.item("events", key, _uri("dorian", "review", key), "review",
                   "Review event", source=claim, meta=row)
    for row in _rows(db, "dependencies", "child, parent"):
        batch.edge("dependencies", [row["child"], row["parent"]], _uri("dorian", "claim", row["child"]),
                   _uri("dorian", "claim", row["parent"]), "depends-on")

    if "cards" in tables:
        for row in _rows(db, "cards"):
            key = row["id"]
            uri, source = _uri("dorian", "card", key), _uri("dorian", "source", row["source_id"])
            payload = _payload(row["payload"], "dorian.cards")
            batch.item("cards", key, uri, "memory", "Reflection card", source=source,
                       meta={**row, "payload": payload})
        for row in _rows(db, "card_claims", "card_id, claim_id"):
            batch.edge("card_claims", [row["card_id"], row["claim_id"]],
                       _uri("dorian", "card", row["card_id"]), _uri("dorian", "claim", row["claim_id"]),
                       "supported-by")
    return batch


def run(source_path, store, dry_run=True, *, sync=False) -> dict:
    """Apply a frozen snapshot, or count rows only in dry-run mode.

    The report contains counts and table names. An interrupted or conflicted write
    stops the batch. Retry the same snapshot with the same destination.
    """
    with ExitStack() as stack:
        snapshots, report = _snapshots(source_path, stack)
        report["dry_run"] = dry_run
        if dry_run:
            return report
        markers, batches = [], []
        for app, (db, tables) in snapshots.items():
            orphans = {row[0] for row in db.execute("PRAGMA foreign_key_check")}
            imported = report["sources"][app]["importable"]
            for table in sorted(orphans & imported.keys()):
                report["differences"][f"{app}.{table}"] = {"error": "broken_reference"}
            if not (orphans & imported.keys()):
                batch = _people(db) if app == "people" else _dorian(db, tables)
                markers.extend(_seal(batch))
                batches.extend(batch.entries)
    if report["differences"]:
        return report
    if sync:
        from ..store._personal_sync import reconcile

        report["changes"] = reconcile(store, markers + batches)
        return report
    from ..store._personal_sync import frozen_writer

    with frozen_writer(store, snapshots, report["differences"]) as writer:
        if report["differences"]:
            return report
        return _write_frozen(writer, markers + batches, report)


def _write_frozen(store, writes, report):
    planned = Counter(table for table, _, _ in writes)
    accepted = Counter()
    for table, method, kwargs in writes:
        try:
            result = getattr(store, method)(**kwargs)
        except Exception as error:
            reason = "snapshot_conflict" if type(error).__name__ == "IdempotencyConflict" else "write_failed"
            report["differences"][table] = {"operation": method, "error": reason}
            break
        if not isinstance(result, dict):
            report["differences"][table] = {"operation": method, "error": "missing_receipt"}
            break
        accepted[table] += 1
    report["operations"] = {table: {"expected": count, "accepted": accepted[table],
                                   "remaining": count - accepted[table]}
                            for table, count in sorted(planned.items())}
    return report
