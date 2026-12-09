"""Import or reconcile a snapshot of the legacy brain through the public Store API.

The source is opened read-only. Plan and a dry run without a destination count
rows and enumerate file formats without reading content. With a destination,
a later snapshot of the same source is reconciled: additions, changes and
removals are written, and nothing already imported is duplicated. Apply with
the destination's embedder disabled and with the source writers stopped.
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
    """Collect the writes a snapshot implies, in the order the first load issued them."""

    def __init__(self, report):
        self.report = report
        self.differences = Counter(report["differences"])
        self.operations = []
        self.edge_keys = set()

    def write(self, category, key, method, **kwargs):
        self.operations.append((category, key, method, kwargs))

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


# Reconciliation against the destination.
#
# The Store keeps one current row per item and per edge, plus fact rows with a
# recorded interval. A later snapshot is compared with that current state:
# what is missing is added, what differs is written again (the Store records
# the new transaction time, the valid time is kept), and what the source no
# longer has is closed: edges get a valid_to, facts are superseded and items
# are silenced. Nothing is deleted.

_BRAIN_KINDS = ("note", "base", "canvas", "vault-trash-file", "entity", "brain-record")
_RECORD_PREFIX = f"hoard://{_APP}/brain-record/"
_ENTITY_PREFIX = f"hoard://{_APP}/entity/"
_SETTLE_PASSES = 3


def _dump(value):
    # The Store's own canonical JSON, so stored text compares byte for byte.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(value):
    return None if value is None else sha256(value.encode("utf-8")).hexdigest()


def _instant(value):
    if value is None:
        return None
    stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _scope_key(scope):
    return (scope.get("sphere") or "personal", scope.get("project") or "", scope.get("world") or "")


def _scope_dict(sphere, project, world):
    return {"sphere": sphere, "project": project or None, "world": world or None}


def _prefix_range(prefix):
    # Every brain URI continues with a lowercase hex digest, so this range is exact.
    return prefix, prefix[:-1] + "0"


def _inventory(store):
    """Read the destination's current brain rows, read-only, or None for a store without a file."""
    path = getattr(store, "path", None)
    if path is None:
        return None
    path = Path(path)
    inventory = {"items": {}, "edges": {}, "facts": defaultdict(list), "fact_marks": {}}
    if not path.is_file():
        return inventory
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.create_function("brain_hash", 1, _hash, deterministic=True)
        conn.execute("BEGIN")
        for kind in _BRAIN_KINDS:
            for row in conn.execute("""
                SELECT i.uri, i.kind, brain_hash(i.title) AS title, brain_hash(i.text) AS text,
                       brain_hash(i.meta) AS meta, i.sphere, i.project, i.world, i.silenced_at,
                       i.recorded_from, s.payload AS source,
                       CASE WHEN i.kind = 'brain-record' AND json_valid(i.meta)
                            THEN json_extract(i.meta, '$.table') END AS archive_table
                FROM items i LEFT JOIN sources s ON s.uri = i.source_uri
                WHERE i.uri >= ? AND i.uri < ?
            """, _prefix_range(f"hoard://{_APP}/{kind}/")):
                inventory["items"][row["uri"]] = dict(row)
        for row in conn.execute("""
            SELECT e.from_uri, e.to_uri, e.rel, e.sphere, e.project, e.world, e.from_label,
                   e.to_label, e.valid_from, e.valid_to, e.recorded_from, s.payload AS source
            FROM edges e JOIN sources s ON s.uri = e.source_uri
            WHERE e.from_uri >= ? AND e.from_uri < ?
        """, _prefix_range(f"hoard://{_APP}/")):
            source = json.loads(row["source"])
            if not (isinstance(source, dict) and str(source.get("record", "")).startswith(_RECORD_PREFIX)):
                continue
            if any(not uri.startswith(tuple(f"hoard://{_APP}/{kind}/" for kind in _BRAIN_KINDS))
                   for uri in (row["from_uri"], row["to_uri"])):
                continue
            identity = (row["from_uri"], row["to_uri"], row["rel"],
                        (row["sphere"], row["project"], row["world"]))
            inventory["edges"][identity] = {**dict(row), "source": source}
        for row in conn.execute("""
            SELECT uri, entity_uri, attribute, value, evidence, state, sphere, project, world,
                   valid_from, valid_to, recorded_from, recorded_to
            FROM facts WHERE entity_uri >= ? AND entity_uri < ?
        """, _prefix_range(_ENTITY_PREFIX)):
            try:
                evidence = json.loads(row["evidence"])
            except (TypeError, ValueError):
                continue
            record = evidence.get("record") if isinstance(evidence, dict) else None
            if not isinstance(record, str) or not record.startswith(_RECORD_PREFIX):
                continue
            marks = inventory["fact_marks"]
            marks[record] = max(marks.get(record) or "", row["recorded_from"])
            if row["recorded_to"] is None and row["state"] in ("proposed", "ratified"):
                inventory["facts"][record].append(dict(row))
    return inventory


