"""Prepare a snapshot of the legacy brain through the public Store API.

The source is opened read-only. Plan and dry run count rows and enumerate file
formats without reading content. Apply to a dedicated target with its embedder
disabled and with the source writers stopped.
"""

from __future__ import annotations

import base64
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat


_APP = "faustus"
_SCHEMA = {
    "notes": ("owner", "path"),
    "entities": ("id",),
    "relations": ("id",),
    "relation_versions": ("version",),
    "links": ("owner", "src_path", "target", "dst_path", "label", "is_embed"),
    "mentions": ("entity_id", "source_ref"),
    "brain_ratified": ("owner", "ref"),
    "sync_state": ("owner", "path"),
    "vault_state": ("owner", "path"),
    "user_zones": ("owner", "path"),
    "trash": ("id",),
    "extraction_log": ("owner", "source_ref", "method"),
    "vault_refused": ("owner", "path"),
    "brain_meta": ("owner", "key"),
}
_DERIVED = ("notes_fts", "sync_runs")
_REQUIRED = {"notes", "entities", "relations", "links", "mentions"}
_FORMATS = {".md": "note", ".base": "base", ".canvas": "canvas"}
_MIN_VALID = datetime.min.replace(tzinfo=timezone.utc)
_OWNER_BAD = re.compile(r'[\\/:*?"<>|#^\[\]\x00-\x1f]+')
_VERSION = "brain-import-v1"


@contextmanager
def _source(source_path):
    supplied = Path(source_path).absolute()
    database = supplied / "brain.db" if supplied.is_dir() else supplied
    if not database.is_file():
        raise FileNotFoundError("Expected a source brain.db file or its containing directory")
    if _reparse(database) or _reparse(database.parent):
        raise ValueError("The source database and its directory must be ordinary paths")
    vault = database.parent / "vault"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        yield conn, vault


def _reparse(path):
    attributes = getattr(path.lstat(), "st_file_attributes", 0)
    return path.is_symlink() or bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _identifier(name):
    return '"' + name.replace('"', '""') + '"'


def _tables(conn):
    names = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_schema WHERE type='table'"
        )
    }
    missing = _REQUIRED - names
    if missing:
        raise ValueError("Missing brain tables: " + ", ".join(sorted(missing)))
    return {name: conn.execute(f"SELECT count(*) FROM {_identifier(name)}").fetchone()[0]
            for name in sorted(names)}


def _files(vault, differences):
    if not vault.exists() and not vault.is_symlink():
        differences["vault_absent"] += 1
        return
    if _reparse(vault) or not vault.is_dir():
        raise ValueError("The vault must be an ordinary directory")

    def on_error(error):
        raise OSError("Could not enumerate the source vault") from error

    for directory, dirs, names in os.walk(vault, onerror=on_error):
        root = Path(directory)
        dirs[:] = sorted(dirs)
        for name in dirs[:]:
            if _reparse(root / name):
                dirs.remove(name)
                differences["reparse_entries_skipped"] += 1
        for name in sorted(names):
            path = root / name
            if _reparse(path) or not path.is_file():
                differences["reparse_entries_skipped"] += 1
                continue
            yield path.relative_to(vault), path


def _plan(conn, vault):
    tables = _tables(conn)
    differences = Counter()
    files = list(_files(vault, differences))
    counts = Counter(relative.suffix.lower() or "(none)" for relative, _ in files)
    unknown_tables = {
        name: count for name, count in tables.items()
        if name not in _SCHEMA and name not in _DERIVED
        and not name.startswith(("notes_fts_", "sqlite_"))
    }
    return {
        "source_tables": tables,
        "vault_files": dict(sorted(counts.items())),
        "row_candidates": {name: tables[name] for name in _SCHEMA if name in tables},
        "derived_or_operational": {name: tables[name] for name in _DERIVED if name in tables},
        "unmapped_tables": unknown_tables,
        "differences": dict(differences),
    }, files


def plan(source_path) -> dict:
    """Count source tables and file formats without issuing writes or reading rows."""
    with _source(source_path) as (conn, vault):
        report, _ = _plan(conn, vault)
    return report


def _digest(*parts):
    encoded = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(encoded.encode("utf-8")).hexdigest()


def _uri(kind, *key):
    return f"hoard://{_APP}/{kind}/{_digest(*key)}"


