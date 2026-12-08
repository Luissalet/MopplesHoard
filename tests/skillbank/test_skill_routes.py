from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mopple_hoard.skillbank import routes

from tests.skill_fixtures import make_library


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path / "data")
    app.include_router(routes.router)
    return TestClient(app)


def test_screen_flow_over_http(client, tmp_path):
    library = make_library(tmp_path / "library")
    listed = client.get("/api/skillbank/sources").json()
    assert listed["sources"] == [] and any(s["kind"] == "github" for s in listed["suggested"])
    added = client.post("/api/skillbank/sources", json={
        "kind": "folder", "location": str(library), "label": "Own", "license": "own", "state": "shelved"}).json()
    assert added["scan"]["added"] == 2 and added["source"]["skills"] == 2

    page = client.get("/api/skillbank/skills", params={"tags": ["review"]}).json()
    assert [i["slug"] for i in page["items"]] == ["code-review-checklist"]
    assert client.get("/api/skillbank/skills", params={"q": "imprimir figura"}).json()["items"][0]["slug"] == "figure-print-and-slice"
    assert client.get("/api/skillbank/skills", params={"state": "nope"}).status_code == 422

    skill = client.get("/api/skillbank/skills/code-review-checklist").json()
    assert "## Procedure" in skill["body"] and skill["files"][0]["path"] == "references/severity.md"
    file = client.get("/api/skillbank/skills/code-review-checklist/file", params={"path": "references/severity.md"}).json()
    assert "blocker" in file["text"]
    assert client.get("/api/skillbank/skills/missing").status_code == 404
    assert client.get("/api/skillbank/skills/code-review-checklist/file", params={"path": "../x"}).status_code == 404

    picked = client.post("/api/skillbank/recommend", json={"need": "review a pull request"}).json()
    assert picked["items"][0]["slug"] == "code-review-checklist" and picked["items"][0]["why"]["matched_tags"]
    voted = client.post("/api/skillbank/skills/code-review-checklist/feedback", json={"outcome": "helpful"}).json()
    assert voted["helpful"] == 1 and voted["uses"] == 1
    edited = client.patch("/api/skillbank/skills/code-review-checklist", json={"add_tags": ["python"], "state": "candidate"}).json()
    assert "python" in edited["tags"] and edited["state"] == "candidate"

    client.post("/api/skillbank/recommend", json={"need": "hacer la declaracion de la renta"})
    assert client.get("/api/skillbank/gaps").json()["gaps"][0]["hits"] == 1
    assert client.post("/api/skillbank/gaps/close", json={"need": "hacer la declaracion de la renta"}).json() == {"closed": True}

    tags = client.get("/api/skillbank/tags", params={"lang": "es"}).json()
    assert "domain" in tags["facets"] and any(t["tag"] == "3d-printing" for t in tags["tags"])
    stats = client.get("/api/skillbank/stats").json()
    assert stats["skills"] == 2 and stats["open_gaps"] == 0 and stats["settings"]["rescan_hours"] == 12
    assert client.put("/api/skillbank/settings", json={"rescan_hours": 24}).json()["rescan_hours"] == 24
    assert client.put("/api/skillbank/settings", json={"rescan_hours": 0}).status_code == 422

    written = client.post("/api/skillbank/skills", json={
        "name": "Tax return prep", "description": "Prepare the yearly tax return from receipts when the season opens.",
        "body": "## Procedure\n\n1. Gather the receipts.\n2. Fill the boxes.\n3. Check the totals.\n", "tags": ["finanzas"]}).json()
    assert written["slug"] == "tax-return-prep"
    assert client.delete(f"/api/skillbank/sources/{added['source']['id']}").json()["retired"] == 2


def test_keeper_can_be_switched_off(tmp_path, monkeypatch):
    monkeypatch.setenv("MOPPLE_SKILLS_KEEPER", "0")
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)
    routes.start_keeper(app)
    assert getattr(app.state, "skill_keeper", None) is None and list(tmp_path.iterdir()) == []
    monkeypatch.setenv("MOPPLE_SKILLS_KEEPER", "1")
    routes.start_keeper(app)
    app.state.skill_keeper.stop()
    assert list(tmp_path.iterdir()) == []