def _item_signature(arguments):
    return (arguments["kind"], _hash(arguments["title"]), _hash(arguments["text"]),
            _hash(_dump(arguments["meta"])), _scope_key(arguments["scope"]),
            _dump(arguments["source"]))


def _stored_item_signature(row):
    source = _dump(json.loads(row["source"])) if row["source"] is not None else None
    return (row["kind"], row["title"], row["text"], row["meta"],
            (row["sphere"], row["project"], row["world"]), source)


def _edge_matches(arguments, row):
    if arguments["valid_from"] is not None and _instant(arguments["valid_from"]) != _instant(row["valid_from"]):
        return False
    return (row["from_label"] == arguments["from_label"] and row["to_label"] == ""
            and row["source"] == arguments["source"]
            and _instant(arguments["valid_to"]) == _instant(row["valid_to"]))


def _fact_signature(entity, attribute, value, evidence, state, scope, start, end):
    return (entity, attribute, value, evidence, state, scope, _instant(start), _instant(end))


def _planned_fact_signature(arguments):
    return _fact_signature(arguments["entity_uri"], arguments["attribute"], _dump(arguments["value"]),
                           _dump(arguments["evidence"]), arguments["state"],
                           _scope_key(arguments["scope"]), arguments["valid_from"], arguments["valid_to"])


def _stored_fact_signature(row):
    return _fact_signature(row["entity_uri"], row["attribute"], row["value"], row["evidence"],
                           row["state"], (row["sphere"], row["project"], row["world"]),
                           row["valid_from"], row["valid_to"])


def _overlaps(first, second):
    start_a, end_a = _instant(first[0]), _instant(first[1])
    start_b, end_b = _instant(second[0]), _instant(second[1])
    return (end_b is None or start_a < end_b) and (end_a is None or start_b < end_a)


def _removed_category(row):
    if row["kind"] == "brain-record":
        return row["archive_table"] or "snapshot"
    return row["kind"]


class _Plan:
    """The writes that bring the destination to the snapshot, by stage."""

    def __init__(self):
        self.writes = []
        self.changes = {name: Counter() for name in ("added", "changed", "removed", "unchanged")}
        self.differences = Counter()

    def add(self, stage, category, change, method, arguments, key):
        self.writes.append((stage, category, change, method, arguments, key))
        if change in self.changes:
            self.changes[change][category] += 1


