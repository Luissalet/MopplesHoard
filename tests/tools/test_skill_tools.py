import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mopple_hoard.tools import install_agent_routes

from tests.skill_fixtures import make_library


def _call(client, tool, **args):
    response = client.post(f"/api/agent/mopple_{tool}", json=args)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("MOPPLE_EMBED_URL", raising=False)
    app = FastAPI()
    install_agent_routes(app, data_dir=tmp_path / "data")
    client = TestClient(app)
    library = make_library(tmp_path / "library")
    added = _call(client, "skills_sources", action="add", kind="folder", location=str(library), license="own", state="shelved")
    assert added["scan"]["added"] == 2
    return client


def test_an_agent_finds_reads_follows_and_reports(client):
    picked = _call(client, "skills_recommend", need="revisar un pull request", app="faustus", actor="worker-1")
    first = picked["items"][0]
    assert first["slug"] == "code-review-checklist" and "body" not in first and first["why"]["matched_tags"]
    skill = _call(client, "skill_read", slug=first["slug"])["skill"]
    assert "## Procedure" in skill["body"]
    file = _call(client, "skill_read", slug=first["slug"], file="references/severity.md")["file"]
    assert "blocker" in file["text"]
    assert _call(client, "skill_read", slug="nope")["kind"] == "not_found"
    assert _call(client, "skill_read", slug=first["slug"], file="nope.md")["kind"] == "not_found"
    done = _call(client, "skill_feedback", slug=first["slug"], outcome="helpful", need="revisar un pull request")
    assert done["helpful"] == 1 and done["skill"]["trust"] > 0.7


def test_browse_tags_curate_save_and_gaps(client, tmp_path):
    assert _call(client, "skills_search", tags=["3d-printing"])["items"][0]["slug"] == "figure-print-and-slice"
    tags = _call(client, "skills_tags", facet="task")["tags"]
    assert [t["tag"] for t in tags] == ["git", "review"] or {t["tag"] for t in tags} >= {"review"}
    assert _call(client, "skill_curate", slug="figure-print-and-slice", add_tags=["blender"])["skill"]["tags"].count("blender") == 1
    saved = _call(client, "skill_save", name="Tax return prep",
                  description="Prepare the yearly tax return from receipts when the season opens.",
                  body="## Procedure\n\n1. Gather the receipts.\n2. Fill the boxes.\n3. Check the totals.\n", tags=["finance"])
    assert saved["skill"]["slug"] == "tax-return-prep"
    assert _call(client, "skill_save", name="x", description="short", body="short")["kind"] == "invalid_arguments"
    _call(client, "skills_recommend", need="planchar camisas de lino")
    gaps = _call(client, "skills_gaps")
    assert gaps["gaps"][0]["need"] == "planchar camisas de lino" and gaps["stats"]["skills"] == 3
    out = _call(client, "skill_export", slug="tax-return-prep", folder=str(tmp_path / "out"))
    assert out["files"] == 1 and (tmp_path / "out" / "tax-return-prep" / "SKILL.md").is_file()
    assert _call(client, "skill_export", slug="tax-return-prep", folder="relative/path")["kind"] == "invalid_arguments"
    listed = _call(client, "skills_sources")["sources"]
    assert {s["id"] for s in listed} == {"library", "bank"}
    assert _call(client, "skills_sources", action="scan", source_id="nope")["kind"] == "not_found"


def test_general_recommend_joins_skills_and_knowledge(client):
    _call(client, "remember", uri="hoard://mopple/memory/review-rule", kind="memory", title="Review rule",
          text="Every pull request gets a second reader before the merge.")
    out = _call(client, "recommend", context={"need": "review a pull request", "app": "faustus"})
    assert out["skills"][0]["slug"] == "code-review-checklist"
    assert [k["uri"] for k in out["knowledge"]] == ["hoard://mopple/memory/review-rule"]
    assert _call(client, "recommend", context={})["kind"] == "invalid_arguments"