def _scope(owner, project=""):
    # The legacy owner ACL is not a Mopple sphere. Stage each owner separately
    # until the director approves an explicit ACL and sphere mapping.
    return {"sphere": "personal", "project": project or None,
            "world": f"legacy-brain-{_digest(owner)}"}


def _owner_dir(owner):
    # Same case-preserving filename rule as the source, without importing it.
    name = _OWNER_BAD.sub(" ", owner or "_shared").strip().strip(".")
    name = " ".join(name.split())[:60].rstrip(" .") or "untitled"
    if re.fullmatch(r"(?i)CON|PRN|AUX|NUL|COM\d|LPT\d", name):
        return "_" + name
    return name


def _stamp(value):
    if not value:
        return None
    stamp = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)


def _source_ref(owner, ref):
    if ref.startswith("note:"):
        return _uri("note", owner, ref[5:])
    if ref.startswith("ent:"):
        return _uri("entity", owner, ref[4:])
    return None


def _text_for_store(text):
    return text.replace("\x00", "\ufffd")


def _rows(conn, names):
    return {
        name: [dict(row) for row in conn.execute(
            f"SELECT * FROM {_identifier(name)} ORDER BY "
            + ", ".join(_identifier(column) for column in columns)
        )] if name in names else []
        for name, columns in _SCHEMA.items()
    }


class _Import:
    def __init__(self, store, report):
        self.store = store
        self.report = report
        self.differences = Counter(report["differences"])
        self.completed = Counter()
        self.edge_keys = set()

    def write(self, category, key, method, **kwargs):
        # The target's atomic receipts bind the stable record key to its arguments.
        # A changed snapshot fails on the first conflicting receipt, even on resume.
        try:
            result = getattr(self.store, method)(
                **kwargs, by_app=_APP, idempotency_key=f"{_VERSION}:{_digest(category, key)}"
            )
        except Exception as error:
            # Error messages from SQLite or the store may contain private values.
            # Retain counts and the exception class, without propagating its text.
            self.report["error"] = {"category": category, "type": type(error).__name__}
            raise _Interrupted from None
        self.completed[category] += 1
        return result

    def item(self, category, uri, kind, owner, *, project="", title="", text="",
             metadata, ref=""):
        self.write(category, uri, "put_item", uri=uri, kind=kind,
                   title=_text_for_store(title), text=_text_for_store(text),
                   scope=_scope(owner, project),
                   source={"uri": uri, "reference": ref, "table_or_format": category},
                   meta=metadata)

    def edge(self, category, source, target, rel, scope, archive, *, label="", start=None, end=None):
        key = (source, target, rel)
        if key in self.edge_keys:
            self.differences["duplicate_edge_occurrences"] += 1
            return
        self.edge_keys.add(key)
        self.write(category, key, "link", from_uri=source, to_uri=target, rel=rel,
                   from_label=_text_for_store(label), scope=scope,
                   source={"record": archive}, valid_from=start, valid_to=end)

    def archive(self, table, row, key, owner, project=""):
        uri = _uri("brain-record", table, *key)
        self.item(table, uri, "brain-record", owner, project=project,
                  metadata={"table": table, "row": row})
        return uri


class _Interrupted(Exception):
    """Stop after a target failure while retaining the aggregate progress report."""


def _decode(raw):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("utf-8-sig", errors="replace")
    extra = {}
    if text.encode("utf-8") != raw or "\x00" in text:
        extra["original_bytes_base64"] = base64.b64encode(raw).decode("ascii")
    return text, extra


def _partition_files(rows, files, migration):
    owners = {row["owner"] for values in rows.values() for row in values if "owner" in row}
    owners.add("")
    by_dir = {}
    for owner in sorted(owners):
        key = _owner_dir(owner).casefold()
        if key in by_dir:
            raise ValueError("Two source owners share a vault directory")
        by_dir[key] = owner
    for relative, path in files:
        if len(relative.parts) < 2:
            migration.differences["files_outside_owner_partitions"] += 1
            continue
        folder, *parts = relative.parts
        if folder.casefold() not in by_dir:
            # A folder name is not proof of the original principal.
            migration.differences["files_in_unknown_owner_partitions"] += 1
            continue
        extension = relative.suffix.lower()
        category = _FORMATS.get(extension)
        if category and ".trash" in parts[:-1]:
            category = "vault-trash-file"
        if category is None:
            migration.differences["other_vault_files"] += 1
            continue
        yield by_dir[folder.casefold()], "/".join(parts), category, path


