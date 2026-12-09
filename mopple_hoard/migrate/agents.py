"""Import or reconcile a reviewed snapshot of agent knowledge through the Store API.

The snapshot root holds the coding agent's memory (``MEMORY.md``), the shared protocols
(``AGENTS.md``, ``CRITERIOS.md`` and the ``AGENTS.md`` of three launchers) and, optionally,
``agents-migration.json``: the reviewed Markdown chosen from ``Research/`` and ``notes/``, each
with its SHA-256 and an explicit scope.

The first load and every later snapshot go through the same path. The destination's rows that
this importer owns (``hoard://agents/note/`` and ``hoard://agents/document/`` written by
``codex`` or ``agents`` with an importer citation) are read read-only and compared with the
snapshot: new entries are added, entries that differ (text, title, metadata, citation, scope or
writer) are written again under the same URI, entries the snapshot no longer has are silenced,
and a silenced entry that comes back is restored. Nothing is deleted. The same snapshot applied
twice writes nothing, and a stopped run is resumed by running it again.

What counts as "no longer has" is deliberately narrow, so an incomplete snapshot never hides
what was imported:

* a fixed file that is missing or empty keeps its entries (``missing``/``empty``, ``kept``);
* a fixed file that is present retires its sections past the new end;
* without ``agents-migration.json`` the library is left alone; with it, a document that is no
  longer selected is silenced (``{"files": []}`` retires every library document).

Scopes: the memory and the protocols are the agents' own general knowledge and go to the
personal sphere with no project and no world. Each selected library document carries the scope
its selection declares; a document taken from a project's folder names that project.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat


_FIXED = {
    "MEMORY.md": "memory",
    "AGENTS.md": "mirror",
    "CRITERIOS.md": "mirror",
    "Agents/cursor/AGENTS.md": "mirror",
    "Agents/faustus-agora/AGENTS.md": "mirror",
    "Agents/gemini-agora/AGENTS.md": "mirror",
}
_COLLECTIONS = ("Research", "notes")
_MANIFEST = "agents-migration.json"
_EXCLUDED = {
    "backup", "backups", "bench", "cache", "data", "evidence", "fixture", "fixtures",
    "log", "logs", "node_modules", "qa", "repro", "scratch", "test", "tests",
    "tmp", "trace", "traces", "venv", "worktree", "worktrees",
}
_CHUNK_SIZE = 4_000
_FENCE = re.compile(r"^ {0,3}(?P<mark>~{3,}|`{3,})(?P<tail>.*)$")
_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")

VERSION = "agents-v2"
WRITERS = ("codex", "agents")
NOTE_PREFIX = "hoard://agents/note/"
DOCUMENT_PREFIX = "hoard://agents/document/"
PERSONAL = {"sphere": "personal", "project": None, "world": None}
CHANGES = ("added", "changed", "removed", "restored", "unchanged", "kept")


def _digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _dump(value):
    # The Store's canonical JSON, so a planned revision equals the stored one.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _stat(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("Source paths must not traverse symlinks or reparse points")
    return info


def _file(root, relative, *, library=False):
    path = root
    for part in PurePosixPath(relative).parts[:-1]:
        path /= part
        info = _stat(path)
        if info is None:
            return None
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Expected a source directory")
        if library and _stat(path / ".git") is not None:
            raise ValueError("A library selection crosses a repository boundary")
    path /= PurePosixPath(relative).name
    info = _stat(path)
    if info is None:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Expected a regular source file")
    return path


def _scope(value=None):
    if value is None:
        return dict(PERSONAL)
    if (
        not isinstance(value, dict)
        or value.get("sphere") not in ("personal", "work", "freelance")
        or value.keys() - {"sphere", "project", "world"}
        or any(
            value.get(key) is not None
            and (not isinstance(value[key], str) or not value[key].strip())
            for key in ("project", "world")
        )
    ):
        raise ValueError("Invalid source scope")
    return {"sphere": value["sphere"], "project": value.get("project"), "world": value.get("world")}


def _excluded(part):
    lower = part.casefold()
    return (
        lower.startswith((".", "_"))
        or lower in _EXCLUDED
        or bool(_EXCLUDED.intersection(re.split(r"[-_. ]+", lower)))
    )


def _read_manifest(root):
    path = _file(root, _MANIFEST)
    if path is None:
        return None
    try:
        manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    except (UnicodeError, ValueError):
        raise ValueError("Expected a UTF-8 JSON selection manifest") from None
    if not isinstance(manifest, dict) or set(manifest) != {"files"} or not isinstance(manifest["files"], list):
        raise ValueError("Expected a selection manifest with a files list")
    files = {}
    seen = set()
    for entry in manifest["files"]:
        if not isinstance(entry, dict) or set(entry) != {"path", "sha256", "scope"}:
            raise ValueError("Each selection needs path, sha256 and scope")
        relative = entry["path"]
        if not isinstance(relative, str) or any(char in relative for char in "\\:\0"):
            raise ValueError("Expected a relative Markdown selection")
        parts = relative.split("/")
        if (
            len(parts) < 2
            or parts[0] not in _COLLECTIONS
            or any(not part or part != part.rstrip(" .") or _excluded(part) for part in parts[1:])
            or not relative.casefold().endswith(".md")
        ):
            raise ValueError("Selection includes a path outside the Markdown collections")
        folded = relative.casefold()
        if folded in seen:
            raise ValueError("Duplicate Markdown selection")
        seen.add(folded)
        checksum = entry["sha256"]
        if not isinstance(checksum, str) or not re.fullmatch(r"[a-f0-9]{64}", checksum):
            raise ValueError("Expected a lowercase SHA-256 digest")
        if entry["scope"] is None:
            raise ValueError("Each selection needs an explicit scope")
        files[relative] = (checksum, _scope(entry["scope"]))
    return files


def _chunks(text):
    """Split at Markdown headings and size boundaries, preserving source coordinates."""
    line_offsets = [0]
    boundaries = [0]
    fence = None
    offset = 0
    for line in text.splitlines(keepends=True):
        if offset and fence is None and _HEADING.match(line):
            boundaries.append(offset)
        match = _FENCE.match(line)
        if match:
            mark, tail = match.group("mark", "tail")
            if fence is None:
                fence = mark
            elif mark[0] == fence[0] and len(mark) >= len(fence) and not tail.strip():
                fence = None
        offset += len(line)
        line_offsets.append(offset)
    boundaries.append(len(text))

    for start, section_end in zip(boundaries, boundaries[1:]):
        while start < section_end:
            end = min(start + _CHUNK_SIZE, section_end)
            if end < section_end:
                last_line_end = line_offsets[bisect_right(line_offsets, end) - 1]
                if last_line_end > start:
                    end = last_line_end
            first_line = bisect_right(line_offsets, start)
            last_line = bisect_right(line_offsets, end - 1)
            first_col = start - line_offsets[first_line - 1] + 1
            last_col = end - line_offsets[last_line - 1]
            yield {"locator": f"L{first_line}:{first_col}-L{last_line}:{last_col}", "text": text[start:end]}
            start = end


def _entries(relative, disposition, raw, scope):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError:
        raise ValueError("Selected source must be UTF-8 Markdown") from None
    if not text.strip():
        return []
    checksum = sha256(raw).hexdigest()
    by_app = "codex" if disposition == "memory" else "agents"
    citation = {"path": relative, "sha256": checksum, "disposition": disposition}
    title = PurePosixPath(relative).stem
    chunks = list(_chunks(text)) if disposition in {"memory", "library"} else []

    if disposition == "library":
        uri = f"{DOCUMENT_PREFIX}{_digest(relative.casefold())}"
        return [("add_document", dict(
            uri=uri, title=title, origin=citation, chunks=chunks, scope=scope, by_app=by_app,
        ))]

    sections = chunks or [{"locator": "file", "text": text}]
    entries = []
    for slot, section in enumerate(sections, 1):
        locator = section["locator"]
        uri = f"{NOTE_PREFIX}{_digest(f'{relative.casefold()}#{slot}')}"
        if disposition == "memory":
            title = f"Codex memory ({locator})"
        meta = {"legacy_kind": "memory"} if disposition == "memory" else {
            "authority": "disk", "review_state": "ratified",
        }
        entries.append(("put_item", dict(
            uri=uri, kind="note", title=title, text=section["text"], scope=scope,
            source={**citation, "locator": locator}, meta=meta, by_app=by_app,
        )))
    return entries


def _prepare(source_path):
    """Read the snapshot: the counts-only report, the planned writes and what they speak for."""
    root = Path(source_path).absolute()
    info = _stat(root)
    if info is None or not stat.S_ISDIR(info.st_mode):
        raise ValueError("Expected an agent workspace directory")
    manifest = _read_manifest(root)
    selections = manifest or {}
    report = {
        "files": dict.fromkeys(("memory", "mirror", "library"), 0), "items": 0, "chunks": 0, "empty": 0,
        "missing": [], "selection_manifest": manifest is not None,
    }
    operations = []
    # Fixed files whose current entries this snapshot speaks for: present and not empty.
    # The library is spoken for as a whole when a selection manifest is present.
    covered = set()
    candidates = {**_FIXED, **dict.fromkeys(selections, "library")}
    for relative, disposition in candidates.items():
        path = _file(root, relative, library=disposition == "library")
        if path is None:
            if disposition == "library":
                raise ValueError("Selected Markdown file is missing")
            report["missing"].append(relative)
            continue
        raw = path.read_bytes()
        scope = _scope()
        if disposition == "library":
            checksum, scope = selections[relative]
            if sha256(raw).hexdigest() != checksum:
                raise ValueError("Selected Markdown file differs from its reviewed digest")
        entries = _entries(relative, disposition, raw, scope)
        report["files"][disposition] += 1
        report["empty"] += not entries
        report["chunks"] += sum(len(args.get("chunks", ())) for _, args in entries)
        operations.extend(entries)
        if entries and disposition != "library":
            covered.add(relative.casefold())
    report["items"] = len(operations)
    scopes = [args["scope"] for _, args in operations]
    report["scopes"] = {
        "personal_general": sum(scope == PERSONAL for scope in scopes),
        "with_project": sum(scope["project"] is not None for scope in scopes),
        "other": sum(scope != PERSONAL and scope["project"] is None for scope in scopes),
    }
    return report, operations, covered, manifest is not None


def plan(source_path) -> dict:
    """Count the proposed writes from a workspace snapshot without opening a store."""
    report, _, _, _ = _prepare(source_path)
    return report


# -- the destination ---------------------------------------------------------

def _loads(text):
    try:
        return json.loads(text) if text is not None else None
    except ValueError:
        return text


def _inventory(store):
    """The destination's rows this importer owns, read-only, keyed by URI."""
    path = getattr(store, "path", None)
    if path is None:
        raise ValueError("Reconciling agent knowledge needs a file-backed Store")
    path = Path(path)
    if not path.is_file():
        return {}
    inventory = {}
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if not {"items", "sources", "documents"} <= tables:
            return {}
        for row in conn.execute("""
            SELECT i.uri, i.kind, i.title, i.text, i.meta, i.silenced_at, i.recorded_from, i.by_app,
                   i.sphere, i.project, i.world, s.payload AS source, d.revision
            FROM items i LEFT JOIN sources s ON s.uri = i.source_uri
            LEFT JOIN documents d ON d.uri = i.uri
            WHERE i.uri >= 'hoard://agents/' AND i.uri < 'hoard://agents0'
        """):
            uri = row["uri"]
            if not uri.startswith((NOTE_PREFIX, DOCUMENT_PREFIX)) or row["by_app"] not in WRITERS:
                continue
            source = _loads(row["source"])
            # Only rows carrying this importer's citation: what an agent wrote by hand stays.
            if not isinstance(source, dict) or not {"path", "sha256", "disposition"} <= source.keys():
                continue
            entry = dict(row)
            entry["source"] = source
            entry["meta"] = _loads(row["meta"])
            entry["scope"] = {"sphere": row["sphere"], "project": row["project"] or None,
                              "world": row["world"] or None}
            inventory[uri] = entry
    return inventory


