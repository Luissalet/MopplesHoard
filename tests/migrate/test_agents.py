"""Agent knowledge importer: isolated Markdown fixtures against a real Store in a temporary folder."""

import importlib
from hashlib import sha256
import json
from pathlib import Path

import pytest

from mopple_hoard.migrate.__main__ import main
from mopple_hoard.migrate.agents import plan, run

store_module = importlib.import_module("mopple_hoard.store")

PERSONAL = {"sphere": "personal", "project": None, "world": None}
TRAINING = {"sphere": "work", "project": "training", "world": None}
MEMORY = ("﻿# First\r\nOne\r\n" + chr(96) * 3 + "\r\n# Example in fence\r\n" + chr(96) * 3
          + "\r\n## Second\r\nTwo\r\n")


def write(root, relative, text):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.write_bytes(text.encode("utf-8"))


def select(root, *paths, scope=None):
    entries = [
        dict(path=path, sha256=sha256((root / path).read_bytes()).hexdigest(), scope=scope or TRAINING)
        for path in paths
    ]
    write(root, "agents-migration.json", json.dumps({"files": entries}))


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "source"
    write(root, "MEMORY.md", MEMORY)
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


@pytest.fixture
def store(tmp_path):
    return store_module.open_store(tmp_path / "mopple")


def owned(store):
    """Every row of this importer, silenced ones included, keyed by URI."""
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(store.path)) as conn:
        conn.row_factory = sqlite3.Row
        return {row["uri"]: dict(row) for row in conn.execute(
            "SELECT * FROM items WHERE uri LIKE 'hoard://agents/%'")}


def visible(store):
    return {uri for uri, row in owned(store).items() if row["silenced_at"] is None}


def test_plan_and_dry_run_only_count(workspace, store):
    before = {p.relative_to(workspace): p.read_bytes() for p in workspace.rglob("*") if p.is_file()}
    expected = plan(workspace)
    assert expected == {
        "files": {"memory": 1, "mirror": 3, "library": 2},
        "items": 7, "chunks": 3, "empty": 0,
        "missing": ["Agents/faustus-agora/AGENTS.md", "Agents/gemini-agora/AGENTS.md"],
        "selection_manifest": True,
        "scopes": {"personal_general": 5, "with_project": 2, "other": 0},
    }
    report = run(workspace, store)
    assert report["dry_run"] and report["complete"] and report["status"] == "dry_run"
    assert report["changes"]["added"] == 7 and report["writes"] == 7
    assert not owned(store)
    assert run(workspace, None)["status"] == "dry_run"
    with pytest.raises(ValueError):
        run(workspace, None, dry_run=False)
    assert before == {p.relative_to(workspace): p.read_bytes() for p in workspace.rglob("*") if p.is_file()}


def test_mappings_scopes_and_repeat_without_writes(workspace, store):
    report = run(workspace, store, dry_run=False)
    assert report["complete"] and report["status"] == "complete"
    assert report["accepted"] == {"added": 7} and report["unsettled"] == 0
    rows = owned(store)
    memory = [store.get_item(uri, scope=PERSONAL) for uri, row in rows.items() if row["by_app"] == "codex"]
    assert len(memory) == 2 and all(item["kind"] == "note" for item in memory)
    assert "".join(item["text"] for item in sorted(memory, key=lambda i: i["title"])) == MEMORY[1:]
    mirrors = [store.get_item(uri, scope=PERSONAL) for uri, row in rows.items()
               if row["by_app"] == "agents" and row["kind"] == "note"]
    assert len(mirrors) == 3
    assert all(item["meta"] == {"authority": "disk", "review_state": "ratified"} for item in mirrors)
    documents = [uri for uri, row in rows.items() if row["kind"] == "document"]
    assert len(documents) == 2
    assert all(store.get_item(uri, scope=TRAINING) for uri in documents)
    assert all((rows[uri]["sphere"], rows[uri]["project"]) == ("personal", "") for uri in rows
               if uri not in documents)
    repeat = run(workspace, store, dry_run=False)
    assert repeat["changes"] == {"added": 0, "changed": 0, "removed": 0, "restored": 0,
                                 "unchanged": 7, "kept": 0}
    assert repeat["writes"] == 0 and repeat["accepted"] == {} and repeat["complete"]
    assert owned(store) == rows


def test_changed_file_is_rewritten_under_the_same_uri(workspace, store):
    run(workspace, store, dry_run=False)
    uris = set(owned(store))
    write(workspace, "MEMORY.md", MEMORY.replace("Two", "Two, revised"))
    write(workspace, "AGENTS.md", "# Startup\nRules, revised\n")
    report = run(workspace, store, dry_run=False)
    assert report["changes"]["changed"] == 2 and report["changes"]["unchanged"] == 5
    assert report["complete"] and set(owned(store)) == uris
    assert run(workspace, store, dry_run=False)["writes"] == 0


def test_appended_memory_only_adds_the_new_section(workspace, store):
    run(workspace, store, dry_run=False)
    write(workspace, "MEMORY.md", MEMORY + "## Third\r\nThree\r\n")
    report = run(workspace, store, dry_run=False)
    assert report["changes"]["added"] == 1 and report["changes"]["changed"] == 0
    assert report["writes"] == 1 and report["complete"]


def test_shrunk_memory_is_silenced_and_restored(workspace, store):
    run(workspace, store, dry_run=False)
    write(workspace, "MEMORY.md", "# First\nOne\n")
    shrink = run(workspace, store, dry_run=False)
    assert shrink["changes"]["removed"] == 1 and shrink["changes"]["changed"] == 1
    assert len(visible(store)) == 6 and len(owned(store)) == 7
    write(workspace, "MEMORY.md", MEMORY)
    back = run(workspace, store, dry_run=False)
    assert back["changes"]["restored"] == 1 and back["complete"]
    assert len(visible(store)) == 7
    assert run(workspace, store, dry_run=False)["writes"] == 0


