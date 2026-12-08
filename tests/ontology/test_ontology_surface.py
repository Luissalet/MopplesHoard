"""The ontology through the agent tools and over HTTP."""
import sqlite3
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mopple_hoard.ontology import routes
from mopple_hoard.tools import install_agent_routes
from mopple_hoard.tools import _operations as op


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MOPPLE_EMBED_LOCAL", "0")
    monkeypatch.setenv("MOPPLE_FAMILY_EMBED", "0")
    folder = tmp_path / "shop"
    folder.mkdir()
    with closing(sqlite3.connect(folder / "shop.db")) as conn, conn:
        conn.executescript("CREATE TABLE orders(id INTEGER PRIMARY KEY, total REAL, status TEXT);"
                           "INSERT INTO orders(total, status) VALUES (5, 'open'), (7, 'sent');")
    app = FastAPI()
    app.state.settings = type("S", (), {"data_dir": tmp_path / "mopple"})()
    install_agent_routes(app, data_dir=tmp_path / "mopple")
    app.include_router(routes.router)
    monkeypatch.setattr(op, "_family_chat", lambda: (lambda *a, **k: {"ok": False, "error": "no_model"}))
    monkeypatch.setattr(routes, "_chat", lambda: (lambda *a, **k: {"ok": False, "error": "no_model"}))
    test = TestClient(app)
    declared = test.post("/api/agent/mopple_declare", json={"app": "shop", "data_dir": str(folder), "catalog": {
        "engine": "sqlite", "path": "{DATA_DIR}/shop.db", "tables": ["orders"]}}).json()
    assert declared["ok"], declared
    return test


def _tool(client, name, **args):
    response = client.post(f"/api/agent/mopple_{name}", json=args)
    assert response.status_code == 200, response.text
    return response.json()


def test_an_agent_compiles_finds_a_term_and_asks_with_its_own_sql(client):
    assert _tool(client, "term", term="orders")["kind"] == "not_found"
    assert _tool(client, "ontology", action="compile", describe=False)["new_terms"] >= 1
    assert _tool(client, "ontology")["terms"] >= 1
    found = _tool(client, "term", term="orders")
    assert found["terms"][0]["tables"][0]["sql_name"] == 'shop."orders"'
    needs = _tool(client, "query", question="how much in open orders")
    assert needs["kind"] == "needs_sql" and needs["retrieved"]["tables"][0]["sql_name"] == 'shop."orders"'
    got = _tool(client, "query", question="how much in open orders", sql="SELECT SUM(total) FROM shop.\"orders\" WHERE status = 'open'")
    assert got["ok"] and got["rows"] == [[5.0]]
    refused = _tool(client, "query", question="x", sql="DELETE FROM shop.\"orders\"")
    assert refused["kind"] == "invalid_sql" and "retrieved" in refused
    statement = _tool(client, "ontology", action="sql")["sql"][0]
    assert _tool(client, "ontology", action="review", what="sql", id=statement["id"], state="ratified")["state"] == "ratified"
    assert _tool(client, "term", term="orders")["sql"][0]["state"] == "ratified"
    assert _tool(client, "ontology", action="review", what="term", id="nope", state="ratified")["kind"] == "not_found"
    assert _tool(client, "ontology", action="review")["kind"] == "invalid_arguments"


def test_the_same_over_http(client):
    assert client.post("/api/ontology/compile?describe=false").json()["sources"] == 1
    assert client.get("/api/ontology/stats").json()["terms"] >= 1
    assert client.get("/api/ontology/terms").json()["terms"][0]["id"]
    assert client.get("/api/ontology/terms", params={"q": "order"}).json()["terms"][0]["id"] == "entity:order"
    assert client.get("/api/ontology/retrieve", params={"q": "orders"}).json()["tables"]
    ran = client.post("/api/ontology/ask", json={"sql": 'SELECT COUNT(*) FROM shop."orders"', "question": "how many"}).json()
    assert ran["rows"] == [[2]]
    assert client.post("/api/ontology/ask", json={"sql": "DROP TABLE x"}).status_code == 422
    assert client.post("/api/ontology/ask", json={"question": "orders"}).json()["kind"] == "no_model"
    assert client.post("/api/ontology/review", json={"what": "term", "id": "entity:order", "state": "ratified", "name_es": "pedido"}).json()["state"] == "ratified"
    assert client.get("/api/ontology/term", params={"q": "pedido"}).json()["terms"][0]["name_es"] == "pedido"
    assert client.post("/api/ontology/review", json={"what": "term", "id": "x", "state": "ratified"}).status_code == 404
    assert client.get("/api/ontology/joins").json() == {"joins": []}
    assert len(client.get("/api/ontology/sql").json()["sql"]) == 1


def test_declarations_in_the_apps_manifests_reach_the_catalog(tmp_path, monkeypatch):
    import json as _json

    from mopple_hoard.ontology import _family, open_ontology

    shop, other, away = tmp_path / "shop", tmp_path / "other", tmp_path / "away"
    for folder in (shop, other, away):
        (folder / "data").mkdir(parents=True)
    with closing(sqlite3.connect(shop / "data" / "shop.db")) as conn, conn:
        conn.executescript("CREATE TABLE orders(id INTEGER PRIMARY KEY, total REAL); INSERT INTO orders(total) VALUES (5);")
    block = {"writes": [], "events": [], "catalog": {"engine": "sqlite", "path": "{DATA_DIR}/shop.db", "tables": ["orders"]}}
    (shop / "faustus-plugin.json").write_text(_json.dumps({"id": "shop", "x-knowledge": block}), encoding="utf-8")
    (other / "faustus-plugin.json").write_text(_json.dumps({"id": "other", "x-knowledge": {"writes": ["note"]}}), encoding="utf-8")
    (away / "faustus-plugin.json").write_text(_json.dumps({"id": "away", "x-knowledge": block}), encoding="utf-8")
    folders = {"shop": shop, "other": other, "away": away, "bare": tmp_path / "nowhere"}

    def call(app, tool, arguments):
        assert app == "hoardhub"
        if tool == "hub_list_apps":
            return {"ok": True, "result": {"apps": [{"id": i} for i in (*folders, "mopple")]}}
        folder = folders[arguments["app"]]
        return {"ok": True, "result": {"folder": str(folder), "data_dir": str(folder / "data")}}

    assert [d["app"] for d in _family.declared_apps(call=call)] == ["shop", "away"]
    ontology = open_ontology(tmp_path / "mopple")
    report = _family.sync_catalogs(ontology, call=call)
    assert report["declared"] == 2 and report["catalogued"] == ["shop"] and "away" in report["missing"]
    assert report["compiled"]["terms"] >= 1 and ontology.term("orders")["terms"][0]["id"] == "entity:order"

    def closed(*_):
        raise OSError("refused")
    assert _family.sync_catalogs(ontology, call=closed) == {"declared": 0, "catalogued": [], "missing": {}, "compiled": None}
