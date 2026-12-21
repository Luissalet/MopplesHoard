import importlib
from hashlib import sha256
import json
import sqlite3

import pytest

from mopple_hoard.migrate import faustus_documents as importer
from mopple_hoard.migrate.__main__ import main
from mopple_hoard.migrate.faustus_documents import plan, run

store_module = importlib.import_module("mopple_hoard.store")

_SCHEMA = """
CREATE TABLE databases (id TEXT PRIMARY KEY, name TEXT, tenant_id TEXT);
CREATE TABLE collections (id TEXT PRIMARY KEY, name TEXT, dimension INTEGER, database_id TEXT);
CREATE TABLE segments (id TEXT PRIMARY KEY, type TEXT, scope TEXT, collection TEXT);
CREATE TABLE embeddings (
    id INTEGER PRIMARY KEY, segment_id TEXT, embedding_id TEXT, seq_id BLOB,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(segment_id, embedding_id)
);
CREATE TABLE embedding_metadata (
    id INTEGER REFERENCES embeddings(id), key TEXT, string_value TEXT, int_value INTEGER,
    float_value REAL, bool_value INTEGER, PRIMARY KEY (id, key)
);
INSERT INTO databases VALUES ('db-1', 'default_database', 'default_tenant');
INSERT INTO collections VALUES
    ('c1', 'odysseus_rag_fastembed', 384, 'db-1'), ('c2', 'odysseus_rag_custom', 768, 'db-1'),
    ('c3', 'odysseus_memories', 384, 'db-1'), ('c4', 'odysseus_rag', 384, 'db-1');
INSERT INTO segments VALUES
    ('s1', 'test', 'METADATA', 'c1'), ('s2', 'test', 'METADATA', 'c2'),
    ('s3', 'test', 'METADATA', 'c3'), ('s4', 'test', 'METADATA', 'c4');
"""

# (lanes, chunk id, metadata): the text is the "chroma:document" key, as Chroma stores it.
_CHUNKS = [
    (("s1", "s2"), "k-two", {"chroma:document": "The toy mineral is solid.", "owner": "test-owner",
                             "source": "/samples/minerals.txt", "filename": "minerals.txt",
                             "locator": "p2#b0", "page": 2, "pii_redacted": True}),
    (("s1",), "k-one", {"chroma:document": "The toy mineral is blue.", "owner": "test-owner",
                        "source": "/samples/minerals.txt", "filename": "minerals.txt",
                        "locator": "p1#b0", "page": 1, "project": "sample-project"}),
    (("s1",), "k-other", {"chroma:document": "Another owner keeps a separate copy.",
                          "owner": "other-owner", "source": "/samples/minerals.txt"}),
    (("s4",), "k-loose", {"chroma:document": "A pasted note without a file.", "owner": "test-owner"}),
    (("s1",), "k-nobody", {"chroma:document": "Indexed before owners existed.",
                           "source": "C:\\samples\\legacy.md", "chunk_id": 3}),
    (("s3",), "memory-vector", {"chroma:document": "A memory vector, not a document.", "owner": "test-owner"}),
]


def _write(path, chunks=_CHUNKS):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    try:
        db.executescript(_SCHEMA)
        row = 0
        for lanes, chunk_id, metadata in chunks:
            for lane in lanes:
                row += 1
                db.execute("INSERT INTO embeddings (id, segment_id, embedding_id) VALUES (?, ?, ?)",
                           (row, lane, chunk_id))
                for key, value in metadata.items():
                    columns = {str: "string_value", bool: "bool_value", int: "int_value", float: "float_value"}
                    db.execute(f"INSERT INTO embedding_metadata (id, key, {columns[type(value)]}) VALUES (?, ?, ?)",
                               (row, key, value))
        db.commit()
    finally:
        db.close()


@pytest.fixture
def snapshot(tmp_path):
    root = tmp_path / "snapshot"
    _write(root / "chroma" / "chroma.sqlite3")
    return root


@pytest.fixture
def store(tmp_path):
    return store_module.open_store(tmp_path / "mopple")


def _faustus_digest(value):
    # The digest Faustus uses to map a search result to a Mopple URI.
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")).hexdigest()


def _faustus_uri(owner, source, chunk_id):
    key = source if source else ["source-less", chunk_id]
    return "hoard://faustus/document/rag-" + _faustus_digest(["db-1", owner, key])


