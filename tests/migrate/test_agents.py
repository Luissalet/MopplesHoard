"""Migration tests with isolated Markdown fixtures and the documented store contract."""

from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path

import pytest

from mopple_hoard.migrate.agents import plan, run


class StoreDouble:
    """Hold only the fields returned by the store API used by this importer."""

    def __init__(self):
        self.items = {}
        self.documents = {}
        self.keys = set()
        self.fail_after = None

    def get_item(self, uri, *, scope=None, include_silenced=False):
        assert include_silenced
        item = self.items.get(uri)
        return item if item and item["scope"] == scope else None

    def put_item(self, uri, kind, title, text="", scope=None, source=None, valid_from=None, meta=None,
                 *, by_app=None, idempotency_key=None):
        self.record_key(idempotency_key)
        item = dict(uri=uri, kind=kind, title=title, text=text, scope=scope, source=source,
                    meta=meta, by_app=by_app)
        self.items[uri] = item
        return item

    def add_document(self, uri, title, origin, chunks, scope=None, *, by_app=None, idempotency_key=None):
        self.record_key(idempotency_key)
        self.items[uri] = dict(uri=uri, kind="document", title=title, source=origin, scope=scope, by_app=by_app)
        self.documents[uri] = chunks
        return dict(uri=uri, chunk_count=len(chunks))

    def record_key(self, key):
        assert key and key not in self.keys
        if len(self.keys) == self.fail_after:
            raise OSError("Private diagnostic from the pretend store")
        self.keys.add(key)


def write(root, relative, text):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.write_bytes(text.encode("utf-8"))


def select(root, *paths):
    entries = [
        dict(path=path, sha256=sha256((root / path).read_bytes()).hexdigest(),
             scope={"sphere": "work", "project": "training"})
        for path in paths
    ]
    write(root, "agents-migration.json", json.dumps({"files": entries}))


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "source"
    write(root, "MEMORY.md", "\ufeff# First\r\nOne\r\n" + chr(96) * 3 +
          "\r\n# Example in fence\r\n" + chr(96) * 3 + "\r\n## Second\r\nTwo\r\n")
    write(root, "AGENTS.md", "# Startup\nRules\n")
    write(root, "CRITERIOS.md", "# Criteria\nGuidance\n")
    write(root, "Agents/cursor/AGENTS.md", "# Client startup\n")
    write(root, "Research/topic/brief.md", "# Brief\nSynthetic telescope\n## Notes\nA measurement.\n")
    write(root, "notes/guide.md", "# Guide\nA procedure.\n")
    write(root, "Research/topic/unreviewed.md", "Never included")
    write(root, "Research/_wt/temp/AGENTS.md", "Never included")
    write(root, "Research/qa/evidence.md", "Never included")
    write(root, "Research/scratch.log", "Never included")
    write(root, "Agents/cursor/state.json", '{"transient": true}')
    select(root, "Research/topic/brief.md", "notes/guide.md")
    return root


def test_plan_and_dry_run_only_count(workspace):
    store = StoreDouble()
    before = {p.relative_to(workspace): p.read_bytes() for p in workspace.rglob("*") if p.is_file()}
    expected = plan(workspace)
    assert expected == {
        "files": {"memory": 1, "mirror": 3, "library": 2},
        "items": 7, "chunks": 3, "empty": 0,
        "missing": ["Agents/faustus-agora/AGENTS.md", "Agents/gemini-agora/AGENTS.md"],
        "selection_manifest": True,
    }
    report = run(workspace, store)
    assert report["dry_run"] and report["complete"]
    assert report["differences"]["create"] == 7
    assert not store.items and not store.keys
    assert before == {p.relative_to(workspace): p.read_bytes() for p in workspace.rglob("*") if p.is_file()}


def test_mappings_and_repeat(workspace):
    store = StoreDouble()
    report = run(workspace, store, dry_run=False)
    assert report["complete"] and report["differences"]["written"] == 7
    memory = [item for item in store.items.values() if item["by_app"] == "codex"]
    assert len(memory) == 2
    assert all(item["kind"] == "note" for item in memory)
    assert "# Example in fence" in memory[0]["text"]
    assert "".join(item["text"] for item in memory) == (
        (workspace / "MEMORY.md").read_bytes().decode("utf-8-sig")
    )
    mirrors = [item for item in store.items.values() if item["kind"] == "note" and item["by_app"] == "agents"]
    assert all(item["meta"] == {"authority": "disk", "review_state": "ratified"} for item in mirrors)
    documents = [item for item in store.items.values() if item["kind"] == "document"]
    assert all(item["scope"] == {"sphere": "work", "project": "training", "world": None} for item in documents)
    assert len({chunk["locator"] for chunk in store.documents[documents[0]["uri"]]}) == 2
    assert all(not Path(item["source"]["path"]).is_absolute() for item in store.items.values())
    repeat = run(workspace, store, dry_run=False)
    assert repeat["differences"]["unchanged"] == 7
    assert repeat["differences"]["written"] == 0
    assert len(store.keys) == 7


