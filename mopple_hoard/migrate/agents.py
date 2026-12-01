"""Prepare or apply a reviewed snapshot of agent knowledge through the store API."""

from bisect import bisect_right
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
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


def _digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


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
        value = {"sphere": "personal"}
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
        uri = f"hoard://agents/document/{_digest(relative.casefold())}"
        return [("add_document", dict(
            uri=uri, title=title, origin=citation, chunks=chunks, scope=scope, by_app=by_app,
        ))]

    sections = chunks or [{"locator": "file", "text": text}]
    entries = []
    for slot, section in enumerate(sections, 1):
        locator = section["locator"]
        uri = f"hoard://agents/note/{_digest(f'{relative.casefold()}#{slot}')}"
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
    report["items"] = len(operations)
    return report, operations


def plan(source_path) -> dict:
    """Count the proposed writes from a workspace snapshot without opening a store."""
    report, _ = _prepare(source_path)
    return report


def _different_fields(current, operation, args):
    expected = {key: args[key] for key in ("title", "scope", "by_app")}
    if operation == "add_document":
        expected.update(kind="document", source=args["origin"])
    else:
        expected.update({key: args[key] for key in ("kind", "text", "source", "meta")})
    return [key for key, value in expected.items() if current.get(key) != value]


def run(source_path, store, dry_run=True):
    """Compare with the store and, when requested, write missing snapshot entries."""
    report, operations = _prepare(source_path)
    differences = dict.fromkeys(("create", "unchanged", "conflict", "written", "failed", "pending"), 0)
    report.update(dry_run=dry_run, differences=differences, issues=[])
    creates = []
    for index, (operation, args) in enumerate(operations):
        uri = args["uri"]
        try:
            current = store.get_item(uri, scope=args["scope"], include_silenced=True)
        except Exception as error:
            differences["failed"] += 1
            differences["pending"] = len(creates) + len(operations) - index - 1
            report["issues"].append({"uri": uri, "reason": "store_error", "error_type": type(error).__name__})
            break
        if current is None:
            creates.append((operation, args))
            continue
        fields = _different_fields(current, operation, args)
        if fields:
            differences["conflict"] += 1
            report["issues"].append({"uri": uri, "reason": "destination_differs", "fields": fields})
        else:
            differences["unchanged"] += 1
    differences["create"] = len(creates)

    if differences["conflict"] and not differences["failed"]:
        differences["pending"] = len(creates)
    elif not dry_run and not differences["failed"]:
        for index, (operation, args) in enumerate(creates):
            uri = args["uri"]
            try:
                # Bind the receipt to the logical slot. Competing snapshots with
                # different arguments conflict instead of replacing that slot.
                result = getattr(store, operation)(**args, idempotency_key=f"agents-v1:{_digest(uri)}")
                if result.get("uri") != uri or (
                    operation == "add_document" and result.get("chunk_count") != len(args["chunks"])
                ):
                    raise ValueError("Unexpected store receipt")
                differences["written"] += 1
            except Exception as error:
                differences["failed"] += 1
                differences["pending"] = len(creates) - index - 1
                report["issues"].append({"uri": uri, "reason": "store_error", "error_type": type(error).__name__})
                break
    report["complete"] = not (differences["conflict"] or differences["failed"])
    return report
