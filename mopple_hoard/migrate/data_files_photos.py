"""Stage semantic terms, file references and photo classifications from read-only snapshots."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote


_DATABASES = {
    "nightingale": ("nightingale-meta.sqlite", ("datasets", "charts")),
    "atlas": ("atlas.db", ("projects", "files", "anchors")),
    "daguerre": ("daguerre.db", ("albums", "album_photos", "photos")),
}

_ATLAS_FILES = """
    SELECT f.id, f.title, f.app, f.revision, f.size, f.state, f.updated, f.project_id, p.sphere
    FROM files f JOIN projects p ON p.id = f.project_id
"""
_ATLAS_ANCHORS = """
    SELECT a.id, a.file_id, a.kind, a.label, a.revision, a.created_seq, a.created, a.project_id, p.sphere
    FROM anchors a JOIN files f ON f.id = a.file_id AND f.project_id = a.project_id
    JOIN projects p ON p.id = a.project_id
"""
_MEMBERSHIPS = """
    SELECT m.album_id, m.photo_id, m.added_at
    FROM album_photos m JOIN albums a ON a.id = m.album_id JOIN photos p ON p.id = m.photo_id
"""
_PHOTO_PLACES = """
    SELECT id, taken_at, indexed_at,
           NULLIF(trim(city), '') AS city,
           CASE WHEN NULLIF(trim(city), '') IS NOT NULL THEN NULLIF(trim(region), '') END AS region,
           NULLIF(trim(country), '') AS country
    FROM photos
    WHERE missing = 0 AND video_id IS NULL
      AND (NULLIF(trim(city), '') IS NOT NULL OR NULLIF(trim(country), '') IS NOT NULL)
