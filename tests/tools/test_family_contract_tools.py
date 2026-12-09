"""The tools the family's knowledge contract names beyond reading and writing: hide, show again, declare a catalog."""
import sqlite3
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mopple_hoard.hoard_link.service_contracts import SERVICE_TOOLS
from mopple_hoard.tools import TOOLS, install_agent_routes
from mopple_hoard.tools import _operations as op
from mopple_hoard.tools._caller import CallerMiddleware, caller

NOTE = "hoard://kafka/note/one"


@pytest.fixture
def client(tmp_path, monkeypatch):
    store = pytest.importorskip("mopple_hoard.store")
    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    app = FastAPI()
    install_agent_routes(app, data_dir=tmp_path / "mopple", store=store.open_store(tmp_path / "mopple"))
    app.add_middleware(CallerMiddleware)

    @app.post("/api/agent/call")
    async def call(body: dict):
        route = next(r for r in app.routes if r.path == "/api/agent/" + body["name"])
        model = route.endpoint.__annotations__["args"]
        return await route.endpoint(model.model_validate(body.get("arguments") or {}))

    return TestClient(app)


def _call(client, name, **args):
    response = client.post(f"/api/agent/mopple_{name}", json=args)
    assert response.status_code == 200, response.text
    return response.json()


def test_every_tool_of_the_knowledge_contract_exists():
    assert set(SERVICE_TOOLS["know"]) <= {name for name, *_ in TOOLS}


def test_a_silenced_item_leaves_recall_and_comes_back(client):
    _call(client, "remember", item={"uri": NOTE, "kind": "note", "title": "Recibo de la luz", "text": "Factura de lavanda."})
    assert [h["uri"] for h in _call(client, "recall", query="lavanda")["hits"]] == [NOTE]
    hidden = _call(client, "silence", uri=NOTE, idempotency_key="hide-1")
    assert hidden["ok"] and hidden["item"]["uri"] == NOTE
    assert _call(client, "recall", query="lavanda")["hits"] == []
    assert _call(client, "restore", uri=NOTE)["ok"]
    assert [h["uri"] for h in _call(client, "recall", query="lavanda")["hits"]] == [NOTE]
    assert _call(client, "silence", uri="hoard://kafka/note/none")["kind"] == "not_found"



WORK = {"sphere": "work", "project": "taxes"}
OTHER = "hoard://ledger/note/two"


