from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3

import pytest

from mopple_hoard.store import IdempotencyConflict, open_store

MOPPLE = "hoard://mopple"
ENTITY = f"{MOPPLE}/entity/reed"
DOC = f"{MOPPLE}/document/atlas"
NOTE = f"{MOPPLE}/note/tides"
WORK = {"sphere": "work", "project": "coast"}
WORLD = {"sphere": "work", "project": "coast", "world": "fiction"}


@pytest.fixture
def store(tmp_path):
    return open_store(tmp_path)


def test_schema_versions_and_provenance(store, tmp_path):
    item = store.put_item(NOTE, "note", "Tidal table", source={"url": "https://example.test/tides"},
                          meta={"tags": ["sea"]}, by_app="writer")
    assert open_store(tmp_path).get_item(NOTE) == item
    assert item["created_at"] == item["recorded_from"] == item["valid_from"]
    assert item["valid_to"] is None
    assert item["by_app"] == "writer"
    assert item["source"] == {"url": "https://example.test/tides"}
    assert item["meta"] == {"tags": ["sea"]}
    with closing(sqlite3.connect(store.path)) as conn:
        assert conn.execute("SELECT version FROM store_migrations ORDER BY version").fetchall() == [
            (1,), (2,), (3,), (4,), (6,),
        ]
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"items", "edges", "facts", "sources", "documents", "chunks", "chunks_fts",
                "items_fts", "item_vecs", "chunk_vecs", "usage", "shelves", "outbox_seen", "revision_edges"} <= names
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_upgrade_indexes_preexisting_rows(tmp_path, monkeypatch):
    from mopple_hoard.store import _migrations

    migrations = _migrations.MIGRATIONS
    with monkeypatch.context() as earlier:
        earlier.setattr(_migrations, "MIGRATIONS", migrations[:1])
        first = open_store(tmp_path)
        first.put_item(NOTE, "note", "Estuary")
        first.add_document(DOC, "Atlas", "fixture", [{"locator": "p.1", "text": "Mangrove"}])
    upgraded = open_store(tmp_path)
    assert upgraded.recall("estuary")[0]["uri"] == NOTE
    assert upgraded.recall("mangrove")[0]["locator"] == "p.1"
    assert upgraded.log_usage("reader", DOC, "opened", idempotency_key="new")["item_uri"] == DOC


def test_scope_and_validity_filter_each_dimension(store):
    rows = {
        NOTE: None,
        f"{MOPPLE}/note/work": WORK,
        f"{MOPPLE}/note/world": WORLD,
        f"{MOPPLE}/note/another": {"sphere": "work", "project": "another"},
        f"{MOPPLE}/note/freelance": {"sphere": "freelance", "project": "coast"},
    }
    for uri, scope in rows.items():
        store.put_item(uri, "note", "Harbor", scope=scope, valid_from="2024-01-01",
                       valid_to="2025-01-01")
    for uri, scope in rows.items():
        hits = store.recall("harbor", scope=scope, as_of="2024-01-01")
        assert [hit["uri"] for hit in hits] == [uri]
        assert store.get_item(uri, scope=scope, as_of="2024-02-01")["uri"] == uri
        assert store.get_item(uri, scope=scope, as_of="2025-01-01") is None
    assert store.get_item(f"{MOPPLE}/note/work", as_of="2024-03-01") is None
    work_uri = f"{MOPPLE}/note/work"
    assert store.put_item(work_uri, "note", "Harbor", valid_to="2025-01-01")["scope"]["project"] == "coast"
    assert store.get_item(work_uri, as_of="2024-03-01") is None
    assert store.recall("harbor", scope=WORK, as_of="2023-12-31") == []
    with pytest.raises(ValueError, match="scope"):
        store.put_item(NOTE, "note", "Tide", scope={"spher": "personal"})
    with pytest.raises(ValueError, match="valid_to"):
        store.put_item(NOTE, "note", "Tide", valid_from="2025-01-01", valid_to="2025-01-01")


def test_silence_hides_direct_and_derived_reads_and_survives_write(store):
    store.put_item(ENTITY, "entity", "Reed")
    store.add_document(DOC, "Atlas", "fixture", [{"locator": "p.1", "text": "Blue heron"}])
    store.put_fact(DOC, "edition", 1, state="ratified")
    store.link(ENTITY, DOC, "mentions")
    assert store.silence(DOC)["silenced_at"]
    assert store.get_item(DOC) is None
    assert store.get_item(DOC, include_silenced=True)["title"] == "Atlas"
    assert store.recall("heron") == []
    assert store.facts(DOC) == []
    assert store.around(DOC) == {"nodes": [], "edges": []}
    assert [row["uri"] for row in store.around(ENTITY)["nodes"]] == [ENTITY]

    store.add_document(DOC, "Atlas", "fixture", [{"locator": "p.2", "text": "Blue egret"}])
    assert store.recall("egret") == []
    assert store.restore(DOC)["silenced_at"] is None
    assert store.recall("egret")[0]["locator"] == "p.2"
    assert store.recall("heron") == []
    assert store.facts(DOC)[0]["value"] == 1
    assert store.around(ENTITY)["edges"][0]["rel"] == "mentions"


