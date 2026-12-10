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


def test_ref_status_keeps_revision_and_exact_locator(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        uri = "hoard://demo/document/beacons"
        chunks = [{"locator": f"page:{index}", "text": "Beacon sample"} for index in range(1, 502)]
        document = {"uri": uri, "title": "Beacon references", "origin": "demo", "scope": SCOPE, "chunks": chunks}
        previous = client.post("/api/store/add_document", json=document).json()["revision"]
        locator = chunks[-1]["locator"]
        old = {"uri": uri, "revision": previous, "locator": locator}
        client.post("/api/store/link_revision", json={
            "scope": SCOPE, "request_id": "archive", "source": old, "result": RESULT, "relation": "cites",
        }).raise_for_status()
        chunks[0]["text"] = "New sample"
        revision = client.post("/api/store/add_document", json=document).json()["revision"]
        current = {**old, "revision": revision}
        refs = [old, current, {**current, "locator": "page:502"}, {**current, "revision": "unknown"}, current]
        status = client.post("/api/store/ref_status", json={"scope": SCOPE, "refs": refs}).json()["items"]
        assert [entry["state"] for entry in status] == ["superseded", "present", "missing", "missing", "present"]
        assert status[0]["current"] == current
        assert status[2]["current"]["locator"] is None
        foreign = client.post("/api/store/ref_status", json={"scope": {"sphere": "personal"}, "refs": [current]}).json()
        assert foreign == {"items": [{"ref": current, "state": "missing"}]}
        page = client.get("/api/store/item_page", params={"uri": uri, "locator": locator, **SCOPE}).json()
        assert page["chunks"][-1]["locator"] == locator


def test_related_prioritizes_links_and_uses_same_scope(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        uri = "hoard://demo/table/beacons"
        other = "hoard://charts/chart/linked"
        match = "hoard://notes/note/match"
        for address, title, scope in (
            (uri, "Lighthouse optical beacon", SCOPE),
            (other, "Spectrum samples", SCOPE),
            (match, "Lighthouse optical beacon manual", SCOPE),
            ("hoard://demo/note/copy", "Lighthouse optical beacon manual", SCOPE),
            ("hoard://notes/note/other", "Lighthouse optical beacon manual", {"sphere": "personal"}),
        ):
            client.post("/api/store/put_item", json={"uri": address, "kind": "note", "title": title,
                                                    "scope": scope}).raise_for_status()
        client.post("/api/store/link", json={
            "from_uri": uri, "to_uri": other, "rel": "cites", "scope": SCOPE,
        }).raise_for_status()
        response = client.post("/api/store/related", json={"uri": uri, "scope": SCOPE})
        assert response.status_code == 200, response.text
        assert [(hit["uri"], hit["reason"]) for hit in response.json()["items"]] == [
            (other, "linked"), (match, "text"),
        ]


def test_send_reference_creates_project_link_with_locator(tmp_path, monkeypatch):
    from mopple_hoard.store import _project_references

    saved = {}

    def service(app, tool, args, *, timeout):
        assert app == "atlas"
        if tool == "atlas_projects":
            assert args == {"state": "active"}
            result = {"projects": [{"id": "test-project", "name": "Synthetic project", "extra": "ignored"}]}
        else:
            assert tool == "atlas_family_reference_save"
            assert args["project_id"] == "test-project"
            assert args["uri"] == SOURCE["uri"] + "#row%3A3"
            saved[args["uri"]] = {"uri": SOURCE["uri"], "locator": "row:3", "title": args["title"]}
            result = {"reference": saved[args["uri"]]}
        return {"ok": True, "result": {"ok": True, **result}}

    monkeypatch.setattr(_project_references.family, "call", service)
    with TestClient(create_app(tmp_path)) as client:
        client.post("/api/store/put_item", json={
            "uri": SOURCE["uri"], "kind": "table", "title": "Synthetic beacons", "scope": SCOPE,
        }).raise_for_status()
        assert client.get("/api/store/reference_projects").json() == {
            "projects": [{"id": "test-project", "name": "Synthetic project"}],
        }
        args = {"scope": SCOPE, "uri": SOURCE["uri"], "locator": "row:3", "project_id": "test-project"}
        first = client.post("/api/store/send_reference", json=args)
        assert first.status_code == 200 and first.json()["project_uri"] == "hoard://atlas/project/test-project"
        assert client.post("/api/store/send_reference", json=args).json() == first.json()
        assert len(saved) == 1


def test_capture_keeps_citation_when_note_and_source_have_different_scopes(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        uri = "hoard://mopple/note/excerpt"
        citation = {"kind": "citation", **SOURCE, "scope": SCOPE}
        added = client.post("/api/store/put_item", json={
            "uri": uri, "kind": "note", "title": "Synthetic extract", "text": "Selected text",
            "source": citation,
        })
        assert added.status_code == 200
        page = client.get("/api/store/item_page", params={"uri": uri}).json()
        assert page["item"]["source"] == citation and page["item"]["text"] == "Selected text"


def test_revision_impact_traces_shortest_chain_and_skips_cycles(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        brief = {"uri": "hoard://demo/note/brief", "revision": "two"}
        other = {"uri": "hoard://demo/note/other", "revision": "one"}
        for n, (scope, source, result) in enumerate((
            (SCOPE, SOURCE, RESULT),
            (SCOPE, RESULT, brief),
            (SCOPE, brief, SOURCE),
            (SCOPE, {**SOURCE, "locator": "row:99"}, other),
            ({**SCOPE, "project": "another"}, SOURCE, other),
        )):
            client.post("/api/store/link_revision", json={
                "request_id": f"impact-{n}", "scope": scope, "source": source, "result": result, "relation": "cites",
            }).raise_for_status()
        report = client.post("/api/store/revision_impact", json={"source": SOURCE, "scope": SCOPE})
        assert report.status_code == 200 and report.json()["source"] == SOURCE
        assert [(hit["reference"]["uri"], hit["depth"], hit["via"]["uri"]) for hit in report.json()["items"]] == [
            (RESULT["uri"], 1, SOURCE["uri"]), (brief["uri"], 2, RESULT["uri"]),
        ]