def test_resumes_after_partial_write(workspace):
    store = StoreDouble()
    store.fail_after = 2
    first = run(workspace, store, dry_run=False)
    assert not first["complete"]
    assert first["differences"]["written"] == 2
    assert first["differences"]["failed"] == 1
    assert first["differences"]["pending"] == 4
    assert first["issues"][0]["error_type"] == "OSError"
    assert "Private diagnostic" not in repr(first)
    store.fail_after = None
    retry = run(workspace, store, dry_run=False)
    assert retry["complete"]
    assert retry["differences"]["unchanged"] == 2
    assert retry["differences"]["written"] == 5


def test_conflicting_snapshot_does_not_write_any_missing_slots(workspace):
    store = StoreDouble()
    store.fail_after = 1
    run(workspace, store, dry_run=False)
    store.fail_after = None
    write(workspace, "MEMORY.md", "# Different\nReplacement.\n")
    report = run(workspace, store, dry_run=False)
    assert not report["complete"]
    assert report["differences"]["conflict"] == 1
    assert set(report["issues"][0]["fields"]) == {"title", "text", "source"}
    assert report["differences"]["pending"] == 5
    assert report["differences"]["written"] == 0
    assert len(store.items) == 1


def test_no_manifest_keeps_mixed_folders_out(workspace):
    (workspace / "agents-migration.json").unlink()
    result = plan(workspace)
    assert not result["selection_manifest"]
    assert result["files"]["library"] == 0
    assert result["items"] == 5


@pytest.mark.parametrize("relative", ["Research/qa/evidence.md", "Research/_wt/temp/AGENTS.md",
                                     "Research/scratch.log", "notes/../AGENTS.md"])
def test_manifest_cannot_select_operational_artifacts(workspace, relative):
    select(workspace, relative)
    with pytest.raises(ValueError, match="outside the Markdown collections"):
        plan(workspace)


def test_selection_cannot_enter_nested_worktree(workspace):
    write(workspace, "Research/topic/.git", "gitdir: fixture")
    with pytest.raises(ValueError, match="repository boundary"):
        plan(workspace)


def test_wrong_digest_prevents_partial_import(workspace):
    store = StoreDouble()
    write(workspace, "notes/guide.md", "# Changed after review\n")
    with pytest.raises(ValueError, match="reviewed digest"):
        run(workspace, store, dry_run=False)
    assert not store.items


def test_long_lines_have_distinct_citable_fragments(tmp_path):
    text = "a" * 8_001 + "\n"
    write(tmp_path, "MEMORY.md", text)
    store = StoreDouble()
    result = run(tmp_path, store, dry_run=False)
    assert result["differences"]["written"] == 3
    assert "".join(item["text"] for item in store.items.values()) == text
    assert [item["source"]["locator"] for item in store.items.values()] == [
        "L1:1-L1:4000", "L1:4001-L1:8000", "L1:8001-L1:8002",
    ]


def test_live_store_reads_and_retries(workspace, tmp_path):
    if find_spec("mopple_hoard.store") is None:
        pytest.skip("Store branch is not integrated in this worktree")
    from mopple_hoard.store import open_store

    store = open_store(tmp_path / "mopple")
    result = run(workspace, store, dry_run=False)
    assert result["complete"] and result["differences"]["written"] == 7
    work_scope = {"sphere": "work", "project": "training", "world": None}
    hits = store.recall("telescope", scope=work_scope, kinds=["document"])
    assert len(hits) == 1
    assert hits[0]["locator"] == "L1:1-L2:20"
    assert hits[0]["source"]["path"] == "Research/topic/brief.md"
    assert not store.recall("telescope")
    repeat = run(workspace, store, dry_run=False)
    assert repeat["complete"] and repeat["differences"]["unchanged"] == 7