def test_graph_depth_scope_dates_and_external_references(store):
    external = "hoard://fixture/place/shore"
    store.put_item(ENTITY, "entity", "Reed", scope=WORK, valid_from="2019-01-01")
    store.put_item(NOTE, "note", "Tides", scope=WORK, valid_from="2019-01-01")
    store.put_item(DOC, "document", "Atlas", scope=WORLD, valid_from="2019-01-01")
    edge = store.link(ENTITY, NOTE, "refers_to", valid_from="2020-01-01")
    external_edge = store.link(NOTE, external, "about", to_label="Shore", valid_from="2020-01-01")
    with pytest.raises(ValueError, match="link scope"):
        store.link(NOTE, DOC, "about")
    assert store.around(ENTITY, scope=WORLD)["nodes"] == []
    assert store.around(ENTITY, scope=WORK, as_of="2019-12-31")["edges"] == []
    assert store.around(ENTITY, depth=0, scope=WORK)["edges"] == []
    assert [link["uri"] for link in store.around(ENTITY, depth=1, scope=WORK)["edges"]] == [edge["uri"]]
    result = store.around(ENTITY, depth=3, scope=WORK)
    assert {link["uri"] for link in result["edges"]} == {edge["uri"], external_edge["uri"]}
    assert result["nodes"][-1] == {"uri": external, "kind": "place", "title": "Shore", "external": True}
    assert store.around(external)["nodes"] == []
    assert store.around(external, scope=WORK)["nodes"][1]["uri"] == NOTE


def test_bitemporal_replacement_keeps_old_recorded_view_and_valid_tails(store):
    store.put_item(ENTITY, "entity", "Reed", scope=WORK)
    old = store.put_fact(ENTITY, "color", "green", "2020-01-01", "2026-01-01",
                         evidence={"ref": "sample-a"}, state="ratified")
    new = store.put_fact(ENTITY, "color", "blue", "2022-01-01", "2024-01-01",
                         evidence={"ref": "sample-b"}, state="ratified")
    assert new["supersedes"] == old["uri"]
    assert new["scope"]["project"] == "coast"

    def values(valid, recorded=None, *, states=None):
        return [fact["value"] for fact in store.facts(ENTITY, valid, recorded, scope=WORK, states=states)]

    assert values("2022-01-01", old["recorded_from"]) == ["green"]
    assert values("2022-01-01", new["recorded_from"]) == ["blue"]
    assert values("2022-01-01", "2010-01-01") == []
    assert values("2019-12-31") == []
    assert values("2021-12-31") == ["green"]
    assert values("2023-01-01") == ["blue"]
    assert values("2024-01-01") == ["green"]
    assert values("2026-01-01") == []
    assert values("2023-01-01", states=["superseded"]) == ["green"]
    assert store.facts(ENTITY, "2023-01-01") == []
    latest = store.facts(ENTITY, "2023-01-01", scope=WORK)[0]
    assert latest["source"] == latest["evidence"] == {"ref": "sample-b"}


def test_proposals_promotion_and_explicit_retirement(store):
    store.put_fact(ENTITY, "color", "green", "2020-01-01", state="ratified")
    draft = store.put_fact(ENTITY, "color", {"value": "blue"}, "2022-01-01")
    store.put_fact(ENTITY, "color", "orange", "2022-01-01")
    assert store.facts(ENTITY, "2023-01-01", states=["ratified"])[0]["value"] == "green"
    promoted = store.put_fact(ENTITY, "color", {"value": "blue"}, "2022-01-01", state="ratified")
    assert len(store.facts(ENTITY, "2023-01-01", draft["recorded_from"])) == 2
    assert {row["state"] for row in store.facts(ENTITY, "2023-01-01")} == {"proposed", "ratified"}
    assert [row["value"] for row in store.facts(ENTITY, "2023-01-01", states=["proposed"])] == ["orange"]
    retired = store.put_fact(ENTITY, "color", {"value": "blue"}, "2025-01-01", state="superseded")
    assert retired["supersedes"] == promoted["uri"]
    assert store.facts(ENTITY, "2024-12-31", states=["ratified"])[0]["value"] == {"value": "blue"}
    assert store.facts(ENTITY, "2025-01-01", states=["ratified"]) == []
    assert store.facts(ENTITY, "2025-01-01", promoted["recorded_from"], states=["ratified"])
    assert store.facts(ENTITY, "2025-01-01", states=["superseded"])[0]["uri"] == retired["uri"]


