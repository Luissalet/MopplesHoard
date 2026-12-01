"""Exercise the data, files and photos importer with invented source records."""

import json
import sqlite3

import pytest

from mopple_hoard.migrate.data_files_photos import plan, run
from mopple_hoard.store import open_store


DATE = "2024-01-03T00:00:00+00:00"


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source with spaces"
    root.mkdir()

    def create(name, ddl, inserts):
        with sqlite3.connect(root / name) as con:
            con.executescript(ddl)
            con.executescript(inserts)

    create("nightingale-meta.sqlite", NIGHTINGALE_SCHEMA, f"""
        INSERT INTO sources(name, kind, path, created_at)
            VALUES ('Tablet inventory', 'csv', 'private-table.csv', '{DATE}');
        INSERT INTO datasets VALUES (1, 'Tablet inventory', 1, 2, '{DATE}');
        INSERT INTO charts VALUES (1, 'Tablet inventory by region', 1, '{{"private":"sample"}}', '{DATE}');
        INSERT INTO charts VALUES (2, 'Detached chart', NULL, '{{}}', '{DATE}');
    """)
    (root / "semantic.yaml").write_text("""
version: 1
models:
  inventory:
    dataset: Tablet inventory
    time_dimension: observed
    dimensions:
      region: {column: region, label: Product region}
    metrics:
      units: "SUM(units)"
      units_prior: {metric: units, offset: "-1 month"}
""", encoding="utf-8")
    (root / "dashboards").mkdir()
    (root / "dashboards" / "inventory.yaml").write_text(
        "name: Inventory overview\nmodel: inventory\nversion: 1\n", encoding="utf-8"
    )
    create("atlas.db", ATLAS_SCHEMA, """
        INSERT INTO projects VALUES ('p-1','Cabinet','private-folder','owner','work','["atlas"]','','active',1704240000);
        INSERT INTO files(id,project_id,relative_path,app,title,revision,size,mtime_ns,state,updated,external_path)
            VALUES ('file-1','p-1','private.csv','atlas','Cabinet file','sha256:illustrative',14,8,
                    'available',1704240000,'C:/private.csv');
        INSERT INTO anchors VALUES ('a-1','p-1','file-1','cell','Cabinet cells','{"range":"A1"}',
                                    '{"captured":"private"}','sha256:illustrative',1,'private-author',1704240000);
        INSERT INTO anchors VALUES ('orphan','p-1','absent','cell','Orphan','{}','{}','rev',1,'operator',1704240000);
    """)
    create("daguerre.db", DAGUERRE_SCHEMA, f"""
        INSERT INTO roots(id,path,created_at) VALUES (1,'private-root','{DATE}');
        INSERT INTO photos(id,root_id,path,size,mtime_ns,content_hash,city,region,country,taken_at,indexed_at,
                           gps_lat,gps_lon,caption,embed_row,missing,video_id)
            VALUES ('photo-1',1,'private-a.jpg',1,1,'h1','Fableton','Brambleton','Cloudland','{DATE}','{DATE}',
                    1.5,2.5,'private-caption',9,0,NULL),
                   ('photo-2',1,'private-b.jpg',1,1,'h2','Fableton','Brambleton','Cloudland',NULL,'{DATE}',
                    NULL,NULL,NULL,NULL,0,NULL),
                   ('photo-3',1,'private-c.jpg',1,1,'h3',NULL,NULL,'Cloudland',NULL,'{DATE}',
                    NULL,NULL,NULL,NULL,0,NULL),
                   ('photo-4',1,'private-d.jpg',1,1,'h4','Excluded place',NULL,'Cloudland','{DATE}','{DATE}',
                    NULL,NULL,NULL,NULL,1,NULL),
                   ('frame-1',1,'private-frame.jpg',1,1,'h5','Excluded place',NULL,'Cloudland','{DATE}','{DATE}',
                    NULL,NULL,NULL,NULL,0,'video-1');
        INSERT INTO albums VALUES ('album-1','Paper models','{DATE}','user');
        INSERT INTO album_photos VALUES ('album-1','photo-1','{DATE}'), ('album-1','absent','{DATE}');
    """)
    return root


