"""What the brain gets from Mopple's Hoard instead of its original host."""
from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mopple_hoard.brain import db as brain_db
from mopple_hoard.brain import entities, host, notes, vault


def test_brain_files_live_in_the_mopple_data_dir(_isolated_brain):
    data = str(_isolated_brain)
    assert host.data_dir() == data
    assert brain_db.db_path() == os.path.join(data, "brain.db")
    assert vault.vault_root("").startswith(os.path.join(data, "vault"))
    notes.write_note("", "Notes/Hola.md", "hola")
    assert os.path.isfile(os.path.join(vault.vault_root(""), "Notes", "Hola.md"))
    assert os.path.isfile(os.path.join(data, "brain.db"))


def test_without_memory_sources_sync_retires_nothing(_isolated_brain):
    host.set_memory(None, None, None)
    assert not host.has_memory()
    assert vault._memory_listing("") == ([], False)
    assert vault._personal_listing("") == ([], False)
    with pytest.raises(host.MemoryUnavailable):
        host.memory_engine.get_item("x")
    assert host.memory_engine.TYPES and host.memory_engine.MAX_TEXT_CHARS == 2000
    notes.write_note("", "Notes/Libre.md", "una nota libre")
    report = vault.sync("")
    assert not report.get("errors")
    assert notes.read_note("", "Notes/Libre.md")["content"]


def test_without_projects_the_galaxy_still_answers(_isolated_brain):
    from mopple_hoard.brain import galaxy
    entities.upsert_entity("", "Ada Lovelace", type="person")
    out = galaxy.build("")
    assert isinstance(out, dict)


def test_settings_defaults_patch_and_refusals(_isolated_brain):
    assert host.get_setting("brain_enabled") is True
    assert host.get_setting("brain_vault_delete_guard_ratio", 0.3) == 0.3
    host.update_settings({"brain_wiki_summaries": False})
    assert host.get_setting("brain_wiki_summaries", True) is False
    assert os.path.isfile(os.path.join(str(_isolated_brain), "brain-settings.json"))
    host.reset_settings_cache()
    assert host.get_setting("brain_wiki_summaries", True) is False
    with pytest.raises(host.SettingsError):
        host.update_settings({"not_a_setting": 1})
    with pytest.raises(host.SettingsError):
        host.update_settings({"brain_enabled": "yes"})


def test_no_model_without_hoard_link_or_injection(monkeypatch):
    monkeypatch.setattr(host, "_link_available", lambda: False)
    assert host.resolve_endpoint("utility") == (None, None, {})


def test_injected_model_answers_through_the_engine_call_shape():
    seen = {}

    async def fake(messages, **kw):
        seen.update(kw, messages=messages)
        return "respuesta"

    host.set_llm(fake)
    url, model, headers = host.resolve_endpoint("brain_ask")
    assert url == host.LINK_URL and model == "auto" and headers == {}
    out = asyncio.run(host.llm_call_async(url=url, model=model, messages=[{"role": "user", "content": "hola"}],
                                          temperature=0.0, max_tokens=50))
    assert out == "respuesta" and seen["messages"][0]["content"] == "hola" and seen["max_tokens"] == 50


def test_routes_follow_the_data_dir_the_app_was_created_with(tmp_path):
    from mopple_hoard.brain import routes

    other = tmp_path / "other-instance"
    other.mkdir()
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=other)
    app.include_router(routes.router)
    client = TestClient(app)
    status = client.get("/api/brain/status").json()
    assert status["vault_dir"].startswith(str(other))
    assert client.put("/api/brain/note", json={"path": "Notes/A.md", "content": "a"}).status_code == 200
    assert os.path.isfile(os.path.join(str(other), "brain.db"))


def test_mcp_owner_is_the_local_owner(monkeypatch):
    pytest.importorskip("mcp")
    from mopple_hoard.brain import mcp_server
    monkeypatch.delenv("MOPPLE_BRAIN_OWNER", raising=False)
    assert mcp_server._configured_owner() == ""
    monkeypatch.setenv("MOPPLE_BRAIN_OWNER", "luis")
    assert mcp_server._configured_owner() == "luis"
    monkeypatch.setattr(mcp_server, "_configured_owner", lambda: None)
    out = asyncio.run(mcp_server.call_tool("brain_write_note", {"path": "Notes/X.md", "content": "x"}))
    assert "refused" in out[0].text
