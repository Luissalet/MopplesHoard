"""An agent's writes kept apart as a proposal, through the same call every tool uses."""

from fastapi.testclient import TestClient

from mopple_hoard.app import create_app


def test_a_write_in_propose_mode_waits_for_the_person(tmp_path, monkeypatch):
    monkeypatch.setenv("MOPPLE_SOURCES_REFRESH", "0")
    monkeypatch.setenv("MOPPLE_VECTOR_FILLER", "0")
    client = TestClient(create_app(tmp_path))
    head = {"Authorization": "Bearer " + (tmp_path / "mcp-token").read_text().strip(), "X-Agent-Session": "s1", "X-Agent-Id": "helper"}

    def call(name, arguments, **body):
        answer = client.post("/api/agent/call", json={"name": name, "arguments": arguments, **body}, headers=head)
        assert answer.status_code == 200, answer.text
        return answer.json()

    note = client.post("/api/keep", json={"text": "La reserva es para cuatro.", "title": "Cena"}).json()
    names = {t["name"] for t in client.get("/api/agent/tools").json()["tools"]}
    assert {"proposal_open", "proposal_add", "proposal_ready", "mopple_note_write"} <= names

    call("mopple_note_write", {"path": note["path"], "content": "La reserva es para seis."}, mode="propose", reason="Vienen dos más")
    page = lambda: client.get("/api/store/item_page", params={"uri": note["uri"], "scope_mode": "all"}).json()["item"]["text"]
    assert "cuatro" in page()
    found = client.get("/api/family/proposals", params={"uri": note["uri"]}).json()["proposals"]
    assert len(found) == 1 and found[0]["agent"] == "helper" and found[0]["counts"]["pending"] >= 1
    client.post(f"/api/family/proposals/{found[0]['id']}/decide", json={"keep": "all"})
    from mopple_hoard.brain_index import sync
    from mopple_hoard.skillbank.routes import bank_of
    sync(bank_of(client.app).store, tmp_path)
    assert "seis" in page()
