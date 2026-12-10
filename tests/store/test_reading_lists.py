from fastapi.testclient import TestClient

from mopple_hoard.app import create_app

WORK = {"sphere": "work", "project": "coast"}
SOURCE = {"uri": "hoard://demo/document/beacons", "locator": "page:3", "revision": "r1", "scope": WORK}


def test_reading_list_keeps_exact_references_and_reuses_entries(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        path = "/api/store/reading_lists"
        result = client.post(path, json={"action": "add", "name": "Coast", "entry": SOURCE}).json()["list"]
        ident = result["id"]
        assert result["uri"].endswith(ident) and result["count"] == 1
        assert client.post(path, json={"action": "add", "id": ident, "entry": SOURCE}).json()["list"] == result
        entries = client.post(path, json={"action": "get", "id": ident}).json()["list"]["entries"]
        assert {key: entries[0][key] for key in ("uri", "locator", "revision")} == {
            key: SOURCE[key] for key in ("uri", "locator", "revision")
        }
        assert entries[0]["scope"] == {**WORK, "world": None}
        assert client.post(path, json={}).json()["lists"][0]["count"] == 1
        removed = client.post(path, json={"action": "remove", "id": ident, "entry_id": entries[0]["id"]}).json()
        assert removed["list"]["entries"] == []
        assert client.post(path, json={"action": "delete", "id": ident}).json() == {"deleted": True}


def test_send_list_retries_only_pending_addresses(tmp_path, monkeypatch):
    from urllib.parse import unquote

    from mopple_hoard.store import _project_references

    failures = {"hoard://demo/note/guide"}
    calls = []

    def project(app, tool, args, *, timeout):
        assert (app, tool, args["project_id"]) == ("atlas", "atlas_family_reference_save", "coast")
        uri, _, locator = args["uri"].partition("#")
        calls.append((uri, unquote(locator)))
        if uri in failures:
            return {"ok": False}
        return {"ok": True, "result": {"reference": {"uri": uri, "locator": unquote(locator)}}}

    monkeypatch.setattr(_project_references.family, "call", project)
    with TestClient(create_app(tmp_path)) as client:
        path = "/api/store/reading_lists"
        result = client.post(path, json={"action": "add", "name": "Coast", "entry": SOURCE}).json()["list"]
        ident = result["id"]
        for entry in ({**SOURCE, "revision": "r2"}, {"uri": "hoard://demo/note/guide"}):
            client.post(path, json={"action": "add", "id": ident, "entry": entry}).raise_for_status()
        payload = {"list_id": ident, "project_id": "coast"}
        path = "/api/store/send_reading_list"
        sent = client.post(path, json=payload).json()
        assert len(sent["sent"]) == len(sent["pending"]) == 1
        assert calls == [(SOURCE["uri"], SOURCE["locator"]), ("hoard://demo/note/guide", "")]
        failures.clear()
        retry = client.post(path, json={**payload, "entry_ids": [sent["pending"][0]["id"]]}).json()
        assert len(retry["sent"]) == 1 and not retry["pending"]
        assert calls[-1] == ("hoard://demo/note/guide", "") and len(calls) == 3
