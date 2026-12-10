from fastapi.testclient import TestClient

from mopple_hoard.app import create_app


def test_named_search_keeps_filters_reuses_and_removes(tmp_path):
    criteria = {
        "query": "lighthouse", "scope": {"sphere": "work", "project": "coast"},
        "scope_mode": "project", "match": "all", "granularity": "passage",
        "locator_prefix": ["page:"], "meta": {"edition": 2}, "offset": 20,
    }
    with TestClient(create_app(tmp_path)) as client:
        path = "/api/store/saved_searches"
        save = {"action": "save", "name": "Beacon passages", "search": criteria}
        entry = client.post(path, json=save).json()["item"]
        assert entry["search"] == criteria
        assert client.post(path, json=save).json()["item"] == entry
        assert client.post(path, json={}).json() == {"items": [entry]}
        assert client.post(path, json={"action": "remove", "id": entry["id"]}).json() == {"removed": True}
        assert client.post(path, json={}).json() == {"items": []}