def _hub(client, name, caller=None, **args):
    """A call as the hub forwards it: the hub names the calling app from the token it called with."""
    body = {"name": f"mopple_{name}", "arguments": args}
    if caller is not None:
        body["caller"] = caller
    response = client.post("/api/agent/call", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _hits(client, scope=None):
    return [h["uri"] for h in _call(client, "recall", query="lavanda", **({"scope": scope} if scope else {}))["hits"]]


def test_an_app_silences_and_restores_its_own_item_in_its_scope_without_naming_it(client):
    _call(client, "remember", item={"uri": NOTE, "kind": "note", "title": "Recibo", "text": "Factura de lavanda.",
                                    "scope": WORK})
    assert _hits(client, WORK) == [NOTE]
    hidden = _hub(client, "silence", caller="Kafka", uri=NOTE, idempotency_key="own-1")
    assert hidden["ok"] and hidden["item"]["silenced_at"] and hidden["item"]["scope"]["project"] == "taxes"
    assert _hits(client, WORK) == []
    assert _hub(client, "silence", caller="kafka", uri=NOTE, idempotency_key="own-1") == hidden  # same key, answer
    assert _hub(client, "silence", caller="kafka", uri=NOTE)["ok"]                                 # already hidden
    shown = _hub(client, "restore", caller="kafka", uri=NOTE, idempotency_key="own-2")
    assert shown["ok"] and shown["item"]["silenced_at"] is None
    assert _hits(client, WORK) == [NOTE]
    assert _hub(client, "restore", caller="kafka", uri=NOTE, idempotency_key="own-2") == shown


def test_a_scope_given_is_still_the_one_that_counts(client):
    _call(client, "remember", item={"uri": NOTE, "kind": "note", "title": "Recibo", "text": "Factura de lavanda.",
                                    "scope": WORK})
    assert _call(client, "silence", uri=NOTE, scope=WORK)["ok"]                    # no caller, the right scope
    assert _hits(client, WORK) == []
    assert _hub(client, "restore", caller="kafka", uri=NOTE, scope={"sphere": "personal"})["kind"] == "not_found"
    assert _hits(client, WORK) == []
    assert _hub(client, "restore", caller="kafka", uri=NOTE, scope=WORK)["ok"]
    assert _hits(client, WORK) == [NOTE]


def test_without_a_scope_an_item_of_another_app_or_an_unnamed_caller_is_refused_as_today(client):
    _call(client, "remember", item={"uri": OTHER, "kind": "note", "title": "Recibo", "text": "Factura de lavanda.",
                                    "scope": WORK})
    _call(client, "remember", item={"uri": NOTE, "kind": "note", "title": "Recibo", "text": "Factura de lavanda.",
                                    "scope": WORK})
    missing = _hub(client, "silence", caller="kafka", uri="hoard://ledger/note/none")
    foreign = _hub(client, "silence", caller="kafka", uri=OTHER)
    assert foreign == missing and foreign["kind"] == "not_found"               # nothing says it exists elsewhere
    assert _hub(client, "silence", caller="kafka", uri=OTHER, by_app="ledger") == missing   # by_app is not the caller
    assert _call(client, "silence", uri=NOTE)["kind"] == "not_found"            # no caller: the default scope, as today
    assert _hub(client, "silence", uri=NOTE)["kind"] == "not_found"
    assert _hub(client, "silence", caller="", uri=NOTE)["kind"] == "not_found"
    assert _hub(client, "silence", caller="hub", uri=NOTE)["kind"] == "not_found"
    assert sorted(_hits(client, WORK)) == sorted([NOTE, OTHER])
    assert caller.get() == ""


def test_the_store_takes_the_owner_only_when_no_scope_is_given(tmp_path, monkeypatch):
    store = pytest.importorskip("mopple_hoard.store")
    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    found = store.open_store(tmp_path / "store")
    found.put_item(NOTE, "note", "Recibo", "Factura de lavanda.", scope=WORK)
    assert found.silence(NOTE) is None
    assert found.silence(NOTE, owner_app="ledger") is None
    assert found.silence(NOTE, scope={"sphere": "personal"}, owner_app="kafka") is None
    assert found.silence(NOTE, owner_app="Kafka")["silenced_at"]
    assert found.get_item(NOTE, scope=WORK) is None
    assert found.restore(NOTE, owner_app="kafka")["silenced_at"] is None
    assert found.get_item(NOTE, scope=WORK)["uri"] == NOTE


def _database(folder):
    folder.mkdir(parents=True)
    with closing(sqlite3.connect(folder / "papers.db")) as conn, conn:
        conn.execute("CREATE TABLE papers(id INTEGER PRIMARY KEY, title TEXT, secret TEXT)")
        conn.executemany("INSERT INTO papers(title, secret) VALUES (?, ?)", [("Contrato", "x"), ("Recibo", "y")])
    return {"engine": "sqlite", "path": "{DATA_DIR}/papers.db", "tables": ["papers"], "hidden_columns": ["papers.secret"]}


def test_an_app_declares_its_tables_and_the_catalog_lists_them(client, tmp_path, monkeypatch):
    declaration = _database(tmp_path / "kafka-data")
    asked = []
    monkeypatch.setattr(op, "_family_data_dir", lambda app: asked.append(app) or str(tmp_path / "kafka-data"))
    through_hub = client.post("/api/agent/call", json={"name": "mopple_declare", "caller": "Kafka",
                                                       "arguments": {"catalog": {"writes": [], "catalog": declaration}}}).json()
    assert through_hub["ok"] and through_hub["app"] == "kafka" and asked == ["kafka"]
    assert through_hub["source"]["source_id"] == "kafka"
    assert through_hub["source"]["tables"] == [{"name": "papers", "kind": "table", "columns": 2, "sample_rows": 2}]
    assert [s["source_id"] for s in _call(client, "catalog")["sources"]] == ["kafka"]
    assert caller.get() == ""                                                    # the name does not outlive the call
    direct = _call(client, "declare", catalog=declaration, app="ledger", data_dir=str(tmp_path / "kafka-data"))
    assert direct["source"]["source_id"] == "ledger" and asked == ["kafka"]
    assert _call(client, "declare", catalog=declaration)["kind"] == "invalid_arguments"   # nobody says which app
    only_writes = _call(client, "declare", catalog={"writes": ["note"], "events": []}, app="voice")
    assert only_writes == {"ok": True, "app": "voice", "source": None, "writes": ["note"], "events": []}
    missing = _call(client, "declare", catalog={**declaration, "path": "{DATA_DIR}/none.db"}, app="kafka",
                    data_dir=str(tmp_path / "kafka-data"))
    assert missing["ok"] is False