def _faustus_scope(owner):
    world = f"faustus-owner-{_faustus_digest(owner)}" if owner else "faustus-owner-unassigned"
    return {"sphere": "personal", "project": None, "world": world}


def _documents(store):
    with sqlite3.connect(store.path) as db:
        db.row_factory = sqlite3.Row
        return {row["uri"]: dict(row) for row in db.execute("""
            SELECT i.uri, i.title, i.sphere, i.project, i.world, i.silenced_at, d.revision,
                   (SELECT json_group_array(json_array(c.locator, c.text))
                    FROM (SELECT locator, text FROM chunks WHERE document_uri = i.uri ORDER BY ordinal) c) AS chunks
            FROM items i JOIN documents d ON d.uri = i.uri
        """)}

def test_plan_counts_without_content(snapshot):
    report = plan(snapshot)
    assert report["source"] == {"format": "sqlite", "databases": 1, "worlds": 3, "collections": {
        "odysseus_rag": 1, "odysseus_rag_custom": 1, "odysseus_rag_fastembed": 4}}
    assert report["expected"] == {"documents": 4, "chunks": 5}
    assert report["source_differences"] == {"lane_replicas": 1}
    assert report["missing"] == []
    text = json.dumps(report)
    assert "mineral" not in text and "test-owner" not in text and "samples" not in text
    assert run(snapshot, None) == {**report, "dry_run": True}


def test_uris_and_scopes_are_the_ones_faustus_looks_up(snapshot, store):
    result = run(snapshot, store, dry_run=False)
    assert result["complete"] is True and result["error"] is None and result["unsettled"] == 0
    assert result["changes"] == {"added": 4}
    assert result["accepted"] == {"added": 4, "chunks": 5}
    stored = _documents(store)
    expected = {
        _faustus_uri("test-owner", "/samples/minerals.txt", None): ("test-owner", "minerals.txt", [
            ["p1#b0", "The toy mineral is blue."], ["p2#b0", "The toy mineral is solid."]]),
        _faustus_uri("other-owner", "/samples/minerals.txt", None): ("other-owner", "minerals.txt", [
            ["chunk:k-other", "Another owner keeps a separate copy."]]),
        _faustus_uri("test-owner", None, "k-loose"): ("test-owner", "Document", [
            ["chunk:k-loose", "A pasted note without a file."]]),
        _faustus_uri(None, "C:\\samples\\legacy.md", None): (None, "legacy.md", [
            ["chunk:3", "Indexed before owners existed."]]),
    }
    assert set(stored) == set(expected)
    for uri, (owner, title, chunks) in expected.items():
        row = stored[uri]
        scope = _faustus_scope(owner)
        assert (row["sphere"], row["project"], row["world"]) == ("personal", "", scope["world"])
        assert row["title"] == title
        assert json.loads(row["chunks"]) == chunks
        assert row["silenced_at"] is None
    # The project of a chunk is kept in the origin, not in the scope Faustus queries.
    document = store.get_item(_faustus_uri("test-owner", "/samples/minerals.txt", None),
                              scope=_faustus_scope("test-owner"))
    assert document is not None
    hits = store.recall("toy mineral", scope=_faustus_scope("test-owner"), kinds=["document"])
    assert _faustus_uri("test-owner", "/samples/minerals.txt", None) in json.dumps(hits)


def test_same_snapshot_twice_writes_nothing(snapshot, store):
    run(snapshot, store, dry_run=False)
    before = _documents(store)
    again = run(snapshot, store, dry_run=False)
    assert again["changes"] == {"unchanged": 4}
    assert again["accepted"] == {}
    assert again["complete"] is True
    assert _documents(store) == before


def test_dry_run_with_a_destination_counts_without_writing(snapshot, store):
    preview = run(snapshot, store, dry_run=True)
    assert preview["changes"] == {"added": 4}
    assert "accepted" not in preview
    assert _documents(store) == {}


