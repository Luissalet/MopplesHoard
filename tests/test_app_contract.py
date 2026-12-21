"""The app assembles feature routers and exposes one family agent catalogue."""

from types import SimpleNamespace

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from pydantic import BaseModel

from mopple_hoard import app as app_module


class ProbeInput(BaseModel):
    word: str


def test_health_router_loading_and_agent_contract(tmp_path, monkeypatch):
    store = APIRouter(prefix="/api/store")

    @store.get("/probe")
    def store_probe():
        return {"available": True}

    def install_tools(app, *, data_dir):
        assert data_dir == tmp_path

        @app.post("/api/agent/mopple_probe")
        def mopple_probe(args: ProbeInput):
            """Repeat a test word / Repetir una palabra de prueba."""
            return {"word": args.word}

    def import_feature(module_name):
        if module_name == "mopple_hoard.store.routes":
            return SimpleNamespace(router=store)
        if module_name == "mopple_hoard.embed":
            return SimpleNamespace()
        if module_name == "mopple_hoard.tools":
            return SimpleNamespace(install_agent_routes=install_tools)
        raise ModuleNotFoundError(name=module_name)

    monkeypatch.setattr(app_module, "import_module", import_feature)
    monkeypatch.setenv("HOARD_EVENTS", "0")
    with TestClient(app_module.create_app(tmp_path)) as client:
        health = client.get("/api/health").json()
        assert health["service"] == "mopple-hoard"
        assert health["hoard_link"]["app"] == "mopple"
        assert health["hoard_link"]["family"]
        assert health["modules"] == {
            "store": True, "brain": False, "embed": True, "tools": True, "catalog": False,
            "skillbank": False, "ontology": False, "known": False,
        }
        assert client.get("/api/store/probe").json() == {"available": True}
        assert client.get("/api/brain/probe").status_code == 404

        catalogue = client.get("/api/agent/tools").json()
        assert catalogue["app"] == "mopple"
        assert catalogue["contract"] == "shared"
        tools = {entry["name"]: entry for entry in catalogue["tools"] if not entry["name"].startswith("proposal_")}
        assert set(tools) == {"mopple_probe", "mopple_status"}
        assert tools["mopple_probe"]["inputSchema"]["required"] == ["word"]
        assert tools["mopple_status"]["annotations"]["readOnlyHint"] is True

        token = (tmp_path / "mcp-token").read_text(encoding="utf-8").strip()
        headers = {"Authorization": f"Bearer {token}"}
        body = {"name": "mopple_probe", "arguments": {"word": "isolated"}}
        assert client.post("/api/agent/call", json=body).status_code == 401
        assert client.post("/api/agent/mopple_probe", json=body["arguments"]).status_code == 401
        assert client.post("/api/agent/call", json=body, headers=headers).json() == {"word": "isolated"}
        assert client.post("/api/agent/call", json={"name": "mopple_probe"}, headers=headers).status_code == 400
        assert client.post("/api/agent/call", json={"name": "mopple_unknown"}, headers=headers).status_code == 404


def test_missing_dependency_in_a_present_router_is_reported(tmp_path, monkeypatch):
    def broken_import(module_name):
        raise ModuleNotFoundError("missing_dependency", name="a_missing_dependency")

    monkeypatch.setattr(app_module, "import_module", broken_import)
    with pytest.raises(ModuleNotFoundError, match="missing_dependency") as failure:
        app_module.create_app(tmp_path)
    assert failure.value.name == "a_missing_dependency"


def test_built_static_files_and_api_404(tmp_path, monkeypatch):
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<h1>Mopple test UI</h1>", encoding="utf-8")
    (static / "style.css").write_text("body { color: black; }", encoding="utf-8")
    monkeypatch.setattr(app_module, "STATIC_DIR", static)
    with TestClient(app_module.create_app(tmp_path / "profile")) as client:
        assert client.get("/").text.startswith("<h1>Mopple test UI</h1>")
        assert client.get("/library").text.startswith("<h1>Mopple test UI</h1>")
        assert client.get("/style.css").headers["content-type"].startswith("text/css")
        assert client.get("/assets/missing.js").status_code == 404
        assert client.get("/api/missing").status_code == 404


def test_agent_tokens_stay_bound_to_each_app_instance(tmp_path, monkeypatch):
    monkeypatch.setenv("HOARD_EVENTS", "0")
    profiles = [tmp_path / "first", tmp_path / "second"]
    apps = [app_module.create_app(profile) for profile in profiles]
    tokens = [(profile / "mcp-token").read_text(encoding="utf-8").strip() for profile in profiles]
    assert tokens[0] != tokens[1]
    body = {"name": "mopple_status", "arguments": {}}

    for index, app in enumerate(apps):
        with TestClient(app) as client:
            assert client.get("/api/agent/tools").status_code == 200
            for path, payload in (("call", body), ("mopple_status", {})):
                url = "/api/agent/" + path
                assert client.post(url, json=payload).status_code == 401
                for candidate, token in enumerate(tokens):
                    response = client.post(url, json=payload, headers={"Authorization": f"Bearer {token}"})
                    assert response.status_code == (200 if candidate == index else 401)
