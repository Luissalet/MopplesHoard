"""Prepare the design and versioned API libraries for the Mopple store."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path


_DESIGN_TABLES = (
    "sources", "documents", "chunks", "styles", "palettes", "font_pairings", "rules",
    "vectors", "chunk_vectors", "references_t", "renders", "critiques",
    "design_systems", "theme_log", "waivers", "kept_snapshots", "reviews", "settings",
)
_BABEL_TABLES = (
    "libraries", "entries", "docsets", "environments", "jobs", "agent_calls", "settings", "meta",
)
_CATALOGS = {
    "styles": ("style", ("name",), ("slug",), ("description", "keywords", "css_hints")),
    "palettes": ("palette", ("name",), ("product_type", "name"), ("colors", "notes")),
    "font_pairings": (
        "font-pairing", ("heading", "body"), ("heading", "body", "mono", "category"),
        ("mood", "notes"),
    ),
    "rules": ("rule", ("title",), ("area", "check_id", "title"), ("text",)),
}
_PARENT_CHECKS = {
    "design": {
        "documents": ("documents r", "sources s ON s.id = r.source_id", "s.id"),
        "chunks": (
            "chunks r", "documents d ON d.id = r.document_id LEFT JOIN sources s ON s.id = d.source_id",
            "s.id",
        ),
        **{
            table: (f"{table} r", "sources s ON s.id = r.source_id", "s.id")
            for table in _CATALOGS
        },
    },
    "babel": {
        "entries": ("entries r", "libraries l ON l.id = r.library_id", "l.id"),
    },
}
_DEFAULT_SCOPE = {"sphere": "personal", "project": None, "world": None}
_FORMAT = "library-migration-1"


@contextmanager
def _snapshot(source_path):
    base = Path(source_path).resolve(strict=True)
    data = base if (base / "design" / "vitruvius.db").is_file() else base / "data"
    with ExitStack() as stack:
        connections = []
        for relative in ("design/vitruvius.db", "babel/babel.db"):
            path = (data / relative).resolve(strict=True)
            conn = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)))
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            connections.append(conn)
        yield connections


def _count(conn, query):
    return conn.execute(query).fetchone()[0]


def _plan(design, babel):
    report = {"dry_run": True}
    for name, conn, tables, selected in (
        ("design", design, _DESIGN_TABLES, {"sources", *_PARENT_CHECKS["design"]}),
        ("babel", babel, _BABEL_TABLES, {"libraries", "entries", "docsets"}),
    ):
        section = {}
        for table in tables:
            count = _count(conn, f"SELECT count(*) FROM {table}")
            parent = _PARENT_CHECKS[name].get(table)
            orphans = 0
            if parent:
                child, join, parent_id = parent
                orphans = _count(conn, f"SELECT count(*) FROM {child} LEFT JOIN {join} WHERE {parent_id} IS NULL")
            section[table] = {
                "source_rows": count,
                "selected": count - orphans if table in selected else 0,
                "orphaned": orphans,
                "excluded": 0 if table in selected else count,
            }
        report[name] = section
    report["differences"] = {
        "babel_unresolved_parents": _count(babel, """
            SELECT count(*) FROM entries e JOIN libraries l ON l.id = e.library_id
            LEFT JOIN entries p ON p.id = e.parent_id AND p.library_id = e.library_id AND p.id != e.id
            WHERE e.parent_id IS NOT NULL AND p.id IS NULL
        """),
        "babel_unresolved_docset_libraries": _count(babel, """
            SELECT count(*) FROM docsets d LEFT JOIN libraries l ON l.id = d.library_id
            WHERE d.library_id IS NOT NULL AND l.id IS NULL
        """),
        "source_deletions": "not reconciled by the store API",
        "dense_index": "rebuilt by the destination embedder; source vectors excluded",
    }
    design_counts, babel_counts = report["design"], report["babel"]
    selected_design = sum(design_counts[t]["selected"] for t in _CATALOGS)
    known_parents = _count(babel, """
        SELECT count(*) FROM entries e JOIN libraries l ON l.id = e.library_id
        JOIN entries p ON p.id = e.parent_id AND p.library_id = e.library_id AND p.id != e.id
    """)
    linked_docsets = _count(babel, "SELECT count(*) FROM docsets d JOIN libraries l ON l.id = d.library_id")
    report["expected"] = {
        "items": design_counts["sources"]["selected"] + selected_design
                 + sum(babel_counts[t]["selected"] for t in ("libraries", "docsets")),
        "documents": design_counts["documents"]["selected"] + babel_counts["entries"]["selected"],
        "chunks": design_counts["chunks"]["selected"] + babel_counts["entries"]["selected"],
        "links": selected_design + design_counts["documents"]["selected"]
                 + babel_counts["entries"]["selected"] + known_parents + linked_docsets,
    }
    return report


def plan(source_path) -> dict:
    """Count what would migrate, using only schema and aggregates from the source."""
    with _snapshot(source_path) as (design, babel):
        return _plan(design, babel)


def _digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _uri(app, kind, *identity):
    return f"hoard://{app}/{kind}/{_digest(identity)}"


def _text(*parts):
    return "\n\n".join(str(part).replace("\x00", "\ufffd") for part in parts if part)


class _Writer:
    def __init__(self, store, report):
        self.store = store
        self.report = report
        self.scope = _DEFAULT_SCOPE
        self.app = "vitruvius"

    def save(self, table, uri, title, source, *, kind="document", text="", meta=None, chunks=None):
        operation = "put_item" if chunks is None else "add_document"
        digest = _digest([operation, title, source, kind, text, meta, chunks])
        provenance = {**source, "migration": {"format": _FORMAT, "digest": digest}}
        old = self.store.get_item(uri, scope=self.scope, include_silenced=True)
        counters = self.report[table]
        if old is not None and old.get("source") == provenance:
            counters["unchanged"] += 1
            return True
        if old is not None:
            prior = old.get("source")
            marker = prior.get("migration") if isinstance(prior, dict) else None
            if not isinstance(marker, dict) or marker.get("format") != _FORMAT:
                counters["conflicts"] += 1
                return False
        revision = old.get("recorded_from") if old is not None else None
        key = _digest([_FORMAT, uri, digest, revision])
        kwargs = {"scope": self.scope, "by_app": self.app, "idempotency_key": key}
        if chunks is None:
            self.store.put_item(uri, kind, title, text, source=provenance, meta=meta, **kwargs)
        else:
            self.store.add_document(uri, title, provenance, chunks, **kwargs)
        counters["updated" if old is not None else "created"] += 1
        return True

    def link(self, uri, target, rel):
        self.store.link(
            uri, target, rel, by_app=self.app, scope=self.scope,
            source={"migration": _FORMAT, "from": uri},
            idempotency_key=_digest([_FORMAT, uri, target, rel]),
        )
        self.report["links_ensured"] += 1


def _import_design(conn, writer):
    sources = {}
    for raw in conn.execute("SELECT * FROM sources ORDER BY id"):
        row = dict(raw)
        source_id = row["id"]
        uri = _uri(writer.app, "source", source_id)
        evidence = {"uri": uri, "source_id": source_id, "url": row["url"],
                    "license": row["license"], "commit": row["commit_sha"]}
        sources[source_id] = evidence
        row.pop("error")
        writer.save("sources", uri, _text(source_id), evidence, kind="source",
                    text=_text(row["category"], row["tags"], row["note"]), meta=row)

    documents = conn.execute("""
        SELECT d.*, row_number() OVER (PARTITION BY d.source_id, d.path ORDER BY d.id) AS occurrence
        FROM documents d JOIN sources s ON s.id = d.source_id ORDER BY d.source_id, d.path, d.id
    """)
    for raw in documents:
        row = dict(raw)
        occurrence = row.pop("occurrence")
        source_id, path = row["source_id"], row["path"]
        uri = _uri(writer.app, "document", source_id, path, occurrence)
        chunks, locators, occurrences = [], {}, {}
        for chunk in conn.execute("""
            SELECT id, ordinal, heading, text, tokens FROM chunks
            WHERE document_id = ? ORDER BY ordinal, id
        """, (row["id"],)):
            section = (chunk["ordinal"], chunk["heading"])
            count = occurrences.get(section, 0) + 1
            occurrences[section] = count
            locator = f"section:{section[0]}:{count}:{_text(section[1])}"
            locators[locator] = {field: chunk[field] for field in ("id", "heading", "ordinal", "tokens")}
            chunks.append({"locator": locator, "text": _text(chunk["heading"], chunk["text"])})
        origin = {**sources[source_id], "document": row, "locators": locators}
        if writer.save("documents", uri, _text(row["title"] or path), origin, chunks=chunks):
            writer.link(uri, sources[source_id]["uri"], "derived-from")

    for table, (kind, title_columns, identity_columns, search_columns) in _CATALOGS.items():
        seen = {}
        for raw in conn.execute(f"""
            SELECT c.* FROM {table} c JOIN sources s ON s.id = c.source_id ORDER BY c.id
        """):
            row = dict(raw)
            evidence = sources[row["source_id"]]
            identity = (row["source_id"], *(row[name] for name in identity_columns))
            occurrence = seen.get(identity, 0) + 1
            seen[identity] = occurrence
            uri = _uri(writer.app, kind, *identity, occurrence)
            title = " / ".join(_text(row[name]) for name in title_columns if row[name])
            if writer.save(table, uri, title or kind, evidence, kind=kind,
                           text=_text(*(row[name] for name in search_columns)), meta=row):
                writer.link(uri, evidence["uri"], "derived-from")


def _version_scope(library):
    project = json.dumps([library["ecosystem"], library["name"], library["version"]], ensure_ascii=False)
    return {**_DEFAULT_SCOPE, "project": f"babel:{project}"}


def _entry_uri(entry):
    return _uri("babel", "document", entry)


def _import_babel(conn, writer):
    writer.app = "babel"
    libraries = {}
    for raw in conn.execute("SELECT * FROM libraries ORDER BY id"):
        row = dict(raw)
        library_id = row["id"]
        scope = _version_scope(row)
        uri = _uri(writer.app, "library", library_id)
        evidence = {"uri": uri, "ecosystem": row["ecosystem"], "name": row["name"],
                    "version": row["version"], "source": row["source"], "env_id": row["env_id"]}
        libraries[library_id] = (scope, evidence)
        writer.scope = scope
        title = _text(f"{row['name']} {row['version']}")
        writer.save("libraries", uri, title, evidence, kind="library", text=_text(row["note"]), meta=row)

    for raw in conn.execute("""
        SELECT e.*, p.id AS known_parent
        FROM entries e JOIN libraries l ON l.id = e.library_id
        LEFT JOIN entries p ON p.id = e.parent_id AND p.library_id = e.library_id AND p.id != e.id
        ORDER BY e.id
    """):
        row = dict(raw)
        parent = row.pop("known_parent")
        row.setdefault("target", None)
        row.setdefault("meta_json", None)
        writer.scope, evidence = libraries[row["library_id"]]
        uri = _entry_uri(row["id"])
        locator = f"symbol:{_text(row['qualname'])}"
        if row["source_line"] is not None:
            locator += f":line:{row['source_line']}"
        body = _text(row["qualname"], row["signature"], row["summary"], row["doc"], row["deprecated_note"])
        origin = {**evidence, "entry": row}
        if writer.save("entries", uri, _text(row["qualname"]), origin,
                       chunks=[{"locator": locator, "text": body}]):
            writer.link(uri, evidence["uri"], "documented-in")
            if parent:
                writer.link(uri, _entry_uri(parent), "member-of")

    for raw in conn.execute("SELECT * FROM docsets ORDER BY slug"):
        row = dict(raw)
        uri = _uri(writer.app, "docset", row["slug"], row["version"], row["library_id"])
        writer.scope, evidence = libraries.get(row["library_id"], (_DEFAULT_SCOPE, {"uri": uri}))
        saved = writer.save("docsets", uri, _text(row["name"]), evidence, kind="docset", meta=row)
        if saved and row["library_id"] in libraries:
            writer.link(uri, evidence["uri"], "documents")


def run(source_path, store, dry_run=True) -> dict:
    """Report source counts or apply a resumable import through the public store API."""
    if dry_run:
        return plan(source_path)
    with _snapshot(source_path) as (design, babel):
        report = _plan(design, babel)
        report["dry_run"] = False
        report["writes"] = {
            table: dict.fromkeys(("created", "updated", "unchanged", "conflicts"), 0)
            for table in ("sources", "documents", *_CATALOGS, "libraries", "entries", "docsets")
        }
        report["writes"]["links_ensured"] = 0
        writer = _Writer(store, report["writes"])
        _import_design(design, writer)
        _import_babel(babel, writer)
        return report