def _revision(args):
    fragments = [[chunk["locator"], chunk["text"]] for chunk in args["chunks"]]
    return "sha256:" + sha256(_dump([args["title"], args["origin"], fragments]).encode("utf-8")).hexdigest()


def _matches(row, operation, args):
    if row["scope"] != args["scope"] or row["by_app"] != args["by_app"] or row["title"] != args["title"]:
        return False
    if operation == "add_document":
        return row["kind"] == "document" and row["revision"] == _revision(args)
    current, wanted = row["source"], args["source"]
    if wanted.get("disposition") == "memory":
        # A memory section cites the file version it was last written from: an edit elsewhere
        # in the file changes the file digest but leaves an unchanged section alone.
        current = {key: value for key, value in current.items() if key != "sha256"}
        wanted = {key: value for key, value in wanted.items() if key != "sha256"}
    return (row["kind"], row["text"], row["meta"], current) == (args["kind"], args["text"], args["meta"], wanted)


def _retirable(row, covered, library):
    if row["source"].get("disposition") == "library":
        return library
    return str(row["source"].get("path", "")).casefold() in covered


def _reconcile(operations, covered, library, inventory):
    """The writes that bring the destination to the snapshot: (change, method, arguments, key)."""
    writes, changes = [], Counter()
    wanted = set()
    for operation, args in operations:
        uri = args["uri"]
        wanted.add(uri)
        row = inventory.get(uri)
        if row is not None and _matches(row, operation, args):
            changes["unchanged"] += 1
        else:
            change = "changed" if row is not None else "added"
            changes[change] += 1
            # The current row's transaction time is part of the key, so content that comes
            # back to an earlier version is written again, not replayed from a receipt.
            mark = row["recorded_from"] if row is not None else None
            key = f"{VERSION}:" + _digest(_dump([operation, args, mark]))
            writes.append((change, operation, args, key))
        if row is not None and row["silenced_at"] is not None:
            changes["restored"] += 1
            writes.append(("restored", "restore",
                           {"uri": uri, "scope": args["scope"], "by_app": args["by_app"]}, None))
    for uri, row in sorted(inventory.items()):
        if uri in wanted or row["silenced_at"] is not None:
            continue
        if _retirable(row, covered, library):
            changes["removed"] += 1
            writes.append(("removed", "silence",
                           {"uri": uri, "scope": row["scope"], "by_app": row["by_app"]}, None))
        else:
            changes["kept"] += 1
    return writes, changes