def _reconcile(operations, inventory, fingerprint, now):
    """Compare the planned writes with the destination and return what must be written."""
    plan = _Plan()

    def key(category, identity, mark):
        return f"{_VERSION}:" + _digest(category, identity, "reconcile", fingerprint, mark)

    items, hidden, edges, facts = {}, set(), {}, {}
    for category, identity, method, arguments in operations:
        if method == "put_item":
            items[arguments["uri"]] = (category, identity, arguments)
        elif method == "silence":
            hidden.add(arguments["uri"])
        elif method == "link":
            edges[(arguments["from_uri"], arguments["to_uri"], arguments["rel"],
                   _scope_key(arguments["scope"]))] = (category, identity, arguments)
        elif method == "put_fact":
            facts[arguments["evidence"]["record"]] = (category, identity, arguments)

    # 1. Close the edges the snapshot no longer has, before any endpoint changes scope.
    for identity, row in sorted(inventory["edges"].items()):
        if identity in edges:
            continue
        if row["valid_to"] is not None and row["valid_to"] <= now:
            plan.changes["unchanged"]["closed_edges"] += 1
            continue
        if row["valid_from"] >= now:
            plan.differences["removed_edges_not_yet_valid"] += 1
            continue
        arguments = dict(from_uri=row["from_uri"], to_uri=row["to_uri"], rel=row["rel"],
                         from_label=row["from_label"], to_label=row["to_label"],
                         scope=_scope_dict(*identity[3]), source=row["source"], valid_to=now)
        plan.add(1, "edges", "removed", "link", arguments,
                 key("close-edge", identity, row["recorded_from"]))

    # 2. Supersede the fact rows no planned projection keeps. The Store retires
    #    every overlapping row with the same value, so step 6 re-asserts the
    #    unchanged projections that share it.
    pending_facts, superseded = [], []
    for record in sorted(inventory["facts"].keys() | facts.keys()):
        rows = inventory["facts"].get(record, [])
        planned = facts.get(record)
        if planned is not None:
            wanted = _planned_fact_signature(planned[2])
            if any(_stored_fact_signature(row) == wanted for row in rows):
                pending_facts.append((record, planned, "unchanged"))
                continue
            pending_facts.append((record, planned, "changed" if rows else "added"))
        for row in rows:
            scope = (row["sphere"], row["project"], row["world"])
            arguments = dict(entity_uri=row["entity_uri"], attribute=row["attribute"],
                             value=json.loads(row["value"]), valid_from=row["valid_from"],
                             valid_to=row["valid_to"], evidence=json.loads(row["evidence"]),
                             state="superseded", scope=_scope_dict(*scope), source={"record": record})
            superseded.append((row["entity_uri"], row["attribute"], row["value"], scope,
                               (row["valid_from"], row["valid_to"])))
            plan.add(2, "fact_projections", "removed" if planned is None else "replaced", "put_fact",
                     arguments, key("supersede-fact", row["uri"], row["recorded_from"]))

    # 3-4. Items: add or rewrite, and restore what the source shows again.
    for uri, (category, identity, arguments) in items.items():
        row = inventory["items"].get(uri)
        mark = row["recorded_from"] if row else None
        if row is None:
            plan.add(3, category, "added", "put_item", arguments, key(category, identity, mark))
        elif _stored_item_signature(row) != _item_signature(arguments):
            plan.add(3, category, "changed", "put_item", arguments, key(category, identity, mark))
        else:
            plan.changes["unchanged"][category] += 1
        if row is not None and row["silenced_at"] is not None and uri not in hidden:
            plan.add(4, category, "restored", "restore", {"uri": uri, "scope": arguments["scope"]}, None)

    # 5. Edges: add, rewrite or reopen.
    for identity, (category, edge_key, arguments) in edges.items():
        row = inventory["edges"].get(identity)
        if row is None:
            plan.add(5, category, "added", "link", arguments, key(category, edge_key, None))
        elif not _edge_matches(arguments, row):
            plan.add(5, category, "changed", "link", arguments, key(category, edge_key, row["recorded_from"]))
        else:
            plan.changes["unchanged"][category] += 1

    # 6. Facts: assert what is new or changed, and what step 2 retires as a side effect.
    for record, (category, identity, arguments), change in pending_facts:
        mark = inventory["fact_marks"].get(record)
        if change == "unchanged":
            value = _dump(arguments["value"])
            interval = (arguments["valid_from"], arguments["valid_to"])
            scope = _scope_key(arguments["scope"])
            if not any(entry[:4] == (arguments["entity_uri"], arguments["attribute"], value, scope)
                       and _overlaps(entry[4], interval) for entry in superseded):
                plan.changes["unchanged"][category] += 1
                continue
            change = "reasserted"
        plan.add(6, category, change, "put_fact", arguments, key(category, identity, mark))

    # 7. Silence hidden entities and everything the source no longer has.
    for uri, row in sorted(inventory["items"].items()):
        if row["silenced_at"] is not None:
            continue
        scope = _scope_dict(row["sphere"], row["project"], row["world"])
        if uri in hidden:
            plan.add(7, "hidden_entities", "silenced", "silence", {"uri": uri, "scope": scope}, None)
        elif uri not in items:
            plan.add(7, _removed_category(row), "removed", "silence", {"uri": uri, "scope": scope}, None)
    for uri in sorted(hidden - inventory["items"].keys()):
        plan.add(7, "hidden_entities", "silenced", "silence", {"uri": uri, "scope": items[uri][2]["scope"]}, None)

    plan.writes.sort(key=lambda write: write[0])
    return plan


def _apply(store, plan, accepted, report):
    for _, category, _, method, arguments, key in plan.writes:
        try:
            options = {"idempotency_key": key} if key is not None else {}
            getattr(store, method)(**arguments, by_app=_APP, **options)
        except Exception as error:
            if (method == "put_fact" and arguments.get("state") == "superseded"
                    and type(error) is ValueError):
                # Another supersession in this run already retired the row.
                plan.differences["facts_already_retired"] += 1
                continue
            # Error messages from SQLite or the store may contain private values.
            # Retain counts and the exception class, without propagating its text.
            report["error"] = {"category": category, "type": type(error).__name__}
            raise _Interrupted from None
        accepted[category] += 1


