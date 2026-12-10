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