def _apply(store, writes, accepted):
    for change, method, args, key in writes:
        options = {"idempotency_key": key} if key is not None else {}
        result = getattr(store, method)(**args, **options)
        if result is None or result.get("uri") != args["uri"] or (
            method == "add_document" and result.get("chunk_count") != len(args["chunks"])
        ):
            raise ValueError("Unexpected store receipt")
        accepted[change] += 1


def run(source_path, store, dry_run=True) -> dict:
    """Reconcile a snapshot with the destination, or return the counts-only plan without one.

    With a destination, a dry run reports what would be added, changed, removed, restored and
    kept without writing. An apply writes only those differences and compares again. The
    report holds counts only, never text, titles or paths.
    """
    if type(dry_run) is not bool:
        raise TypeError("dry_run must be a boolean")
    report, operations, covered, library = _prepare(source_path)
    result = {"dry_run": dry_run, **report}
    if store is None:
        if not dry_run:
            raise ValueError("A Mopple Store is required for a write")
        result["status"] = "dry_run"
        return result
    writes, changes = _reconcile(operations, covered, library, _inventory(store))
    result["changes"] = {name: changes.get(name, 0) for name in CHANGES}
    result["writes"] = len(writes)
    if dry_run:
        result.update(status="dry_run", complete=True)
        return result
    accepted, error = Counter(), None
    try:
        _apply(store, writes, accepted)
    except Exception as exc:
        # Store and SQLite messages can carry private text: keep the class only.
        error = {"type": type(exc).__name__}
    result["accepted"] = dict(sorted(accepted.items()))
    result["error"] = error
    if error is None:
        remaining, _ = _reconcile(operations, covered, library, _inventory(store))
        result["unsettled"] = len(remaining)
    result["complete"] = error is None and not result.get("unsettled")
    result["status"] = "complete" if result["complete"] else "partial"
    return result