@pytest.mark.parametrize("damage", ["missing", "empty"])
def test_missing_or_empty_fixed_file_keeps_what_was_imported(workspace, store, damage):
    run(workspace, store, dry_run=False)
    if damage == "missing":
        (workspace / "MEMORY.md").unlink()
    else:
        write(workspace, "MEMORY.md", "  \n")
    report = run(workspace, store, dry_run=False)
    assert report["changes"]["kept"] == 2 and report["changes"]["removed"] == 0
    assert report["writes"] == 0 and len(visible(store)) == 7


def test_library_follows_the_manifest(workspace, store):
    run(workspace, store, dry_run=False)
    (workspace / "agents-migration.json").unlink()
    alone = run(workspace, store, dry_run=False)
    assert alone["changes"]["kept"] == 2 and alone["writes"] == 0
    select(workspace, "notes/guide.md")
    narrower = run(workspace, store, dry_run=False)
    assert narrower["changes"]["removed"] == 1 and len(visible(store)) == 6
    select(workspace)
    emptied = run(workspace, store, dry_run=False)
    assert emptied["changes"]["removed"] == 1 and len(visible(store)) == 5
    select(workspace, "Research/topic/brief.md", "notes/guide.md")
    again = run(workspace, store, dry_run=False)
    assert again["changes"]["restored"] == 2 and len(visible(store)) == 7


def test_scope_change_moves_the_document(workspace, store):
    run(workspace, store, dry_run=False)
    other = {"sphere": "personal", "project": "topic", "world": None}
    select(workspace, "Research/topic/brief.md", "notes/guide.md", scope=other)
    report = run(workspace, store, dry_run=False)
    assert report["changes"]["changed"] == 2 and report["complete"]
    assert report["scopes"]["with_project"] == 2
    hits = store.recall("telescope", scope=other, kinds=["document"])
    assert len(hits) == 1
    assert not store.recall("telescope", scope=TRAINING, kinds=["document"])


def test_rows_written_by_hand_are_never_retired(workspace, store):
    run(workspace, store, dry_run=False)
    store.put_item("hoard://agents/note/written-by-an-agent", "note", "Manual", "Kept",
                   scope=PERSONAL, source={"session": "manual"}, by_app="codex")
    store.put_item("hoard://codex/memory/lesson", "note", "Lesson", "Kept", scope=PERSONAL, by_app="codex")
    select(workspace)
    write(workspace, "MEMORY.md", "# First\nOne\n")
    run(workspace, store, dry_run=False)
    assert store.get_item("hoard://agents/note/written-by-an-agent", scope=PERSONAL)
    assert store.get_item("hoard://codex/memory/lesson", scope=PERSONAL)


def test_resumes_after_a_failed_write_without_leaking_text(workspace, store, monkeypatch):
    calls = {"n": 0}
    original = store.put_item

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 3:
            raise OSError("Private diagnostic from the pretend store")
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "put_item", flaky)
    first = run(workspace, store, dry_run=False)
    assert first["status"] == "partial" and not first["complete"]
    assert first["error"] == {"type": "OSError"} and first["accepted"] == {"added": 2}
    assert "Private diagnostic" not in json.dumps(first)
    retry = run(workspace, store, dry_run=False)
    assert retry["complete"] and retry["changes"]["unchanged"] == 2 and retry["changes"]["added"] == 5


def test_report_carries_counts_not_text_or_paths(workspace, store):
    text = json.dumps(run(workspace, store, dry_run=False))
    for secret in ("telescope", "Rules", "brief.md", "guide", str(workspace)):
        assert secret not in text


def test_live_store_search_and_citation(workspace, store):
    run(workspace, store, dry_run=False)
    hits = store.recall("telescope", scope=TRAINING, kinds=["document"])
    assert len(hits) == 1
    assert hits[0]["locator"] == "L1:1-L2:20"
    assert hits[0]["source"]["path"] == "Research/topic/brief.md"
    assert not store.recall("telescope")


def test_cli_apply_twice(workspace, tmp_path, capsys):
    data = tmp_path / "cli-data"
    args = ["run", "--source", "agents", "--source-path", str(workspace), "--apply", "--data-dir", str(data)]
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["accepted"] == {"added": 7}
    assert main(args) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["writes"] == 0 and second["status"] == "complete"


def test_wrong_digest_prevents_any_write(workspace, store):
    write(workspace, "notes/guide.md", "# Changed after review\n")
    with pytest.raises(ValueError, match="reviewed digest"):
        run(workspace, store, dry_run=False)
    assert not owned(store)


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


def test_long_lines_have_distinct_citable_fragments(tmp_path, store):
    text = "a" * 8_001 + "\n"
    write(tmp_path / "source", "MEMORY.md", text)
    result = run(tmp_path / "source", store, dry_run=False)
    assert result["accepted"] == {"added": 3}
    items = [store.get_item(uri, scope=PERSONAL) for uri in owned(store)]
    assert "".join(item["text"] for item in sorted(items, key=lambda i: int(
        i["source"]["locator"].split(":")[1].split("-")[0]))) == text
    assert sorted(item["source"]["locator"] for item in items) == [
        "L1:1-L1:4000", "L1:4001-L1:8000", "L1:8001-L1:8002",
    ]
    assert all(not Path(item["source"]["path"]).is_absolute() for item in items)