def test_later_snapshot_adds_changes_silences_and_restores(snapshot, store, tmp_path):
    run(snapshot, store, dry_run=False)
    first = _documents(store)
    loose = _faustus_uri("test-owner", None, "k-loose")
    minerals = _faustus_uri("test-owner", "/samples/minerals.txt", None)

    later = [list(chunk) for chunk in _CHUNKS if chunk[1] != "k-loose"]
    later[0][2] = {**later[0][2], "chroma:document": "The toy mineral is very solid."}
    later.append((("s1",), "k-new", {"chroma:document": "A new file.", "owner": "test-owner",
                                     "source": "/samples/new.txt"}))
    second_root = tmp_path / "second"
    _write(second_root / "chroma" / "chroma.sqlite3", later)
    result = run(second_root, store, dry_run=False)
    assert result["changes"] == {"added": 1, "changed": 1, "removed": 1, "unchanged": 2}
    assert result["complete"] is True
    stored = _documents(store)
    assert stored[loose]["silenced_at"] is not None
    assert stored[minerals]["revision"] != first[minerals]["revision"]
    assert json.loads(stored[minerals]["chunks"])[1] == ["p2#b0", "The toy mineral is very solid."]
    assert store.get_item(loose, scope=_faustus_scope("test-owner")) is None

    # The first snapshot again: the removed document comes back and the
    # changed one returns to its earlier content (written again, not replayed).
    back = run(snapshot, store, dry_run=False)
    assert back["changes"] == {"changed": 1, "removed": 1, "restored": 1, "unchanged": 3}
    assert back["complete"] is True
    stored = _documents(store)
    assert stored[loose]["silenced_at"] is None
    assert stored[minerals]["revision"] == first[minerals]["revision"]
    assert json.loads(stored[minerals]["chunks"]) == json.loads(first[minerals]["chunks"])
    assert stored[_faustus_uri("test-owner", "/samples/new.txt", None)]["silenced_at"] is not None


def test_an_export_gives_the_same_documents(snapshot, store, tmp_path):
    export = {"format": "chroma-export", "version": 1, "collections": []}
    names = {"s1": ("c1", "odysseus_rag_fastembed"), "s2": ("c2", "odysseus_rag_custom"),
             "s3": ("c3", "odysseus_memories"), "s4": ("c4", "odysseus_rag")}
    for segment, (identifier, name) in names.items():
        records = [{"id": chunk_id, "document": metadata["chroma:document"],
                    "metadata": {k: v for k, v in metadata.items() if k != "chroma:document"}}
                   for lanes, chunk_id, metadata in _CHUNKS if segment in lanes]
        export["collections"].append({"id": identifier, "name": name, "database_id": "db-1",
                                      "records": records})
    root = tmp_path / "exported"
    (root / "chroma").mkdir(parents=True)
    (root / "chroma" / "export.json").write_text(json.dumps(export), encoding="utf-8")
    assert plan(root)["expected"] == plan(snapshot)["expected"]
    assert plan(root)["source"]["format"] == "export"
    run(snapshot, store, dry_run=False)
    again = run(root, store, dry_run=False)
    assert again["changes"] == {"unchanged": 4}


def test_a_snapshot_without_the_index_removes_nothing(snapshot, store, tmp_path):
    run(snapshot, store, dry_run=False)
    empty = tmp_path / "empty"
    empty.mkdir()
    result = run(empty, store, dry_run=False)
    assert result["skipped"] and result["complete"] is True
    assert result["missing"] == ["chroma/chroma.sqlite3", "chroma/export.json"]
    assert all(row["silenced_at"] is None for row in _documents(store).values())


def test_divergent_replicas_are_left_out_without_their_text(tmp_path, store):
    chunks = [list(chunk) for chunk in _CHUNKS]
    chunks.append((("s2",), "k-one", {**_CHUNKS[1][2], "chroma:document": "Conflicting text."}))
    root = tmp_path / "divergent"
    _write(root / "chroma" / "chroma.sqlite3", chunks)
    result = run(root, store, dry_run=False)
    assert result["source_differences"]["divergent_replicas"] == 1
    assert "Conflicting" not in json.dumps(result)
    texts = json.dumps([row["chunks"] for row in _documents(store).values()])
    assert "Conflicting" not in texts and "is blue" not in texts


def test_the_command_line_applies_and_reports(snapshot, tmp_path, capsys):
    assert main(["plan", "--source", "faustus-documents", "--source-path", str(snapshot)]) == 0
    assert json.loads(capsys.readouterr().out)["expected"]["documents"] == 4
    target = tmp_path / "cli-target"
    args = ["run", "--source", "faustus-documents", "--source-path", str(snapshot),
            "--apply", "--data-dir", str(target)]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["accepted"]["added"] == 4
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["changes"] == {"unchanged": 4}


def test_helpers_match_the_documented_identity():
    assert importer.document_uri("db-1", "o", "s") == _faustus_uri("o", "s", None)
    assert importer.owner_scope(None) == _faustus_scope(None)