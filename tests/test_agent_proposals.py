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


def test_what_an_agent_kept_is_put_away_and_brought_back(tmp_path, monkeypatch):
    monkeypatch.setenv("MOPPLE_SOURCES_REFRESH", "0")
    monkeypatch.setenv("MOPPLE_VECTOR_FILLER", "0")
    client = TestClient(create_app(tmp_path))
    head = {"Authorization": "Bearer " + (tmp_path / "mcp-token").read_text().strip(), "X-Agent-Session": "s2", "X-Agent-Id": "helper"}

    def post(path, body):
        answer = client.post(path, json=body, headers=head)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def shown(uri):
        return client.get("/api/store/item_page", params={"uri": uri, "scope_mode": "all"}).status_code == 200

    kept = post("/api/agent/call", {"name": "mopple_keep", "arguments": {"text": "La cena es el jueves.", "title": "Cena"}})
    kept = (kept.get("result") or kept)["kept"]["uri"]
    said = post("/api/agent/call", {"name": "mopple_note", "arguments": {"uri": "hoard://cicero/deck/1", "text": "Falta la portada."}})
    said = (said.get("result") or said)["note"]["uri"]
    assert shown(kept) and shown(said)
    back = post("/api/agent/changes/apply", {"op": "op-1", "select": {"session": "s2"}})
    assert back["ok"], back
    assert not shown(kept) and not shown(said)
    ids = [c["id"] for c in client.get("/api/agent/changes", headers=head).json()["changes"] if c.get("what") == "undo"]
    post("/api/agent/changes/apply", {"op": "op-2", "select": {"ids": ids}})
    assert shown(kept) and shown(said)
