"""family_delivery_get: a resumed errand asks Mopple whether a revision link or a procedure example with its request_id
was already written, and gets the same answer back instead of a second write."""

import importlib
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from mopple_hoard.tools import install_agent_routes

SCOPE = {"sphere": "work", "project": "prueba"}
SOURCE = {"uri": "hoard://demo/table/prueba", "revision": "r1", "locator": "row:3"}
RESULT = {"uri": "hoard://demo/chart/prueba", "revision": "r5"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    store = importlib.import_module("mopple_hoard.store")
    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    app = FastAPI()
    install_agent_routes(app, data_dir=tmp_path, store=store.open_store(tmp_path))
    return TestClient(app)


def post(client, name, **args):
    response = client.post(f"/api/agent/{name}", json=args)
    assert response.status_code == 200, response.text
    return response.json()


def test_unknown_request_is_missing(client):
    assert post(client, "family_delivery_get", request_id="prueba-nada") == {
        "v": 1, "request_id": "prueba-nada", "status": "missing"}


def test_revision_link_receipt_gives_the_same_answer(client):
    sent = post(client, "mopple_link_revision", request_id="prueba-flow.link", scope=SCOPE, source=SOURCE,
                result=RESULT, relation="cites")
    got = post(client, "family_delivery_get", request_id="prueba-flow.link")
    assert got["status"] == "done" and got["request_id"] == "prueba-flow.link"
    assert got["result"] == sent


def test_procedure_example_receipt_gives_the_same_answer(client):
    sent = post(client, "mopple_record_procedure_example", request_id="prueba-flow.example", scope=SCOPE,
                goal="prueba", result_kind="chart", procedure={"uri": "hoard://demo/skill/prueba", "revision": "2"},
                run={"uri": "hoard://demo/run/prueba", "revision": "1"}, output=RESULT,
                checks=[{"key": "k", "field": "/x", "op": "gte", "expected": 1, "passed": True}])
    got = post(client, "family_delivery_get", request_id="prueba-flow.example")
    assert got["status"] == "done"
    assert got["result"] == sent