def test_plan_and_dry_run_only_count_and_do_not_change_files(source):
    files = {path: path.read_bytes() for path in source.rglob("*") if path.is_file()}
    proposal = plan(source)
    assert proposal["operations"] == {
        "datasets": 1, "charts": 2, "chart_dataset_edges": 1, "terms": 5, "code_dashboards": 1,
        "files": 1, "anchors": 1, "anchor_file_edges": 1, "albums": 1,
        "album_photo_edges": 1, "places": 2, "photo_place_edges": 3,
    }
    assert proposal["excluded"] == {
        "charts_without_resolvable_dataset": 1, "orphan_files": 0, "orphan_anchors": 1,
        "orphan_album_memberships": 1, "photos_without_importable_place": 2,
    }
    assert proposal["people"] == "no_structured_source"
    assert run(source, object()) == {**proposal, "dry_run": True}
    assert "private" not in json.dumps(proposal)
    assert {path: path.read_bytes() for path in source.rglob("*") if path.is_file()} == files


def test_import_through_store_and_retry(source, tmp_path):
    store = open_store(tmp_path / "target")
    outcome = run(source, store, dry_run=False)
    assert outcome["complete"], outcome
    assert outcome["acknowledged"] == plan(source)["operations"]
    assert not any(outcome["differences"].values())

    file_uri = "hoard://atlas/file/file-1"
    scope = {"sphere": "work", "project": "p-1"}
    assert store.get_item(file_uri) is None
    item = store.get_item(file_uri, scope=scope)
    assert item["source"] == {"uri": file_uri, "record_type": "files"}
    assert item["valid_from"] == "2024-01-03T00:00:00.000000+00:00"
    assert item["recorded_from"] > item["valid_from"]
    assert item["meta"] == {"app": "atlas", "revision": "sha256:illustrative", "size": 14, "state": "available"}
    anchor = "hoard://atlas/anchor/a-1"
    assert store.get_item(anchor, scope=scope)["kind"] == "file"
    assert store.around(anchor, scope=scope)["edges"][0]["to_uri"] == file_uri

    hits = store.recall("Tablet", kinds=["dataset"])
    assert [hit["uri"] for hit in hits] == ["hoard://nightingale/dataset/1"]
    assert store.get_item("hoard://nightingale/chart/2")["meta"] == {"dataset_id": None}
    assert store.get_item("hoard://nightingale/dashboard/inventory")["meta"]["model"] == "inventory"
    terms = store.recall("units_prior", kinds=["term"])
    metric = store.get_item(terms[0]["uri"])
    assert metric["meta"]["metric"] == "units"
    assert metric["meta"]["offset"] == "-1 month"
    assert metric["meta"]["review_state"] == "proposed"

    album = "hoard://daguerre/album/album-1"
    photo = "hoard://daguerre/photo/photo-1"
    assert store.get_item(album)["meta"]["entity_type"] == "album"
    assert store.get_item(photo) is None
    assert store.around(album)["edges"][0]["to_uri"] == photo
    place = store.recall("Fableton", kinds=["entity"])[0]["uri"]
    assert store.get_item(place)["meta"]["parent_city"] == "Brambleton"
    assert {edge["from_uri"] for edge in store.around(place)["edges"]} == {photo, "hoard://daguerre/photo/photo-2"}
    assert not store.recall("Excluded place", kinds=["entity"])
    assert not store.recall("private")
    assert run(source, store, dry_run=False) == outcome
    assert store.get_item(file_uri, scope=scope) == item


def test_resume_after_lost_destination_reply_and_report_changed_snapshot(source, tmp_path):
    store = open_store(tmp_path / "target")

    class FailOnce:
        put_item = store.put_item

        def link(self, **args):
            store.link(**args)
            raise RuntimeError("private downstream error")

    failed = run(source, FailOnce(), dry_run=False)
    assert failed["complete"] is False
    assert failed["error"] == {"stage": "chart_dataset_edges", "type": "RuntimeError"}
    assert failed["differences"]["datasets"] == 0
    assert failed["differences"]["chart_dataset_edges"] == 1
    assert "private" not in json.dumps(failed)
    assert run(source, store, dry_run=False)["complete"]
    with sqlite3.connect(source / "nightingale-meta.sqlite") as db:
        db.execute("UPDATE datasets SET name = 'Changed title' WHERE id = 1")
    changed = run(source, store, dry_run=False)
    assert not changed["complete"]
    assert changed["error"] == {"stage": "datasets", "type": "IdempotencyConflict"}
    assert store.get_item("hoard://nightingale/dataset/1")["title"] == "Tablet inventory"