"""


def _count(db, sql):
    return db.execute(f"SELECT count(*) FROM ({sql})").fetchone()[0]


def _uri(app, kind, key):
    return f"hoard://{app}/{kind}/{quote(str(key), safe='')}"


def _digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _time(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def _mapping(value):
    if not isinstance(value, dict) or any(not isinstance(key, str) or not key.strip() for key in value):
        raise ValueError("Expected a mapping with nonempty string keys")
    return value


def _yaml(file):
    import yaml

    try:
        doc = yaml.safe_load(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        raise ValueError("Could not read a source YAML document") from None
    return {} if doc is None else _mapping(doc)


@contextmanager
def _snapshot(source_path):
    root = Path(source_path)
    if not root.is_dir():
        raise ValueError("source_path must be a directory of source snapshots")
    with ExitStack() as stack:
        databases = {}
        for app, (filename, _) in _DATABASES.items():
            path = root / filename
            if path.is_file():
                db = stack.enter_context(closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)))
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
                # Pin the SQLite snapshot before reading the other input formats.
                db.execute("SELECT COUNT(*) FROM sqlite_schema").fetchone()
                databases[app] = db
        semantic_file = root / "semantic.yaml"
        semantic = _yaml(semantic_file) if semantic_file.is_file() else {}
        charts = {}
        for path in sorted((root / "dashboards").glob("*.yaml")):
            if path.is_file():
                charts[path.stem] = _yaml(path)
        if not databases and not semantic_file.is_file() and not charts:
            raise ValueError("No recognized source snapshots")
        yield databases, semantic, charts, semantic_file.is_file()


def _terms(semantic):
    for model, config in sorted(_mapping(semantic.get("models") or {}).items()):
        config = _mapping(config)
        version = semantic.get("version", 1)
        yield model, "model", model, config, version
        for group, role in (("dimensions", "dimension"), ("metrics", "metric")):
            members = _mapping(config.get(group) or {})
            for name, definition in sorted(members.items()):
                if isinstance(definition, str) and role == "metric":
                    definition = {"expr": definition}
                yield model, role, name, _mapping(definition), version
        time_dimension = config.get("time_dimension")
        if time_dimension:
            if not isinstance(time_dimension, str):
                raise ValueError("Expected a time dimension name")
            yield model, "time_dimension", time_dimension, {"column": time_dimension, "type": "time"}, version


def _plan(databases, semantic, charts, has_semantic):
    counts, operations, excluded = {}, {}, {}
    for app, (filename, tables) in _DATABASES.items():
        if app in databases:
            counts[filename] = {table: _count(databases[app], f"SELECT 1 FROM {table}") for table in tables}
    if has_semantic:
        counts["semantic.yaml"] = dict(Counter(role for _, role, _, _, _ in _terms(semantic)))
        operations["terms"] = sum(counts["semantic.yaml"].values())
    if charts:
        counts["dashboards/*.yaml"] = len(charts)
        operations["code_dashboards"] = len(charts)
    if db := databases.get("nightingale"):
        rows = counts["nightingale-meta.sqlite"]
        operations.update(datasets=rows["datasets"], charts=rows["charts"])
        operations["chart_dataset_edges"] = _count(db, """
            SELECT 1 FROM charts c JOIN datasets d ON c.dataset_id = d.id
        """)
        excluded["charts_without_resolvable_dataset"] = operations["charts"] - operations["chart_dataset_edges"]
    if db := databases.get("atlas"):
        operations["files"] = _count(db, _ATLAS_FILES)
        operations["anchors"] = operations["anchor_file_edges"] = _count(db, _ATLAS_ANCHORS)
        rows = counts["atlas.db"]
        excluded["orphan_files"] = rows["files"] - operations["files"]
        excluded["orphan_anchors"] = rows["anchors"] - operations["anchors"]
        for query in (_ATLAS_FILES, _ATLAS_ANCHORS):
            if _count(db, f"SELECT 1 FROM ({query}) WHERE sphere NOT IN ('personal', 'work', 'freelance')"):
                raise ValueError("An Atlas project sphere needs an explicit scope mapping")
    if db := databases.get("daguerre"):
        rows = counts["daguerre.db"]
        operations["albums"] = rows["albums"]
        operations["album_photo_edges"] = _count(db, _MEMBERSHIPS)
        operations["places"] = _count(db, f"SELECT DISTINCT city, region, country FROM ({_PHOTO_PLACES})")
        operations["photo_place_edges"] = _count(db, _PHOTO_PLACES)
        excluded["orphan_album_memberships"] = rows["album_photos"] - operations["album_photo_edges"]
        excluded["photos_without_importable_place"] = rows["photos"] - operations["photo_place_edges"]
    return {
        "source_counts": counts,
        "operations": operations,
        "excluded": excluded,
        "people": "no_structured_source",
    }


def plan(source_path: str | Path) -> dict:
    """Count eligible writes and excluded rows without opening the destination."""
    with _snapshot(source_path) as snapshot:
        return _plan(*snapshot)


def _item(app, uri, kind, title, source_table, *, valid_from=None, scope=None, meta=None):
    return "put_item", {
        "uri": uri, "kind": kind, "title": title, "scope": scope, "valid_from": valid_from,
        "by_app": app, "source": {"uri": uri, "record_type": source_table}, "meta": meta or {},
    }


def _link(app, origin, target, rel, source_table, *, valid_from=None, scope=None):
    return "link", {
        "from_uri": origin, "to_uri": target, "rel": rel, "scope": scope, "valid_from": valid_from,
        "by_app": app, "source": {"uri": origin, "record_type": source_table},
    }


def _nightingale(db, semantic, code_dashboards):
    app = "nightingale"
    if db is not None:
        for r in db.execute("SELECT id, name, current_version, source_id, created_at FROM datasets ORDER BY id"):
            uri = _uri(app, "dataset", r["id"])
            yield "datasets", _item(app, uri, "dataset", r["name"], "datasets", valid_from=r["created_at"],
                                    meta={"dataset_version": r["current_version"], "source_id": r["source_id"]})
        for r in db.execute("SELECT id, name, dataset_id, created_at FROM charts ORDER BY id"):
            uri = _uri(app, "chart", r["id"])
            yield "charts", _item(app, uri, "chart", r["name"], "charts", valid_from=r["created_at"],
                                   meta={"dataset_id": r["dataset_id"]})
        for r in db.execute("""
            SELECT c.id, c.dataset_id, c.created_at FROM charts c JOIN datasets d ON c.dataset_id=d.id ORDER BY c.id
        """):
            yield "chart_dataset_edges", _link(app, _uri(app, "chart", r["id"]), _uri(app, "dataset", r["dataset_id"]),
                                               "uses_dataset", "charts", valid_from=r["created_at"])
    for model, role, name, definition, version in _terms(semantic):
        fields = {
            "model": ("dataset", "sql", "time_dimension"),
            "dimension": ("column", "expr", "label", "type"),
            "metric": ("expr", "metric", "offset", "label", "format"),
            "time_dimension": ("column", "type"),
        }[role]
        meta = {key: definition[key] for key in fields if key in definition}
        meta.update(model=model, role=role, name=name, version=version, review_state="proposed")
        key = _digest([model, role, name])
        yield "terms", _item(app, _uri(app, "term", key), "term", definition.get("label") or name,
                             "semantic.yaml", meta=meta)
    for slug, doc in code_dashboards.items():
        uri = _uri(app, "dashboard", slug)
        yield "code_dashboards", _item(app, uri, "chart", doc.get("name") or slug, "dashboards/*.yaml",
                                       meta={"model": doc.get("model"), "version": doc.get("version", 1)})


def _atlas(db):
    app = "atlas"
    for r in db.execute(_ATLAS_FILES + " ORDER BY f.id"):
        scope = {"sphere": r["sphere"], "project": r["project_id"]}
        meta = {key: r[key] for key in ("app", "revision", "size", "state")}
        yield "files", _item(app, _uri(app, "file", r["id"]), "file", r["title"], "files",
                             valid_from=_time(r["updated"]), scope=scope, meta=meta)
    for r in db.execute(_ATLAS_ANCHORS + " ORDER BY a.id"):
        scope = {"sphere": r["sphere"], "project": r["project_id"]}
        uri, file_uri = _uri(app, "anchor", r["id"]), _uri(app, "file", r["file_id"])
        valid_from = _time(r["created"])
        meta = {"file_uri": file_uri, "anchor_kind": r["kind"], "revision": r["revision"],
                "revision_seq": r["created_seq"]}
        yield "anchors", _item(app, uri, "file", r["label"], "anchors",
                               valid_from=valid_from, scope=scope, meta=meta)
        yield "anchor_file_edges", _link(app, uri, file_uri, "anchors_file", "anchors",
                                         valid_from=valid_from, scope=scope)


def _daguerre(db):
    app = "daguerre"
    for r in db.execute("SELECT id, name, created_at, created_by FROM albums ORDER BY id"):
        yield "albums", _item(app, _uri(app, "album", r["id"]), "entity", r["name"], "albums",
                              valid_from=r["created_at"], meta={"entity_type": "album", "created_by": r["created_by"]})
    for r in db.execute(_MEMBERSHIPS + " ORDER BY m.album_id, m.photo_id"):
        yield "album_photo_edges", _link(app, _uri(app, "album", r["album_id"]), _uri(app, "photo", r["photo_id"]),
                                         "contains_photo", "album_photos", valid_from=r["added_at"])
    for r in db.execute(f"SELECT DISTINCT city, region, country FROM ({_PHOTO_PLACES}) ORDER BY city, region, country"):
        place = tuple(r)
        uri = _uri(app, "place", _digest(place))
        title = ", ".join(dict.fromkeys(part for part in place if part))
        meta = {"entity_type": "place", "city": r["city"], "parent_city": r["region"], "country": r["country"],
                "precision": "city" if r["city"] else "country"}
        yield "places", _item(app, uri, "entity", title, "photos", meta=meta)
    for r in db.execute(_PHOTO_PLACES + " ORDER BY id"):
        uri = _uri(app, "place", _digest((r["city"], r["region"], r["country"])))
        yield "photo_place_edges", _link(app, _uri(app, "photo", r["id"]), uri, "at_place", "photos",
                                         valid_from=r["taken_at"] or r["indexed_at"])


def _operations(databases, semantic, charts) -> Iterator:
    yield from _nightingale(databases.get("nightingale"), semantic, charts)
    if "atlas" in databases:
        yield from _atlas(databases["atlas"])
    if "daguerre" in databases:
        yield from _daguerre(databases["daguerre"])


def _key(op, args):
    # Identity keys intentionally omit content. A changed snapshot requires review
    # instead of replaying an older value or silently replacing the accepted one.
    parts = [op, args["uri"]] if op == "put_item" else [op, args["from_uri"], args["to_uri"], args["rel"]]
    return "migration:data-files-photos:v1:" + _digest(parts)


def run(source_path: str | Path, store, dry_run: bool = True) -> dict:
    """Stage an immutable source snapshot; retry it against the same Store to resume."""
    if dry_run:
        return {**plan(source_path), "dry_run": True}
    with _snapshot(source_path) as (databases, semantic, charts, present):
        report = _plan(databases, semantic, charts, present)
        expected = report["operations"]
        acknowledged = dict.fromkeys(expected, 0)
        error = None
        operations = iter(_operations(databases, semantic, charts))
        while True:
            try:
                group, (op, args) = next(operations)
            except StopIteration:
                break
            except (TypeError, ValueError, sqlite3.Error) as exc:
                error = {"stage": "source_mapping", "type": type(exc).__name__}
                break
            try:
                result = getattr(store, op)(**args, idempotency_key=_key(op, args))
                if not isinstance(result, dict):
                    raise TypeError("Store mutation must return a dictionary")
            except Exception as exc:
                # The destination may fail after commit. Its receipt makes this
                # write safe to retry; exception messages can contain source data.
                error = {"stage": group, "type": type(exc).__name__}
                break
            acknowledged[group] += 1
        differences = {group: expected[group] - acknowledged[group] for group in expected}
        return {**report, "dry_run": False, "acknowledged": acknowledged, "differences": differences,
                "complete": error is None and not any(differences.values()), "error": error}
