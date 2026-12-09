"""Prepare or backfill document knowledge through the public store API."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

__all__ = ["plan", "run"]

_CHUNK_SIZE = 4000
_LATEST = "9999-12-31T23:59:59.999999+00:00"
_MIGRATION = "documents-v1"
_KAFKA_COLUMNS = """
id title kind issuer issuer_key ref amount currency issue_date period_from
period_to item file_sha file_ext file_name mime size pages ocr source source_ref
mail_subject mail_from received_ts state confidence series_id tags notes facts
created_ts updated_ts
""".split()
_SCHEMAS = {
    "kafka": {"documents": _KAFKA_COLUMNS, "pages": ["doc_id", "page", "text"]},
    "coase": {"records": ["kind", "id", "case_id", "payload"]},
    "cicero": {"sources": ["id", "deck_id", "title", "kind", "chars", "text",
                           "sha256", "truncated", "created_ts"], "decks": ["id"]},
}


@contextmanager
def _snapshot(source_path):
    path = Path(source_path).resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        yield db


def _count(db, sql, args=()):
    return db.execute(sql, args).fetchone()[0]


def _plan(db):
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    apps = [app for app, schema in _SCHEMAS.items() if schema.keys() <= tables]
    if len(apps) != 1:
        raise ValueError("Expected one supported document database schema")
    app = apps[0]
    required = dict(_SCHEMAS[app])
    if app == "kafka" and "page_structure" in tables:
        required["page_structure"] = ["doc_id", "page", "data", "created_ts"]
    counts = {}
    for table, columns in required.items():
        actual = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
        if set(columns) - actual:
            raise ValueError(f"Incomplete {app} schema for {table}")
        counts[table] = _count(db, f"SELECT count(*) FROM {table}")

    anomalies = {}
    skipped = {}
    if app == "kafka":
        documents, chunks, dossiers = counts["documents"], counts["pages"], 0
        edges = _count(db, "SELECT count(*) FROM documents WHERE coalesce(series_id, '') != ''")
        anomalies["orphan_pages"] = _count(db, """
            SELECT count(*) FROM pages p WHERE NOT EXISTS (
              SELECT 1 FROM documents d WHERE d.id=p.doc_id)
        """)
        if "page_structure" in counts:
            anomalies["orphan_page_structures"] = _count(db, """
                SELECT count(*) FROM page_structure s WHERE NOT EXISTS (
                  SELECT 1 FROM pages p WHERE p.doc_id=s.doc_id AND p.page=s.page)
            """)
    elif app == "coase":
        # CASE protects JSON functions when a row contains malformed JSON.
        anomalies["invalid_dossier_payloads"] = _count(db, """
            SELECT count(*) FROM records WHERE kind IN ('case','source')
            AND CASE WHEN json_valid(payload) THEN json_type(payload) != 'object' ELSE 1 END
        """)
        anomalies["orphan_sources"] = _count(db, """
            SELECT count(*) FROM records s WHERE s.kind='source' AND NOT EXISTS (
              SELECT 1 FROM records c WHERE c.kind='case' AND c.id=s.case_id)
        """)
        dossiers = _count(db, "SELECT count(*) FROM records WHERE kind='case'")
        sources = _count(db, "SELECT count(*) FROM records WHERE kind='source'")
        skipped["operational_records"] = counts["records"] - dossiers - sources
        active = """FROM records WHERE kind='source' AND CASE WHEN json_valid(payload)
                    THEN coalesce(json_extract(payload,'$.excluded'),0)=0 ELSE 0 END"""
        documents = _count(db, "SELECT count(*) " + active)
        skipped["excluded_sources"] = _count(db, """
            SELECT count(*) FROM records WHERE kind='source' AND CASE WHEN json_valid(payload)
              THEN coalesce(json_extract(payload,'$.excluded'),0)!=0 ELSE 0 END
        """)
        chunks = _count(db, """
            SELECT coalesce(sum(
              (coalesce(length(json_extract(payload,'$.text')),0)+?)/? +
              (coalesce(length(json_extract(payload,'$.focus_text')),0)+?)/?
            ),0)
        """ + active, (_CHUNK_SIZE - 1, _CHUNK_SIZE) * 2)
        edges = documents
    else:
        documents, dossiers = counts["sources"], 0
        chunks = _count(db, "SELECT coalesce(sum((length(text)+?)/?),0) FROM sources",
                        (_CHUNK_SIZE - 1, _CHUNK_SIZE))
        edges = documents
        anomalies["orphan_sources"] = _count(db, """
            SELECT count(*) FROM sources s WHERE NOT EXISTS (
              SELECT 1 FROM decks d WHERE d.id=s.deck_id)
        """)
    return {
        "source_app": app,
        "tables": counts,
        "expected": {"items": documents + dossiers, "documents": documents, "dossiers": dossiers,
                     "chunks": chunks, "edges": edges},
        "skipped": skipped,
        "anomalies": anomalies,
    }


def plan(source_path) -> dict:
    """Return schema-based counts from one read-only SQLite snapshot."""
    with _snapshot(source_path) as db:
        return _plan(db)


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _uri(app, kind, identifier):
    if identifier is None or not str(identifier).strip():
        raise ValueError("Empty legacy identifier")
    return f"hoard://{app}/{kind}/{quote(str(identifier), safe='')}"


def _date(value):
    if value in ("", None):
        return None
    if isinstance(value, (int, float)):
        dt = datetime.fromtimestamp(value, tz=timezone.utc)
    else:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _year(*values):
    """The calendar year of the first usable date (ISO text or epoch seconds), or None."""
    for value in values:
        try:
            stamp = _date(value)
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        if stamp:
            return int(stamp[:4])
    return None


def _meta(issuer=None, state=None, kind=None, year=None):
    """Stable first-level keys every document app shares, present even when a source has no value."""
    return {"issuer": issuer or None, "state": state or None, "kind": kind or None, "year": year}


def _chunks(text, prefix="chars"):
    return [{"locator": f"{prefix}:{start}-{start + len(part)}", "text": part}
            for start in range(0, len(text), _CHUNK_SIZE)
            if (part := text[start:start + _CHUNK_SIZE])]


@dataclass
class _Entry:
    uri: str
    title: str
    origin: dict
    valid_from: str | None
    project: str | None = None
    text: str = ""
    chunks: list[dict] | None = None
    edge: tuple[str, str] | None = None
    meta: dict | None = None

    @property
    def scope(self):
        return {"sphere": "personal", "project": self.project, "world": None}

    @property
    def kind(self):
        return "dossier" if self.chunks is None else "document"


def _kafka_entries(db, structures):
    for row in db.execute("SELECT * FROM documents ORDER BY id"):
        doc = {key: row[key] for key in _KAFKA_COLUMNS}
        identifier, title = doc.pop("id"), doc.pop("title")
        for key in ("tags", "facts"):
            doc[key] = json.loads(doc[key])
        if structures:
            doc["page_structure"] = {
                f"page:{page}": {"data": json.loads(data), "created_ts": created}
                for page, data, created in db.execute(
                    "SELECT page,data,created_ts FROM page_structure WHERE doc_id=? ORDER BY page",
                    (identifier,))
            }
        chunks = [
            {"locator": f"page:{page}", "text": text}
            for page, text in db.execute("SELECT page,text FROM pages WHERE doc_id=? ORDER BY page",
                                         (identifier,))
        ]
        uri = _uri("kafka", "document", identifier)
        series = doc["series_id"]
        edge = (_uri("kafka", "series", series), "member_of") if series else None
        # The issuer is the item's own text, so a search by issuer finds the document itself.
        yield _Entry(uri, title, {"uri": uri, "table": "documents", "metadata": doc},
                     _date(doc["issue_date"] or doc["created_ts"]), chunks=chunks, edge=edge,
                     text=(doc["issuer"] or "").strip(),
                     meta=_meta(doc["issuer"], doc["state"], doc["kind"],
                                _year(doc["issue_date"], doc["period_from"], doc["created_ts"])))


def _coase_entries(db):
    for row in db.execute("""
        SELECT kind,id,case_id,payload FROM records WHERE kind IN ('case','source') ORDER BY kind,id
    """):
        kind, identifier, case_id, payload = row
        record = json.loads(payload)
        if record.pop("id", identifier) != identifier or record.pop("case_id", case_id) != case_id:
            raise ValueError("Coase record identity disagrees with its JSON payload")
        project = "coase:" + case_id
        case_uri = _uri("coase", "case", case_id)
        origin = {"table": "records", "record_kind": kind, "case_uri": case_uri, "metadata": record}
        if kind == "case":
            if identifier != case_id:
                raise ValueError("Coase dossier key disagrees with its case ID")
            origin["uri"] = case_uri
            yield _Entry(case_uri, record.pop("name"), origin, _date(record.get("created_at")),
                         project=project, text=record.pop("question", ""),
                         meta=_meta(kind="case", year=_year(record.get("created_at"))))
        elif not record.get("excluded"):
            uri = _uri("coase", "source", identifier)
            origin["uri"] = uri
            # The original stays in the source app. Keep its digest and canonical reference.
            record.pop("original_path", None)
            text, focus = record.pop("text"), record.pop("focus_text", "")
            issuer = record.get("source_provider")
            yield _Entry(uri, record.pop("title"), origin,
                         _date(record.get("published") or record.get("retrieved_at")),
                         project=project, chunks=_chunks(text) + _chunks(focus, "focus"),
                         edge=(case_uri, "source_of"), text=str(issuer or "").strip(),
                         meta=_meta(issuer, None, record.get("category"),
                                    _year(record.get("published"), record.get("retrieved_at"))))


def _cicero_entries(db):
    for row in db.execute("""
        SELECT id,deck_id,title,kind,chars,text,sha256,truncated,created_ts FROM sources ORDER BY id
    """):
        source = dict(row)
        identifier, deck_id = source.pop("id"), source.pop("deck_id")
        uri = _uri("cicero", "source", identifier)
        deck = _uri("cicero", "deck", deck_id)
        title, text = source.pop("title"), source.pop("text")
        origin = {"uri": uri, "table": "sources", "deck_uri": deck, "metadata": source}
        yield _Entry(uri, title, origin, _date(source["created_ts"]), project="cicero:" + deck_id,
                     chunks=_chunks(text), edge=(deck, "source_of"),
                     meta=_meta(kind=source["kind"], year=_year(source["created_ts"])))


def _edge_state(store, entry, app):
    target, relation = entry.edge
    neighbors = store.around(entry.uri, scope=entry.scope, as_of=_LATEST)
    for edge in neighbors["edges"]:
        if (edge["from_uri"], edge["to_uri"], edge["rel"]) == (entry.uri, target, relation):
            return "unchanged" if edge["by_app"] == app and edge["source"] == entry.uri else "conflicts"
    return "missing"


def run(source_path, store, dry_run=True):
    """Compare or apply a snapshot. Reports contain only aggregate counts.

    Keep other writers off the destination namespace during a backfill.
    A retry uses the same keys for completed writes and finishes any missing edges.
    """
    if store is None and not dry_run:
        raise ValueError("A destination store is required to apply the import")
    with _snapshot(source_path) as db:
        report = _plan(db)
        report.update(dry_run=dry_run, differences=None)
        if any(report["anomalies"].values()) or store is None:
            return report
        app = report["source_app"]
        if app == "kafka":
            entries = list(_kafka_entries(db, "page_structure" in report["tables"]))
        elif app == "coase":
            entries = list(_coase_entries(db))
        else:
            entries = list(_cicero_entries(db))

    if (len(entries) != report["expected"]["items"]
            or sum(len(entry.chunks or ()) for entry in entries) != report["expected"]["chunks"]
            or sum(entry.edge is not None for entry in entries) != report["expected"]["edges"]):
        raise ValueError("Source schema counts disagree with the normalized snapshot")

    items, edges = Counter(), Counter()
    for entry in entries:
        revision = _digest([entry.uri, entry.title, entry.origin, entry.valid_from,
                            entry.scope, entry.text, entry.chunks, entry.edge, entry.meta])
        origin = {**entry.origin, "migration": _MIGRATION, "snapshot_sha256": revision}
        current = store.get_item(entry.uri, scope=entry.scope, as_of=_LATEST, include_silenced=True)
        if current is None:
            state = "missing"
        elif (current["by_app"] != app or current["kind"] != entry.kind
              or not isinstance(current["source"], dict)
              or current["source"].get("migration") != _MIGRATION):
            state = "conflicts"
        elif (origin == current["source"] and (entry.title, entry.text) == (current["title"], current["text"])
              and current["meta"] == entry.meta):
            state = "unchanged"
        else:
            state = "changed"
        items[state] += 1
        if entry.edge:
            if state == "conflicts":
                edge_state = "blocked"
            elif current and current["silenced_at"]:
                edge_state = "hidden"
            else:
                edge_state = _edge_state(store, entry, app)
            edges[edge_state] += 1

        if dry_run or state == "conflicts":
            continue
        if state != "unchanged":
            key = f"{_MIGRATION}:item:{_digest([revision, current and current['recorded_from']])}"
            args = dict(scope=entry.scope, valid_from=entry.valid_from, by_app=app, idempotency_key=key)
            if entry.chunks is None:
                store.put_item(entry.uri, entry.kind, entry.title, text=entry.text, source=origin,
                               meta=entry.meta, **args)
            else:
                result = store.add_document(entry.uri, entry.title, origin, entry.chunks, **args)
                if result["chunk_count"] != len(entry.chunks):
                    raise RuntimeError("Destination did not acknowledge the expected number of chunks")
                # add_document keeps no metadata and leaves the item text empty: write both on the item.
                store.put_item(entry.uri, "document", entry.title, text=entry.text, source=origin,
                               meta=entry.meta, **{**args, "idempotency_key": args["idempotency_key"] + ":meta"})
            items["written"] += 1
        if entry.edge and edge_state in ("missing", "hidden"):
            target, relation = entry.edge
            key = f"{_MIGRATION}:edge:{_digest([entry.uri, target, relation, entry.scope])}"
            store.link(entry.uri, target, relation, by_app=app, scope=entry.scope,
                       source=entry.uri, idempotency_key=key)
            edges["acknowledged"] += 1

    report["differences"] = {"items": dict(items), "edges": dict(edges)}
    return report