def test_malformed_yaml_raises_without_reproducing_source_text(source):
    (source / "semantic.yaml").write_text("private-label: [", encoding="utf-8")
    with pytest.raises(ValueError, match="Could not read a source YAML document") as info:
        plan(source)
    assert "private-label" not in str(info.value)


def test_rejects_empty_source_and_unmapped_atlas_sphere(source, tmp_path):
    with pytest.raises(ValueError, match="No recognized"):
        plan(tmp_path)
    with sqlite3.connect(source / "atlas.db") as db:
        db.execute("UPDATE projects SET sphere='other' WHERE id='p-1'")
    with pytest.raises(ValueError, match="scope mapping"):
        run(source, object(), dry_run=False)


NIGHTINGALE_SCHEMA = """
CREATE TABLE sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    path TEXT NOT NULL,
    options_json TEXT NOT NULL DEFAULT '{}',
    incremental_key TEXT,
    created_at TEXT NOT NULL,
    last_refreshed_at TEXT
);
CREATE TABLE datasets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    source_id INTEGER REFERENCES sources(id) ON DELETE SET NULL,
    current_version INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE charts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    dataset_id INTEGER REFERENCES datasets(id) ON DELETE CASCADE,
    spec_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

ATLAS_SCHEMA = """
CREATE TABLE projects (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, folder TEXT UNIQUE NOT NULL,
    owner TEXT NOT NULL, sphere TEXT NOT NULL, members TEXT NOT NULL,
    goal TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'active', created REAL NOT NULL);
CREATE TABLE files (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
    relative_path TEXT NOT NULL, app TEXT NOT NULL, title TEXT NOT NULL,
    revision TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'available', updated REAL NOT NULL,
    UNIQUE(project_id, relative_path));
CREATE TABLE anchors (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), file_id TEXT NOT NULL REFERENCES files(id),
    kind TEXT NOT NULL, label TEXT NOT NULL, selector TEXT NOT NULL, snapshot TEXT NOT NULL,
    revision TEXT NOT NULL, created_seq INTEGER NOT NULL, author TEXT NOT NULL, created REAL NOT NULL);
ALTER TABLE files ADD COLUMN external_path TEXT;
ALTER TABLE files ADD COLUMN external_key TEXT;
ALTER TABLE files ADD COLUMN input_readonly INTEGER NOT NULL DEFAULT 0;
"""

DAGUERRE_SCHEMA = """
CREATE TABLE roots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT UNIQUE NOT NULL,
    excluded_globs TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    added_by TEXT NOT NULL DEFAULT 'user'
);
CREATE TABLE photos (
    id TEXT PRIMARY KEY,
    root_id INTEGER NOT NULL REFERENCES roots(id),
    path TEXT UNIQUE NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    phash TEXT,
    width INTEGER,
    height INTEGER,
    taken_at TEXT,
    date_source TEXT,
    make TEXT,
    model TEXT,
    lens TEXT,
    f_number REAL,
    exposure_time TEXT,
    iso INTEGER,
    focal_length REAL,
    orientation INTEGER,
    gps_lat REAL,
    gps_lon REAL,
    city TEXT,
    region TEXT,
    country TEXT,
    caption TEXT,
    embed_row INTEGER,
    embed_model TEXT,
    indexed_at TEXT NOT NULL,
    missing INTEGER NOT NULL DEFAULT 0,
    video_id TEXT,
    frame_ts REAL
);
CREATE TABLE albums (
    id TEXT PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT 'user'
);
CREATE TABLE album_photos (
    album_id TEXT NOT NULL REFERENCES albums(id),
    photo_id TEXT NOT NULL REFERENCES photos(id),
    added_at TEXT NOT NULL,
    PRIMARY KEY (album_id, photo_id)
);
"""
