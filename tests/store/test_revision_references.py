from fastapi.testclient import TestClient

from mopple_hoard.app import create_app

SCOPE = {"sphere": "work", "project": "coast"}
SOURCE = {"uri": "hoard://demo/table/beacons", "revision": "r1", "locator": "row:3"}
RESULT = {"uri": "hoard://demo/chart/beams", "revision": "r5"}


def test_revision_links_keep_old_citations_and_scope(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        def post(operation, **body):
            response = client.post(f"/api/store/{operation}", json=body)
            assert response.status_code == 200, response.text
            return response.json()

        citation = {"scope": SCOPE, "source": SOURCE, "result": RESULT, "relation": "cites"}
        first = post("link_revision", request_id="first", **citation)
        assert post("link_revision", request_id="first", **citation) == first
        assert post("link_revision", request_id="retry-other-key", **citation) == first
        conflict = client.post("/api/store/link_revision", json={**citation, "request_id": "first",
                               "source": {**SOURCE, "revision": "r2"}})
        assert conflict.status_code == 409
        post("link_revision", request_id="second", scope=SCOPE, source={**SOURCE, "revision": "r2"},
             result={**RESULT, "revision": "r6"}, relation="derived_from")
        old = post("derivatives", scope=SCOPE, source=SOURCE)["items"]
        assert [edge["edge_id"] for edge in old] == [first["edge_id"]]
        assert old[0]["result"]["revision"] == "r5"
        assert old[0]["source"]["locator"] == "row:3"
        assert post("derivatives", scope={**SCOPE, "project": "other"}, source=SOURCE)["items"] == []
        query = {"scope": SCOPE, "source": {"uri": SOURCE["uri"]}, "limit": 1}
        page = post("derivatives", **query)
        next_page = post("derivatives", **query, cursor=page["next_cursor"])
        assert [item["source"]["revision"] for item in next_page["items"]] == ["r2"]
        assert next_page["next_cursor"] is None
        reverse = post("derivatives", scope=SCOPE, source=RESULT, direction="incoming")
        assert reverse["items"][0]["source"] == SOURCE


def test_procedure_examples_find_checked_runs(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        save = {
            "goal": "Check lighthouse beam",
            "result_kind": "chart",
            "scope": SCOPE,
            "procedure": {"uri": "hoard://demo/skill/lighthouse", "revision": "2"},
            "run": {"uri": "hoard://demo/run/lighthouse", "revision": "1"},
            "output": RESULT,
            "checks": [{"key": "beam-visible", "field": "/beams", "op": "gte", "expected": 1, "passed": True}],
        }
        added = client.post("/api/store/record_procedure_example", json={**save, "request_id": "run-1"})
        assert added.status_code == 200 and added.json()["verified"]
        failed = {**save, "run": {**save["run"], "revision": "2"},
                  "checks": [{**save["checks"][0], "passed": False}]}
        assert not client.post("/api/store/record_procedure_example", json={**failed, "request_id": "run-2"}).json()["verified"]
        found = client.post("/api/store/procedure_examples", json={
            "scope": SCOPE, "goal": "lighthouse beam", "result_kind": "chart",
        })
        assert found.status_code == 200, found.text
        assert [(row["run"], row["checks"]) for row in found.json()["items"]] == [({**save["run"], "locator": None}, save["checks"])]
        assert client.post("/api/store/procedure_examples", json={"scope": {"sphere": "personal"}}).json() == {"items": []}
        assert len(client.post("/api/store/procedure_examples", json={"scope_mode": "all"}).json()["items"]) == 1
