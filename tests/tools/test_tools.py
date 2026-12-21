import importlib
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from mopple_hoard.tools import install_agent_routes
from mopple_hoard.tools import _operations as op

PERSON = "hoard://mopple/entity/fixture"
MEMORY = "hoard://mopple/memory/fixture"
DOCUMENT = "hoard://mopple/document/fixture"
WORK = {"sphere": "work", "project": "test"}
PLAN_NAMES = """
    recall scopes recent get ask remember fact relate around where recommend feedback silence restore delete declare entity timeline note_read
    note_write ingest shelf review ratify catalog term query ontology gaps
    skills_recommend skills_search skill_read skill_feedback skills_tags skill_save skill_curate
    skills_sources skills_gaps skills_grow skill_export skills_review
    skills_for_app skill_assign sources_refresh library_search
    link_revision derivatives revision_impact impact mark_updated ref_status record_procedure_example procedure_examples
    related reference_projects send_reference saved_searches reading_lists send_reading_list preview
    known note settle keep entity_save
""".split()
FAMILY_NAMES = {"family_delivery_get"}


def _app(data_dir, store=None):
    app = FastAPI()
    install_agent_routes(app, data_dir=data_dir, store=store)
    return app


def _call(client, name, /, **args):
    response = client.post(f"/api/agent/mopple_{name}", json=args)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def store_client(tmp_path, monkeypatch):
    store = importlib.import_module("mopple_hoard.store")
    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    return TestClient(_app(tmp_path, store.open_store(tmp_path)))


def test_remember_recall_and_where(store_client):
    item = {
        "uri": MEMORY, "kind": "memory", "title": "Bilingual note",
        "text": "The fixture mentions azucena.", "scope": WORK,
        "source": {"id": "test-source"}, "by_app": "mopple",
    }
    write = _call(store_client, "remember", item=item, idempotency_key="remember-1")
    assert write["item"]["uri"] == MEMORY
    assert _call(store_client, "remember", item=item, idempotency_key="remember-1") == write
    assert _call(store_client, "recall", query="azucena")["hits"] == []
    found = _call(store_client, "recall", query="azucena", scope=WORK)
    assert [hit["uri"] for hit in found["hits"]] == [MEMORY]
    assert found["hits"][0]["source"] == {"id": "test-source"}
    assert found["vector_status"]
    assert _call(store_client, "where", thing=MEMORY)["kind"] == "not_found"
    location = _call(store_client, "where", thing=MEMORY, scope=WORK)
    assert location == {
        "ok": True, "uri": MEMORY, "app": "mopple", "kind": "memory",
        "record": "fixture", "title": "Bilingual note", "source": {"id": "test-source"},
        "by_app": "mopple",
    }


def test_relate_and_around(store_client):
    _call(store_client, "remember", uri=MEMORY, kind="memory", title="Fixture")
    _call(store_client, "remember", uri=PERSON, kind="entity", title="Sample person")
    link = _call(store_client, "relate", a=PERSON, b=MEMORY, rel="mentions", label="fixture")
    assert link["edge"]["from_uri"] == PERSON
    graph = _call(store_client, "around", uri=PERSON)
    assert {node["uri"] for node in graph["nodes"]} == {PERSON, MEMORY}
    assert [edge["rel"] for edge in graph["edges"]] == ["mentions"]


def test_fact_entity_and_ratify(store_client):
    _call(store_client, "remember", uri=PERSON, kind="entity", title="Sample person", valid_from="2024-01-01")
    evidence = {"uri": MEMORY, "locator": "section-1"}
    payload = {
        "entity_uri": PERSON, "attribute": "color", "value": "orange",
        "valid_from": "2025-01-03", "evidence": evidence,
    }
    fact = _call(store_client, "fact", **payload)
    assert fact["fact"]["state"] == "proposed"
    assert _call(store_client, "review", entity_uri=PERSON)["proposed"][0]["value"] == "orange"
    before = _call(store_client, "entity", name_or_uri=PERSON, as_of="2025-01-01")
    assert before["facts"] == []
    ratified = _call(store_client, "ratify", **payload)
    assert ratified["fact"]["state"] == "ratified"
    profile = _call(store_client, "entity", name_or_uri=PERSON, as_of="2025-01-04")
    assert profile["entity"]["title"] == "Sample person"
    assert [
        (value["attribute"], value["value"], value["state"], value["evidence"])
        for value in profile["facts"]
    ] == [("color", "orange", "ratified", evidence)]


def test_ingest_indexes_chunks_and_citations(store_client, tmp_path):
    nonexistent = tmp_path / "source.pdf"
    indexed = _call(
        store_client, "ingest", path_or_url=str(nonexistent), uri=DOCUMENT,
        title="Papel", chunks=[{"locator": "page-2", "text": "The orchid blooms at dusk."}],
    )
    assert indexed["document"]["chunk_count"] == 1
    assert indexed["document"]["origin"] == str(nonexistent)
    hits = _call(store_client, "recall", query="orchid", kinds=["document"])["hits"]
    assert [(hit["uri"], hit["locator"]) for hit in hits] == [(DOCUMENT, "page-2")]
    assert not nonexistent.exists()