def _vault_items(migration, rows, vault_data, fts):
    indexed = {(row["owner"], row["path"]): row for row in rows["notes"]}
    disk_notes = set()
    for owner, relative, category, raw in vault_data:
        text, metadata = _decode(raw)
        key = (owner, relative)
        row = indexed.get(key) if category == "note" else None
        metadata.update({"vault_path": relative, "owner": owner})
        if category == "note":
            disk_notes.add(key)
            if row is None:
                migration.differences["file_only_notes"] += 1
            elif row["hash"] and sha256(text.encode("utf-8")).hexdigest() != row["hash"]:
                migration.differences["markdown_differs_from_index"] += 1
            if row is not None:
                metadata["row"] = row
        if category == "vault-trash-file":
            metadata["content"] = text
            text = ""
        migration.item("vault_" + category, _uri(category, *key), category, owner,
                       title=(row["title"] if row else Path(relative).stem) if category != "vault-trash-file" else "",
                       text=text, metadata=metadata, ref=row["source"] if row else "")
    for key in sorted(indexed.keys() - disk_notes):
        row = indexed[key]
        body = fts.get(key)
        migration.differences["index_only_notes"] += 1
        if body is None:
            migration.differences["index_only_notes_without_fts"] += 1
        migration.item("index_only_note", _uri("note", *key), "note", key[0],
                       title=row["title"], text=body or "", ref=row["source"],
                       metadata={"row": row, "body_format": "folded_fts" if body is not None else "missing"})
    migration.differences["fts_only_rows"] += len(fts.keys() - indexed.keys())
    return {_uri("note", *key): _scope(key[0]) for key in indexed.keys() | disk_notes}


def _entities(migration, rows):
    scopes = {}
    for row in rows:
        owner = row["owner"]
        uri = _uri("entity", owner, row["id"])
        scopes[uri] = _scope(owner, row["project"])
        hidden = bool(row["hidden"] or row["merged_into"])
        migration.item("entities", uri, "entity", owner, project=row["project"],
                       title="" if hidden else row["name"], text="" if hidden else row["summary"],
                       metadata={"row": row})
        if hidden:
            migration.write("hidden_entities", uri, "silence", uri=uri, scope=scopes[uri])
    return scopes


def _citation(owner, ref):
    uri = _source_ref(owner, ref)
    return {"reference": ref, "uri": uri} if uri else {"reference": ref}


def _relations(migration, rows, scopes, ratified):
    candidates = []
    groups = defaultdict(list)
    for row in rows:
        owner, ident = row["owner"], row["id"]
        archive = migration.archive("relations", row, (ident,), owner, row["project"])
        source = _uri("entity", owner, row["src"])
        target = _uri("entity", owner, row["dst"]) if row["dst"] else None
        scope = _scope(owner, row["project"])
        if source not in scopes or (target is not None and target not in scopes):
            migration.differences["relation_missing_endpoint"] += 1
            continue
        if scopes[source] != scope or (target is not None and scopes[target] != scope):
            migration.differences["relation_scope_mismatch"] += 1
            continue
        if row["status"] == "retracted":
            migration.differences["retracted_relations_archive_only"] += 1
            continue
        try:
            start = _stamp(row["valid_from"]) or _MIN_VALID
            end = _stamp(row["valid_until"])
            refs = json.loads(row["evidence"] or "[]")
            if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
                raise ValueError("Expected a list of source refs")
            if (end is not None and end <= start) or not row["rel"].strip() or "\x00" in row["rel"]:
                raise ValueError("Unrepresentable interval or predicate")
        except (ValueError, OverflowError):
            migration.differences["invalid_relation_projection"] += 1
            continue
        if row["status"] == "active" and target:
            migration.edge("relation_edges", source, target, row["rel"], scope, archive,
                           start=start.isoformat(), end=end.isoformat() if end else None)
        mark = ratified.get((owner, f"rel:{ident}"))
        candidate = (row, archive, source, target, scope, start, end, refs, mark)
        candidates.append(candidate)
        if mark is not None:
            groups[source, row["rel"]].append(candidate)

    conflicts = set()
    for group in groups.values():
        group.sort(key=lambda entry: entry[5])
        for index, current in enumerate(group):
            for other in group[index + 1:]:
                if current[6] is not None and current[6] <= other[5]:
                    break
                conflicts.update((current[1], other[1]))

    for row, archive, source, target, scope, start, end, refs, mark in candidates:
        if archive in conflicts:
            migration.differences["overlapping_ratifications_archive_only"] += 1
            continue
        migration.write(
            "fact_projections", archive, "put_fact", entity_uri=source, attribute=row["rel"],
            value={"entity_uri": target} if target else row["dst_value"],
            valid_from=start.isoformat(), valid_to=end.isoformat() if end else None,
            evidence={"record": archive, "citations": [_citation(row["owner"], ref) for ref in refs],
                      "asserted_at": row["asserted_at"], "legacy_status": row["status"],
                      "ratification": mark},
            state="ratified" if mark is not None else "proposed", scope=scope,
            source={"record": archive},
        )


