"""Generate reviewable x-knowledge fragments from manifest declarations.

The source is one JSON manifest/fragment or a directory of such files. The
destination (the store argument) is a directory of generated JSON fragments.
Neither entry point resolves catalog paths or calls the Mopple data store.
"""

import json
import os
import re
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile

_APP_ID = re.compile(r"[a-z0-9][a-z0-9_-]*")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_EVENT = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+")
_PATH_PREFIX = "{DATA_DIR}/"


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _names(value, pattern, field, *, folded=False):
    if not isinstance(value, list) or not all(
        isinstance(name, str) and pattern.fullmatch(name) for name in value
    ):
        raise ValueError(f"{field} must be a list of valid names")
    keys = [name.lower() for name in value] if folded else value
    if len(set(keys)) != len(keys):
        raise ValueError(f"{field} must contain distinct names")
    return sorted(value)


def _catalog(raw):
    if not isinstance(raw, dict) or raw.keys() - {"engine", "path", "tables", "hidden_columns"}:
        raise ValueError("catalog must be an object with engine, path, tables and optional hidden_columns")
    engine = raw.get("engine")
    if engine not in ("sqlite", "duckdb"):
        raise ValueError("catalog.engine must be sqlite or duckdb")
    path = raw.get("path")
    if not isinstance(path, str) or not path.startswith(_PATH_PREFIX):
        raise ValueError("catalog.path must start with {DATA_DIR}/")
    path_parts = path[len(_PATH_PREFIX):].split("/")
    if (
        any(not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", part) or part.endswith(".")
            for part in path_parts)
        or PurePosixPath(path).suffix not in (
            {".db", ".sqlite", ".sqlite3"} if engine == "sqlite" else {".db", ".duckdb"}
        )
    ):
        raise ValueError("catalog.path must be a portable database filename relative to {DATA_DIR}")
    tables = _names(raw.get("tables"), _IDENTIFIER, "catalog.tables", folded=True)
    if not tables:
        raise ValueError("catalog.tables must declare at least one table")
    qualified = re.compile(rf"{_IDENTIFIER.pattern}\.{_IDENTIFIER.pattern}")
    hidden = _names(raw.get("hidden_columns", []), qualified, "catalog.hidden_columns", folded=True)
    table_names = {table.lower() for table in tables}
    if any(column.split(".")[0].lower() not in table_names for column in hidden):
        raise ValueError("catalog.hidden_columns must refer to a declared table")
    return {"engine": engine, "path": path, "tables": tables, "hidden_columns": hidden}


def _fragment(path):
    try:
        manifest = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique_object)
        if not isinstance(manifest, dict):
            raise ValueError("manifest must be an object")
        app = manifest.get("id", path.stem)
        if not isinstance(app, str) or not _APP_ID.fullmatch(app):
            raise ValueError("invalid application ID")
        if "id" not in manifest and set(manifest) != {"x-knowledge"}:
            raise ValueError("a fragment can only contain x-knowledge")
        block = manifest.get("x-knowledge")
        if not isinstance(block, dict) or block.keys() - {"writes", "catalog", "events"}:
            raise ValueError("x-knowledge must contain only writes, catalog and events")
        result = {"writes": _names(block.get("writes", []), _APP_ID, "writes")}
        if "catalog" in block:
            result["catalog"] = _catalog(block["catalog"])
        result["events"] = _names(block.get("events", []), _EVENT, "events")
        return app, {"x-knowledge": result}
    except ValueError as exc:
        raise ValueError(f"{path.name}: {exc}") from exc


def _read(source_path):
    source = Path(source_path)
    paths = sorted(source.glob("*.json")) if source.is_dir() else [source]
    if not paths or any(path.suffix != ".json" for path in paths):
        raise ValueError("expected a JSON manifest or a directory containing JSON manifests")
    fragments = {}
    for path in paths:
        app, fragment = _fragment(path)
        if app in fragments:
            raise ValueError(f"duplicate application ID: {app}")
        fragments[app] = fragment
    return fragments, {path.resolve() for path in paths}


def _report(fragments):
    apps = {}
    for app, fragment in sorted(fragments.items()):
        block = fragment["x-knowledge"]
        apps[app] = {
            "file": f"{app}.json",
            "writes": len(block["writes"]),
            "events": len(block["events"]),
            "catalog_tables": len(block.get("catalog", {}).get("tables", [])),
            "hidden_columns": len(block.get("catalog", {}).get("hidden_columns", [])),
        }
    totals = {field: sum(row[field] for row in apps.values())
              for field in ("writes", "events", "catalog_tables", "hidden_columns")}
    return {"counts": {"apps": len(apps), "files": len(apps), "operational_rows": 0, **totals}, "apps": apps}


def plan(source_path) -> dict:
    """Validate all declarations and count their proposed outputs."""
    fragments, _ = _read(source_path)
    return _report(fragments)


def _changed_fields(before, fragment):
    if before is None:
        return sorted(fragment["x-knowledge"])
    try:
        previous = json.loads(before)
        block = previous.get("x-knowledge") if isinstance(previous, dict) else None
    except ValueError:
        block = None
    if not isinstance(block, dict):
        return ["x-knowledge"]
    current = fragment["x-knowledge"]
    return sorted(key for key in block.keys() | current.keys()
                  if key not in block or key not in current or block[key] != current[key])


def run(source_path, store, dry_run=True) -> dict:
    """Compare or generate canonical fragments in the destination directory."""
    fragments, sources = _read(source_path)
    report = _report(fragments)
    output = Path(store) if store is not None else None
    if output is None and not dry_run:
        raise ValueError("a destination directory is required to generate files")
    report.update(dry_run=dry_run, changes=[])
    pending = []
    for app in report["apps"]:
        data = (json.dumps(fragments[app], ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        target = output / f"{app}.json" if output is not None else None
        if target is not None and target.resolve() in sources:
            raise ValueError("the destination would overwrite a source declaration")
        before = target.read_bytes() if target is not None and target.exists() else None
        status = "create" if before is None else "unchanged" if before == data else "update"
        report["changes"].append({
            "app": app, "file": f"{app}.json", "status": status,
            "fields": [] if status == "unchanged" else _changed_fields(before, fragments[app]),
        })
        if status != "unchanged":
            pending.append((target, data))
    if not dry_run and pending:
        output.mkdir(parents=True, exist_ok=True)
        for target, data in pending:
            # Write each file atomically. A retry skips files from a partial run.
            temp_path = None
            try:
                with NamedTemporaryFile(dir=output, suffix=".tmp", delete=False) as temp:
                    temp_path = Path(temp.name)
                    temp.write(data)
                os.replace(temp_path, target)
            finally:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
    return report
