"""Ambiguous names and small overlaps remain reviewable without becoming query hints."""
import json
import sqlite3
from contextlib import closing

from mopple_hoard.catalog import open_catalog
from mopple_hoard.ontology import open_ontology


def register(catalog, path, source, tables):
    catalog.register_source(source, {"engine": "sqlite", "path": "{DATA_DIR}/" + source + ".db", "tables": tables},
                            source_data_dir=path)


def make_catalog(path):
    """Thirty possible pairs: fifteen real links, five homonyms, five weak overlaps and five disjoint."""
    catalog = open_catalog(path / "mopple")
    keys = [f"item{n}" for n in range(25)]
    with closing(sqlite3.connect(path / "events.db")) as db, db:
        db.execute("CREATE TABLE events (" + ", ".join(f"{key}_id TEXT" for key in keys) + ")")
        for value in ("private_one", "private_one", "private_two", None):
            db.execute("INSERT INTO events VALUES (" + ", ".join("?" for _ in keys) + ")", [value] * len(keys))
    register(catalog, path, "events", ["events"])
    for source, indices in [("primarydata", range(25)), ("otherdata", range(15, 20))]:
        with closing(sqlite3.connect(path / (source + ".db"))) as db, db:
            for index in indices:
                db.execute(f"CREATE TABLE item{index} (id TEXT PRIMARY KEY)")
                values = ["private_one", "private_two"]
                if 10 <= index < 15:
                    values = ["private_one"]
                if index >= 20:
                    values = ["not_referenced"]
                db.executemany(f"INSERT INTO item{index} VALUES (?)", [(v,) for v in values])
        register(catalog, path, source, [keys[n] for n in indices])
    return catalog


def test_thirty_candidates_and_query_hints(tmp_path):
    catalog = make_catalog(tmp_path)
    graph = open_ontology(tmp_path / "mopple", catalog=catalog)
    graph.compile()
    joins = graph.joins()
    assert len(joins) == 25
    assert "private_one" not in json.dumps(joins)
    context = graph.retrieve("events")
    assert len(context["joins"]) == 10
    assert len(context["joins_needing_review"]) == 15
    assert {j["right"]["table"] for j in context["joins"]} == {f"item{i}" for i in range(10)}
    by_id = {(j["right"]["source"], j["right"]["table"]): j for j in joins}
    weak = by_id["primarydata", "item10"]
    assert weak["evidence"]["basis"] == "limited"
    assert weak["matched_rows"] == 2 and weak["evidence"]["sample"] == {
        "rows": 4, "null_rows": 1, "unmatched_rows": 1, "distinct_keys": 2, "matched_keys": 1, "extra_rows": 0}
    real, other = by_id["primarydata", "item15"], by_id["otherdata", "item15"]
    assert real["evidence"]["basis"] == other["evidence"]["basis"] == "ambiguous"
    assert real["evidence"]["alternatives"] == ["otherdata.item15.id"]
    graph.review("join", real["id"], "ratified")
    graph.review("join", other["id"], "rejected")
    graph.compile()
    assert any(j["id"] == real["id"] and j["state"] == "ratified" for j in graph.retrieve("events")["joins"])
    assert all(j["id"] != other["id"] for j in graph.joins())


def test_one_key_repeated_is_not_independent_evidence_and_ratification_survives(tmp_path):
    catalog = open_catalog(tmp_path / "mopple")
    with closing(sqlite3.connect(tmp_path / "shop.db")) as db, db:
        db.executescript("""
            CREATE TABLE orders(id INTEGER PRIMARY KEY);
            INSERT INTO orders VALUES (3);
            CREATE TABLE events(order_id INTEGER);
            INSERT INTO events VALUES (3), (3), (3), (NULL);
        """)
    register(catalog, tmp_path, "shop", ["orders", "events"])
    graph = open_ontology(tmp_path / "mopple", catalog=catalog)
    graph.compile()
    join, = graph.joins()
    assert join["evidence"]["basis"] == "limited" and join["matched_rows"] == 3
    assert not graph.retrieve("orders")["joins"]
    graph.review("join", join["id"], "ratified")
    with closing(sqlite3.connect(tmp_path / "shop.db")) as db, db:
        db.execute("UPDATE events SET order_id = NULL")
    graph.compile()
    retained, = graph.joins()
    assert retained["state"] == "ratified" and retained["evidence"]["sample"]["null_rows"] == 4
    assert retained["matched_rows"] == 0


def test_nonunique_target_in_a_declared_relationship_reports_extra_rows(tmp_path):
    catalog = open_catalog(tmp_path / "mopple")
    with closing(sqlite3.connect(tmp_path / "warehouse.db")) as db, db:
        db.executescript("""
            CREATE TABLE batches(code TEXT);
            CREATE TABLE shipments(batch TEXT REFERENCES batches(code));
            INSERT INTO batches VALUES ('x'), ('x'), ('y');
            INSERT INTO shipments VALUES ('x'), ('x'), ('y'), (NULL);
        """)
    register(catalog, tmp_path, "warehouse", ["batches", "shipments"])
    graph = open_ontology(tmp_path / "mopple", catalog=catalog)
    graph.compile()
    join, = graph.joins()
    assert join["kind"] == "declared" and join["matched_rows"] == 3
    assert join["evidence"]["sample"]["extra_rows"] == 2
    assert join["evidence"]["basis"] == "multiplying"
    assert not graph.retrieve("shipments")["joins"]