def test_catalogue_contains_plan_tools_and_embed_tools(tmp_path):
    app = _app(tmp_path)
    paths = app.openapi()["paths"]
    expected = {f"mopple_{name}" for name in PLAN_NAMES} | {"embed_status", "embed_query", "embed_texts"} | FAMILY_NAMES
    assert set(paths) == {f"/api/agent/{name}" for name in expected}
    for path in paths.values():
        description = path["post"]["description"].splitlines()[0]
        english, spanish = description.split(" / ")
        assert len(description) <= 110
        assert english and spanish
        assert path["post"]["requestBody"]["content"]["application/json"]["schema"]


@pytest.mark.parametrize(
    "name,args,message",
    [
        ("ingest", {"path_or_url": "https://example.invalid/test"}, "extraction"),
        ("shelf", {}, "shelf"),
        ("gaps", {}, "gap"),
        ("where", {"thing": "Some item"}, "resolver"),
    ],
)
def test_unbuilt_capabilities_have_specific_failures(tmp_path, name, args, message):
    result = _call(TestClient(_app(tmp_path)), name, **args)
    assert result["ok"] is False
    assert result["kind"] == "not_available"
    assert message in result["error"]


@pytest.mark.parametrize(
    "name,args",
    [
        ("ask", {"question": "What connects these notes?"}),
        ("entity", {"name_or_uri": "Sample person"}),
        ("timeline", {"name_or_uri": "Sample person"}),
        ("note_read", {"path": "Notes/fixture.md"}),
        ("note_write", {"path": "Notes/fixture.md", "content": "fixture"}),
        ("review", {}),
        ("catalog", {}),
        ("recommend", {"context": {"need": "review a change"}}),
        ("skills_recommend", {"need": "review a change"}),
        ("skills_gaps", {}),
    ],
)
def test_optional_components_can_be_absent(tmp_path, monkeypatch, name, args):
    def missing(module):
        raise ModuleNotFoundError(name=module)

    monkeypatch.setattr(op, "import_module", missing)
    result = _call(TestClient(_app(tmp_path)), name, **args)
    assert result["ok"] is False
    assert result["kind"] == "not_available"
    assert result["error"]
    assert list(tmp_path.iterdir()) == []


def test_agent_embedding_error_retains_model_and_dimension(tmp_path, monkeypatch):
    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    monkeypatch.delenv("MOPPLE_EMBED_MODEL", raising=False)
    client = TestClient(_app(tmp_path))
    for name, args in (
        ("embed_status", {}), ("embed_texts", {"texts": ["fixture"]}), ("embed_query", {"text": "fixture"}),
    ):
        result = client.post(f"/api/agent/{name}", json=args).json()
        assert result["ok"] is False
        assert result["kind"] == "not_available"
        assert result["model"] == "" and result["dim"] == 0


def test_family_discovers_and_calls_same_tool_routes(tmp_path, monkeypatch):
    family = importlib.import_module("mopple_hoard.hoard_link.family")
    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    monkeypatch.setenv("HOARD_EVENTS", "0")
    app = _app(tmp_path)
    family.install_fastapi(app, "mopple", str(tmp_path), protect_tool_routes=True)
    client = TestClient(app)
    catalogue = client.get("/api/agent/tools").json()
    assert {tool["name"] for tool in catalogue["tools"]} == {
        f"mopple_{name}" for name in PLAN_NAMES
    } | {"embed_status", "embed_texts", "embed_query"} | FAMILY_NAMES
    endpoint = next(tool for tool in catalogue["tools"] if tool["name"] == "mopple_recall")
    assert endpoint["inputSchema"]["required"] == ["query"]
    assert "Buscar" in endpoint["description"]
    body = {"name": "embed_status", "arguments": {}}
    assert client.post("/api/agent/call", json=body).status_code == 401
    token = (tmp_path / "mcp-token").read_text().strip()
    call = client.post("/api/agent/call", json=body, headers={"Authorization": f"Bearer {token}"})
    assert call.status_code == 200
    assert call.json()["kind"] == "not_available"


def test_reading_list_exports_current_note_with_its_recorded_locator(store_client):
    def remember(revision, text):
        _call(store_client, "remember", item={"uri": MEMORY, "kind": "memory", "title": "Beacons",
                                             "meta": {"locator": "chapter:3", "revision": revision}, "text": text})

    remember("r1", "On the coast")
    saved = _call(store_client, "reading_lists", action="add", name="Beacons", entry={"uri": MEMORY})["list"]
    result = _call(store_client, "reading_lists", action="evidence", id=saved["id"])
    assert result["ok"] and not result["skipped"]
    source, = result["pack"]["sources"]
    claim, = result["pack"]["claims"]
    assert source["revision"] == "r1" and claim["locator"] == "chapter:3" and claim["quote"] == "On the coast"
    remember("r2", "On the pier")
    current = _call(store_client, "reading_lists", action="evidence", id=saved["id"])["pack"]
    assert current["sources"][0]["id"] != source["id"] and current["claims"][0]["quote"] == "On the pier"
