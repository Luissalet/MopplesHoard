"""The recall quality bench: fixed corpus, scoring, kept runs, comparison and the agent tool."""

from fastapi.testclient import TestClient

from mopple_hoard.app import create_app
from mopple_hoard.store import quality


def test_corpus_matches_the_faustus_bench():
    assert quality.corpus_size() == {"memories": 56, "questions": 36, "phrases": 10}
    keys = {row[0] for row in quality.CORPUS}
    for _key, _query, _scope, expected, forbidden in quality.QUESTIONS + quality.PHRASES:
        assert set(expected) | set(forbidden) <= keys


def test_lexical_run_is_scored_kept_and_compared(tmp_path):
    first = quality.run(tmp_path, label="prueba a", embedder="none")
    summary = first["modes"]["hybrid"]["summary"]
    assert summary["graded"] == 32 and summary["hit5"] >= 0.9 and summary["mrr"] >= 0.8
    assert summary["forbidden"] == summary["other_sphere"] == summary["ended"] == 0
    assert first["modes"]["meaning"]["summary"]["available"] is False
    assert first["modes"]["phrase"]["summary"]["hit1"] == 1.0
    second = quality.run(tmp_path, label="prueba b", embedder="none", modes=["hybrid"])
    assert [r["id"] for r in quality.runs(tmp_path)] == [second["id"], first["id"]]
    diff = quality.compare(tmp_path, first["id"], second["id"])
    assert diff["modes"]["hybrid"]["metrics"]["mrr"]["verdict"] == "same"
    assert diff["modes"]["hybrid"]["changed"] == []


def test_score_counts_leaks_and_ended_items():
    keys = {"u1": "other_editor", "u2": "pref_editor", "u3": "exp_promo"}
    row = quality.score(["u1", "u2", "u3"], keys, ("pref_editor",), ("other_editor",), "personal")
    assert row["rr"] == 0.5 and row["hit5"] and not row["hit1"]
    assert row["forbidden"] == ["other_editor"] and row["other_sphere"] == ["other_editor"]
    assert row["ended"] == ["exp_promo"]


def test_agent_tool_runs_and_lists(tmp_path):
    client = TestClient(create_app(tmp_path))
    token = (tmp_path / "mcp-token").read_text().strip()
    auth = {"Authorization": f"Bearer {token}"}
    names = {tool["name"] for tool in client.get("/api/agent/tools").json()["tools"]}
    assert {"mopple_recall_quality", "mopple_skill_draft"} <= names
    ran = client.post("/api/agent/mopple_recall_quality", headers=auth,
                      json={"action": "run", "embedder": "none", "modes": ["text"], "label": "prueba"}).json()
    assert ran["ok"] and ran["run"]["modes"]["text"]["summary"]["questions"] == 36
    listed = client.post("/api/agent/mopple_recall_quality", headers=auth, json={"action": "list"}).json()
    assert listed["runs"][0]["id"] == ran["run"]["id"]
    assert client.get("/api/quality/runs").json()["runs"][0]["label"] == "prueba"
