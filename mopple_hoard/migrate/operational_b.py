"""Generate and validate the second group of operational knowledge declarations.

Operational records stay with their owning apps. Both entry points return a
manifest patch for review. They do not install it or write to the Mopple store.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from copy import deepcopy
from pathlib import Path


_SOURCE_IDS = {
    "silver": "silver",
    "dantzig": "dantzig",
    "maxwell": "maxwell",
    "shannon": "shannon",
    "seurat": "seurat",
    "nikias": "nikias",
    "phidias": "phidias",
    "vulcan": "vulcan",
    "baird": "baird",
    "cyrano": "boltagon",
    "boltagon": "boltagon",
    "kinect-hoard": "kinect-hoard",
}


def _catalog(database, tables, hidden_columns):
    return {
        "engine": "sqlite",
        "path": f"{{DATA_DIR}}/{database}",
        "tables": tables,
        "hidden_columns": sorted(hidden_columns.split()),
    }


_PROPOSALS = {
    "silver": {
        "writes": [],
        "catalog": _catalog(
            "silver.db", ["battles", "runs"],
            # Keep participant names/teams and entire replay state in the app.
            """battles.audio_json battles.level_rules_json battles.log_text battles.p1_json
            battles.p2_json battles.replay_json battles.rules_json battles.seed battles.snapshot
            battles.summary_json battles.title battles.winner_name runs.challenger_id
            runs.challenger_json runs.stages_json runs.target_name""",
        ),
        "events": ["silver.battle.ended", "silver.cup.won", "silver.run.won"],
    },
    "dantzig": {
        "writes": [],
        "catalog": _catalog("dantzig.db", ["records"], "records.body"),
        "events": ["dantzig.solve.completed"],
    },
    "maxwell": {"writes": [], "events": ["maxwell.study.completed"]},
    "shannon": {"writes": [], "events": ["shannon.report.completed"]},
    "seurat": {"writes": [], "events": ["seurat.model.saved", "seurat.export.completed"]},
    "nikias": {"writes": [], "events": ["nikias.export.completed"]},
    "phidias": {"writes": [], "events": ["phidias.export.completed"]},
    "vulcan": {
        "writes": ["model-card", "model-listing", "note"],
        "catalog": _catalog(
            "vulcan-hoard.db", ["models", "listings", "albums", "album_models"],
            """albums.name listings.category listings.description listings.price_hint
            listings.tags listings.title models.collection models.error models.name
            models.notes models.path models.rel_path models.sha256 models.tags
            models.thumb_path models.source_ref""",
        ),
        "events": [
            "vulcan.model.added", "vulcan.model.annotation_changed", "vulcan.job.done",
            "gepetto.export.done", "plato.export.done", "gulliver.model.ready",
            "gulliver.export.done",
        ],
    },
    "baird": {"writes": [], "events": ["baird.recording.published"]},
    "boltagon": {"writes": ["note"], "events": []},
    "kinect-hoard": {"writes": [], "events": ["kinect.scan.exported"]},
}

# The manifest contract masks columns. Compare against the approved visible
# projection so a new source column is reported before the declaration is used.
_VISIBLE_COLUMNS = {
    "silver": {
        "battles": "id kind status format winner_side turns run_id job_id created_at updated_at mode",
        "runs": "id kind target_id step status created_at updated_at mode",
    },
    "dantzig": {"records": "id kind created"},
    "vulcan": {
        "models": """id root_id format size_bytes mtime triangles vertices bbox_x bbox_y bbox_z
        volume_cm3 surface_cm2 watertight bodies units_guess file_created_at file_modified_at
        dupe_of status scanned_at""",
        "listings": "model_id language listing_source listing_updated_at",
        "albums": "id created_at",
        "album_models": "album_id model_id added_at",
    },
}


def _inspect_schema(data_dir: Path, catalog: dict, visible_columns: dict[str, str]) -> dict:
    filename = catalog["path"].removeprefix("{DATA_DIR}/")
    database = (data_dir / filename).resolve()
    counts = {}
    missing_tables = []
    missing_columns = []
    unexpected_columns = []
    if not database.is_file():
        return {"status": "missing_database", "counts": counts, "missing_tables": [],
                "missing_columns": [], "unexpected_columns": []}

    # Keep the manifest's paths and schema out of the SQL. Only the curated
    # table names below can be counted. Do not select any source record.
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN")
        tables = {name for _, name, kind, *_ in conn.execute("PRAGMA main.table_list")
                  if kind == "table"}
        for table in catalog["tables"]:
            if table not in tables:
                missing_tables.append(table)
                continue
            columns = {name for (name,) in conn.execute(
                "SELECT name FROM pragma_table_xinfo(?, 'main')", (table,)
            )}
            expected = set(visible_columns[table].split())
            prefix = f"{table}."
            expected.update(column.removeprefix(prefix) for column in catalog["hidden_columns"]
                            if column.startswith(prefix))
            missing_columns.extend(f"{prefix}{column}" for column in sorted(expected - columns))
            unexpected_columns.extend(f"{prefix}{column}" for column in sorted(columns - expected))
            identifier = '"' + table.replace('"', '""') + '"'
            counts[table] = conn.execute(f"SELECT count(*) FROM main.{identifier}").fetchone()[0]
    return {
        "status": "schema_mismatch" if missing_tables or missing_columns or unexpected_columns else "ok",
        "counts": counts,
        "missing_tables": missing_tables,
        "missing_columns": missing_columns,
        "unexpected_columns": unexpected_columns,
    }


def plan(source_path, *, data_dir=None) -> dict:
    """Read a manifest (or its containing directory) and report a proposed patch.

    An explicitly supplied data_dir enables schema and aggregate row checks for
    the proposed catalog. Without it, only the manifest is read.
    """
    path = Path(source_path)
    if path.is_dir():
        path /= "faustus-plugin.json"
    manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(manifest, dict):
        raise ValueError("Expected a manifest object")
    manifest_id = manifest.get("id")
    source_id = _SOURCE_IDS.get(manifest_id) if isinstance(manifest_id, str) else None
    if source_id is None:
        raise ValueError("Expected a manifest from the second operational group")
    if manifest_id == "cyrano":
        family = manifest.get("x-family")
        if not isinstance(family, dict) or family.get("canonical_id") != "boltagon":
            raise ValueError("The cyrano manifest must declare canonical_id boltagon")

    proposal = deepcopy(_PROPOSALS[source_id])
    existing = manifest.get("x-knowledge")
    if "x-knowledge" not in manifest:
        action = "add"
    elif existing == proposal:
        action = "unchanged"
    else:
        action = "replace"
    current = existing if isinstance(existing, dict) else {}
    changed = sorted(key for key in current.keys() | proposal.keys()
                     if key not in current or key not in proposal or current[key] != proposal[key])
    catalog = proposal.get("catalog")
    schema = None
    if data_dir is not None and catalog is not None:
        schema = _inspect_schema(Path(data_dir), catalog, _VISIBLE_COLUMNS[source_id])
    return {
        "source": source_id,
        "manifest_id": manifest_id,
        "manifest_patch": {"x-knowledge": proposal},
        "differences": {"action": action, "fields": changed},
        "schema": schema,
        "counts": {
            "catalog_tables": len(catalog["tables"]) if catalog else 0,
            "event_types": len(proposal["events"]),
            "item_kinds": len(proposal["writes"]),
            "records_to_import": 0,
        },
    }


def run(source_path, store, dry_run=True, *, data_dir=None) -> dict:
    """Return the generated patch and difference report without data writes.

    The store parameter is part of the migration interface. Applying a plugin
    manifest patch belongs to deployment, so both modes leave it untouched.
    """
    report = plan(source_path, data_dir=data_dir)
    return {**report, "dry_run": dry_run, "records_written": 0}