def _links_and_mentions(migration, rows, scopes):
    occurrences = Counter()
    for row in rows["links"]:
        owner = row["owner"]
        key = tuple(row[column] for column in _SCHEMA["links"])
        occurrences[key] += 1
        archive = migration.archive("links", row, (*key, occurrences[key]), owner)
        source = _uri("note", owner, row["src_path"])
        if source not in scopes or not row["dst_path"]:
            migration.differences["unresolved_or_missing_wikilinks"] += 1
            continue
        target = _uri("note", owner, row["dst_path"])
        if target not in scopes:
            migration.differences["unresolved_or_missing_wikilinks"] += 1
            continue
        rel = "embeds" if row["is_embed"] else "wikilink"
        migration.edge("wikilink_edges", source, target, rel, scopes[source], archive,
                       label=row["label"])

    for row in rows["mentions"]:
        owner = row["owner"]
        key = tuple(row[column] for column in _SCHEMA["mentions"])
        archive = migration.archive("mentions", row, key, owner)
        source = _source_ref(owner, row["source_ref"])
        target = _uri("entity", owner, row["entity_id"])
        if source not in scopes or target not in scopes or scopes[source] != scopes[target]:
            migration.differences["mentions_without_same_scope_endpoint"] += 1
            continue
        migration.edge("mention_edges", source, target, "mentions", scopes[source], archive)


def run(source_path, store, dry_run=True) -> dict:
    """Import a frozen snapshot, or return the counts-only plan by default.

    A stopped attempt can be run again with the same snapshot and destination.
    Writes completed or replayed are counted without emitting record content.
    """
    if dry_run:
        return {**plan(source_path), "dry_run": True}
    with _source(source_path) as (conn, vault):
        report, files = _plan(conn, vault)
        rows = _rows(conn, report["source_tables"])
        fts = {}
        if "notes_fts" in report["source_tables"]:
            fts = {(row["owner"], row["path"]): row["body"] for row in conn.execute(
                "SELECT owner, path, body FROM notes_fts ORDER BY rowid")}
    migration = _Import(store, report)
    vault_data = [(owner, relative, category, path.read_bytes())
                  for owner, relative, category, path in _partition_files(rows, files, migration)]
    fingerprint = _digest(
        report, rows, sorted(fts.items()),
        [(owner, path, kind, sha256(raw).hexdigest()) for owner, path, kind, raw in vault_data],
    )
    try:
        migration.item("snapshot", _uri("brain-record", "snapshot"), "brain-record", "",
                       metadata={"migration_version": _VERSION, "fingerprint": fingerprint})
        scopes = _vault_items(migration, rows, vault_data, fts)
        scopes.update(_entities(migration, rows["entities"]))
        ratified = {(row["owner"], row["ref"]): row for row in rows["brain_ratified"]}
        projects = {(row["owner"], row["id"]): row["project"] for row in rows["relations"]}
        for table in sorted(_SCHEMA.keys() - {"notes", "entities", "relations", "links", "mentions"}):
            for row in rows[table]:
                key = tuple(row[column] for column in _SCHEMA[table])
                migration.archive(table, row, key, row["owner"],
                                  projects.get((row["owner"], row.get("relation_id")), ""))
        _relations(migration, rows["relations"], scopes, ratified)
        _links_and_mentions(migration, rows, scopes)
    except _Interrupted:
        pass
    return {
        **report, "dry_run": False, "complete": "error" not in report,
        "written_or_replayed": dict(sorted(migration.completed.items())),
        "differences": {key: value for key, value in sorted(migration.differences.items()) if value},
    }