def _expected(plan):
    return Counter(category for _, category, _, _, _, _ in plan.writes)


def _load(source_path):
    with _source(source_path) as (conn, vault):
        report, files = _plan(conn, vault)
        rows = _rows(conn, report["source_tables"])
        fts = {}
        if "notes_fts" in report["source_tables"]:
            fts = {(row["owner"], row["path"]): row["body"] for row in conn.execute(
                "SELECT owner, path, body FROM notes_fts ORDER BY rowid")}
    migration = _Import(report)
    vault_data = [(owner, relative, category, path.read_bytes())
                  for owner, relative, category, path in _partition_files(rows, files, migration)]
    fingerprint = _digest(
        report, rows, sorted(fts.items()),
        [(owner, path, kind, sha256(raw).hexdigest()) for owner, path, kind, raw in vault_data],
    )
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
    return report, migration, fingerprint


def _replay(store, migration, report):
    """Write every planned operation under its first-load key (a store without a readable file)."""
    accepted = Counter()
    for category, key, method, arguments in migration.operations:
        try:
            getattr(store, method)(**arguments, by_app=_APP,
                                   idempotency_key=f"{_VERSION}:{_digest(category, key)}")
        except Exception as error:
            # The receipt binds the key to its arguments: a changed snapshot fails here.
            report["error"] = {"category": category, "type": type(error).__name__}
            break
        accepted[category] += 1
    return accepted


def run(source_path, store, dry_run=True) -> dict:
    """Reconcile a snapshot with the destination, or return the counts-only plan.

    Without a destination a dry run is the plan. With one, the dry run reports
    how many records would be added, changed and removed, without writing. An
    apply writes only those differences, so the same snapshot applied twice
    writes nothing the second time, and a stopped run can simply be repeated.
    The report carries counts and categories, never record content.
    """
    inventory = _inventory(store) if store is not None else None
    if dry_run and inventory is None:
        return {**plan(source_path), "dry_run": True}
    report, migration, fingerprint = _load(source_path)
    differences = migration.differences
    if inventory is None:
        expected = Counter(category for category, _, _, _ in migration.operations)
        accepted = _replay(store, migration, report)
        changes = {"added": sum(expected.values())}
        detail = {"added": dict(sorted(expected.items()))}
        passes = 1
    else:
        first = _reconcile(migration.operations, inventory, fingerprint,
                           _instant(datetime.now(timezone.utc)))
        expected, accepted, passes = _expected(first), Counter(), 0
        detail = {name: dict(sorted(counts.items())) for name, counts in first.changes.items()}
        changes = {name: sum(counts.values()) for name, counts in first.changes.items()}
        for _, _, change, _, _, _ in first.writes:
            if change in ("restored", "silenced", "replaced", "reasserted"):
                changes[change] = changes.get(change, 0) + 1
        differences.update(first.differences)
        if not dry_run:
            current = first
            try:
                while current.writes and passes < _SETTLE_PASSES:
                    passes += 1
                    if passes > 1:
                        expected += _expected(current)
                    _apply(store, current, accepted, report)
                    differences["facts_already_retired"] += current.differences["facts_already_retired"]
                    # Fact supersession can retire rows of a sibling projection. Compare
                    # again, which also proves the destination now matches the snapshot.
                    current = _reconcile(migration.operations, _inventory(store), fingerprint,
                                         _instant(datetime.now(timezone.utc)))
                if current.writes:
                    differences["unsettled_after_passes"] += len(current.writes)
            except _Interrupted:
                pass
    remaining = {category: count - accepted[category] for category, count in sorted(expected.items())
                 if count - accepted[category]}
    result = {
        "dry_run": dry_run,
        "changes": changes,
        **report,
        "expected": dict(sorted(expected.items())),
        "accepted": dict(sorted(accepted.items())),
        "remaining": remaining,
        "reconcile": detail,
        "passes": passes,
    }
    if not dry_run:
        result["complete"] = ("error" not in report and not remaining
                              and not differences["unsettled_after_passes"])
        result["written_or_replayed"] = dict(sorted(accepted.items()))
    result["differences"] = {key: value for key, value in sorted(differences.items()) if value}
    return result
