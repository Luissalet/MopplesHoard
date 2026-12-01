import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from mopple_hoard.catalog import validate_x_knowledge
from mopple_hoard.catalog.routes import router


def test_validate_x_knowledge_from_full_manifest(tmp_path):
    catalog = {
        "engine": "sqlite", "path": "{DATA_DIR}/links.db", "tables": ["links"],
        "hidden_columns": ["sessions.cookies"],
    }
    block = {"writes": ["link", "digest"], "catalog": catalog, "events": ["links.saved", "links.watch.new"]}
    assert validate_x_knowledge({"id": "test", "x-knowledge": block}) == block
    assert validate_x_knowledge({"x-knowledge": {"events": ["only.event"]}}) == {
        "writes": [], "events": ["only.event"],
    }
    assert validate_x_knowledge({"id": "test"}) is None
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("block", [
    None, [], {"writes": [""]}, {"events": "a.b"}, {"catalog": None}, {"unexpected": True},
    {"catalog": {"engine": "postgres", "path": "x", "tables": ["a"]}},
    {"catalog": {"engine": "sqlite", "path": "{ROOT}/x", "tables": ["a"]}},
    {"catalog": {"engine": "sqlite", "path": "x", "tables": []}},
    {"catalog": {"engine": "sqlite", "path": "x", "tables": ["a", "A"]}},
    {"catalog": {"engine": "duckdb", "path": "x", "tables": ["a"], "hidden_columns": ["missingdot"]}},
])
def test_invalid_manifest_is_rejected(block):
    with pytest.raises(ValidationError):
        validate_x_knowledge({"x-knowledge": block})


def test_catalog_http_entry_points(tmp_path):
    database = tmp_path / "source.sqlite"
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("CREATE TABLE fixture (id INTEGER PRIMARY KEY, category TEXT)")
        connection.execute("INSERT INTO fixture VALUES (4, 'sample')")
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path / "mopple")
    app.include_router(router)
    with TestClient(app) as client:
        assert client.get("/api/catalog/sources").json() == {"sources": []}
        assert client.get("/api/catalog/sources/fixture").status_code == 404
        declaration = {"engine": "sqlite", "path": "{DATA_DIR}/source.sqlite", "tables": ["fixture"]}
        body = {"source_id": "fixture", "catalog": declaration, "source_data_dir": str(tmp_path)}
        validation = client.post("/api/catalog/validate-manifest", json={"x-knowledge": {"catalog": declaration}})
        assert validation.status_code == 200
        assert validation.json()["x-knowledge"]["catalog"]["hidden_columns"] == []
        bad_manifest = client.post("/api/catalog/validate-manifest", json={"x-knowledge": {"writes": 4}})
        assert bad_manifest.status_code == 422
        assert bad_manifest.json()["detail"][0]["loc"] == ["writes"]
        response = client.post("/api/catalog/sources", json=body)
        assert response.status_code == 200, response.text
        profile = response.json()
        assert profile["tables"][0]["columns"][1]["distinct_values"] == ["sample"]
        assert client.get("/api/catalog/sources").json()["sources"][0]["source_id"] == "fixture"
        assert client.get("/api/catalog/sources/fixture").json() == profile
        bad_registration = client.post("/api/catalog/sources", json=dict(body, source_data_dir=None))
        assert bad_registration.status_code == 422
        assert "absolute source_data_dir" in bad_registration.json()["detail"]
        assert client.get("/api/catalog/sources/fixture").json() == profile
