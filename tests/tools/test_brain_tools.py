import importlib
from contextlib import closing
import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from mopple_hoard.tools import install_agent_routes


def make_client(data_dir):
    app = FastAPI()
    install_agent_routes(app, data_dir=data_dir)
    return TestClient(app)


def call(client, tool, **args):
    response = client.post(f"/api/agent/mopple_{tool}", json=args)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def brain_client(tmp_path, monkeypatch):
    host = importlib.import_module("mopple_hoard.brain.host")
    monkeypatch.setenv("MOPPLE_DATA_DIR", str(tmp_path))
    return make_client(tmp_path), host


def test_vault_tool_writes_and_reads_a_local_note(brain_client, tmp_path):
    client, _ = brain_client
    path = "Notes/fixture.md"
    content = "# Fixture\n\nThe violet library."
    write = call(client, "note_write", path=path, content=content)
    assert write["ok"] is True
    assert write["note"]["path"] == path
    read = call(client, "note_read", path=path)
    assert read["ok"] is True and "The violet library." in read["note"]["content"]
    assert call(client, "note_read", path="Notes/missing.md")["kind"] == "not_found"
    assert call(client, "note_write", path="../outside.md", content=content)["kind"] == "invalid_arguments"
    assert list(tmp_path.rglob("fixture.md"))


def test_ask_reports_missing_model_and_scope(brain_client, monkeypatch):
    client, _ = brain_client
    from mopple_hoard.brain import graph_ask

    monkeypatch.setattr(graph_ask, "default_llm", lambda owner: None)
    answer = call(client, "ask", question="What was mentioned?")
    assert answer["kind"] == "not_available"
    assert answer["status"] == "no_model"
    scoped = call(client, "ask", question="What was mentioned?", scope={"sphere": "work"})
    assert scoped["kind"] == "not_available"
    assert "scope" in scoped["error"]


def test_review_reads_local_brain_queue(brain_client):
    client, _ = brain_client
    review = call(client, "review", limit=1)
    assert review["ok"] is True
    assert review["contradictions"] == []
    assert review["expired"] == []


def test_brain_entity_lookup_and_timeline(brain_client):
    client, host = brain_client
    from mopple_hoard.brain import entities

    person = entities.upsert_entity(host.owner_id(), "Sample Person", type="person", aliases=["Fixture"])
    profile = call(client, "entity", name_or_uri="Fixture")
    assert profile["ok"] is True
    assert profile["entity"]["id"] == person["id"]
    result = call(client, "timeline", name_or_uri=profile["uri"], limit=1)
    assert result["ok"] is True
    assert result["events"] == profile["timeline"][-1:][::-1]
    assert call(client, "timeline", name_or_uri="Absent Person")["kind"] == "not_found"


def test_catalogue_reads_local_registry(tmp_path):
    catalog = importlib.import_module("mopple_hoard.catalog")
    if not hasattr(catalog, "open_catalog"):
        pytest.skip("Catalog read API is not installed")
    client = make_client(tmp_path)
    assert call(client, "catalog") == {"ok": True, "sources": []}
    assert call(client, "catalog", source="fixture")["kind"] == "not_found"

    source = tmp_path / "source.sqlite3"
    with closing(sqlite3.connect(source)) as conn, conn:
        conn.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, label TEXT)")
        conn.execute("INSERT INTO records VALUES (1, 'fixture')")
    catalog.open_catalog(tmp_path).register_source("fixture", {
        "engine": "sqlite", "path": str(source), "tables": ["records"],
    })
    source.unlink()

    assert [entry["source_id"] for entry in call(client, "catalog")["sources"]] == ["fixture"]
    result = call(client, "catalog", source="fixture")
    assert result["ok"] is True
    assert [table["name"] for table in result["source"]["tables"]] == ["records"]


def test_ask_reports_empty_fallback_as_not_found(brain_client, monkeypatch):
    client, host = brain_client
    from mopple_hoard.brain import entities, graph_ask

    async def invalid_plan(*args, **kwargs):
        return "invalid plan"

    monkeypatch.setattr(graph_ask, "default_llm", lambda owner: invalid_plan)
    entities.upsert_entity(host.owner_id(), "Sample Person", type="person")
    result = call(client, "ask", question="Quasar")
    assert result["status"] == "degraded"
    assert result["answer"] == "" and result["fragments"] == []
    assert result["ok"] is False
    assert result["kind"] == "not_found"