def test_document_citation_fts_and_revision_replacement(store):
    origin = {"path": "Z:/never-opened-fixture.pdf"}
    old = store.add_document(DOC, "Field atlas", origin, [
        {"locator": "p.1", "text": "Heron"}, {"locator": "p.2", "text": "Écologie cervicale"},
    ])
    hits = store.recall('ecologie AND "(*)"', kinds=["document"], source_app="mopple")
    assert len(hits) == 1
    assert hits[0]["uri"] == DOC and hits[0]["locator"] == "p.2"
    assert hits[0]["source"] == origin
    assert hits[0]["snippet"] == "Écologie cervicale"
    assert hits[0]["why"] == {"mode": "text", "vector_status": "no_model",
                             "signals": [{"signal": "text"}], "trust": 0.5, "weight": 1.0}
    assert store.recall("écologie", source_app="fixture") == []
    assert store.recall("écologie", kinds=["note"]) == []
    assert store.recall_details("zzz") == {"hits": [], "mode": "text", "vector_status": "no_model", "pruned": 0}

    new = store.add_document(DOC, "Field atlas", origin, [{"locator": "p.3", "text": "Kestrel"}])
    assert new["revision"] != old["revision"] and new["chunk_count"] == 1
    assert store.recall("heron") == []
    assert store.recall("kestrel")[0]["locator"] == "p.3"
    assert store.add_document(DOC, "Field atlas", origin,
                              [{"locator": "p.3", "text": "Kestrel"}])["revision"] == new["revision"]
    with pytest.raises(ValueError, match="unique"):
        store.add_document(DOC, "Field atlas", origin,
                           [{"locator": "p.3", "text": "A"}, {"locator": "p.3", "text": "B"}])
    assert store.recall("kestrel")[0]["locator"] == "p.3"


def test_replay_is_atomic_writer_scoped_and_preserves_original_result(store):
    original = store.put_item(NOTE, "note", "Tides", idempotency_key="pending-1")
    store.put_item(NOTE, "note", "Fresh tides")
    assert store.put_item(NOTE, "note", "Tides", idempotency_key="pending-1") == original
    assert store.get_item(NOTE)["title"] == "Fresh tides"
    with pytest.raises(IdempotencyConflict):
        store.silence(NOTE, idempotency_key="pending-1")
    log = store.log_usage("reader", NOTE, "opened", {"used": True},
                          by_app="fixture", idempotency_key="pending-1")
    assert log["context"] == {"used": True}
    assert log["item_uri"] == NOTE
    assert store.log_usage("reader", NOTE, "opened", {"used": True},
                           by_app="fixture", idempotency_key="pending-1") == log
    with pytest.raises(ValueError, match="valid_to"):
        store.put_fact(ENTITY, "color", "red", valid_to="1999-01-01", idempotency_key="pending-2")
    saved = store.put_fact(ENTITY, "color", "blue", idempotency_key="pending-2")
    assert store.put_fact(ENTITY, "color", "blue", idempotency_key="pending-2") == saved

    with closing(sqlite3.connect(store.path)) as conn:
        assert conn.execute("SELECT count(*) FROM outbox_seen").fetchone() == (3,)
        assert conn.execute("SELECT count(*) FROM usage").fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM facts").fetchone() == (1,)


def test_concurrent_open_replay_and_fact_writes(tmp_path):
    def write(i):
        store = open_store(tmp_path)
        receipt = store.log_usage("caller", NOTE, "seen", idempotency_key="same-call")
        fact = store.put_fact(ENTITY, "owner", i, valid_from="2022-01-01", state="ratified")
        return receipt, fact

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(write, range(16)))
    assert len({receipt["uri"] for receipt, _ in results}) == 1
    store = open_store(tmp_path)
    facts = sorted((fact for _, fact in results), key=lambda fact: fact["recorded_from"])
    assert len({fact["recorded_from"] for fact in facts}) == 16
    assert [row["uri"] for row in store.facts(ENTITY, "2023-01-01")] == [facts[-1]["uri"]]
    for fact in facts:
        historical = store.facts(ENTITY, "2023-01-01", fact["recorded_from"], states=["ratified"])
        assert [row["value"] for row in historical] == [fact["value"]]
    with closing(sqlite3.connect(store.path)) as conn:
        assert conn.execute("SELECT count(*) FROM usage").fetchone() == (1,)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_explicit_retirement_only_supersedes_asserted_intervals(store):
    first = store.put_fact(ENTITY, "status", "active", "2020-01-01", "2021-01-01", state="ratified")
    second = store.put_fact(ENTITY, "status", "active", "2023-01-01", "2024-01-01", state="ratified")
    args = (ENTITY, "status", "active", "2019-01-01", "2023-06-01")
    retired = store.put_fact(*args, state="superseded", idempotency_key="retire-active")
    assert store.put_fact(*args, state="superseded", idempotency_key="retire-active") == retired

    def retired_from(valid):
        return [row["supersedes"] for row in store.facts(ENTITY, valid, states=["superseded"])]

    assert retired_from("2019-12-31") == []
    assert retired_from("2020-01-01") == [first["uri"]]
    assert retired_from("2021-01-01") == []
    assert retired_from("2022-01-01") == []
    assert retired_from("2023-05-01") == [second["uri"]]
    assert retired_from("2023-06-01") == []
    assert store.facts(ENTITY, "2023-06-01")[0]["value"] == "active"
    assert store.facts(ENTITY, "2023-05-01", second["recorded_from"])[0]["uri"] == second["uri"]
    with pytest.raises(ValueError, match="No matching assertion"):
        store.put_fact(ENTITY, "status", "missing", "2020-01-01", state="superseded")
