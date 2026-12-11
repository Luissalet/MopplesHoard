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


def test_preview_reads_exact_passage_only_and_keeps_scope(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        uri = SOURCE["uri"]
        client.post("/api/store/add_document", json={
            "uri": uri, "title": "Synthetic beacons", "origin": "demo", "scope": WORK,
            "chunks": [{"locator": "page:1", "text": "Other page"}, {"locator": "page:3", "text": "Beacon " * 300}],
        }).raise_for_status()
        path = "/api/store/preview"
        found = client.post(path, json={"uri": uri, "locator": "page:3", "scope": WORK}).json()["item"]
        assert found["locator"] == "page:3" and found["revision"].startswith("sha256:")
        assert found["excerpt"].startswith("Beacon") and len(found["excerpt"]) == 1800 and found["truncated"]
        absent = client.post(path, json={"uri": uri, "locator": "page:5", "scope": WORK}).json()["item"]
        assert absent["missing_locator"] and not absent["excerpt"]
        assert client.post(path, json={"uri": uri, "scope": {"sphere": "personal"}}).json() == {"item": None}


def test_import_reading_list_merges_references_and_keeps_scope(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        path = "/api/store/reading_lists"
        personal = {**SOURCE, "scope": {"sphere": "personal"}, "title": "Synthetic beacons"}
        imported = client.post(path, json={
            "action": "import", "name": "Coast", "entries": [SOURCE, personal],
        }).raise_for_status().json()["list"]
        result = client.post(path, json={
            "action": "import", "id": imported["id"], "entries": [personal],
        }).raise_for_status().json()["list"]
        assert result == imported
        assert [(entry["scope"]["sphere"], entry["locator"], entry["revision"]) for entry in result["entries"]] == [
            ("work", "page:3", "r1"), ("personal", "page:3", "r1"),
        ]


def test_evidence_keeps_exact_passages_and_never_falls_back(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        path = "/api/store/reading_lists"
        assert client.post(path, json={"action": "evidence", "id": "missing"}).status_code == 422
        uri = SOURCE["uri"]
        quote = "  " + "Beacon\n" * 400
        document = {"uri": uri, "title": "Synthetic beacons", "origin": "demo", "scope": WORK,
                    "chunks": [{"locator": loc, "text": quote} for loc in ("page:1", "page:3")]}
        client.post("/api/store/add_document", json=document).raise_for_status()
        revision = client.post("/api/store/preview", json={"uri": uri, "scope": WORK}).json()["item"]["revision"]
        entry = {**SOURCE, "revision": revision}
        entries = [entry, {**entry, "locator": "page:1"}, SOURCE, {**entry, "scope": None},
                   {**entry, "scope": {**WORK, "world": "other"}}, {**entry, "locator": "page:5"},
                   {**entry, "locator": None}]
        saved = client.post(path, json={"action": "import", "name": "Coast", "entries": entries}).json()["list"]
        request = {"action": "evidence", "id": saved["id"]}
        result = client.post(path, json=request).raise_for_status().json()
        assert client.post(path, json=request).json() == result
        assert [s["reason"] for s in result["skipped"]] == [
            "revision", "unavailable", "unavailable", "locator", "select_passage",
        ]
        pack = result["pack"]
        assert pack["ref"] == saved["uri"] and pack["title"] == "Coast"
        source, = pack["sources"]
        assert source["uri"] == uri and source["revision"] == revision and source["title"] == document["title"]
        assert [claim["id"] for claim in pack["claims"]] == [e["id"] for e in saved["entries"][:2]]
        assert [claim["locator"] for claim in pack["claims"]] == ["page:3", "page:1"]
        for claim in pack["claims"]:
            assert claim["sourceId"] == source["id"] and claim["kind"] == "attribution" and claim["quote"] == quote

        client.post("/api/store/silence", json={"uri": uri, "scope": WORK}).raise_for_status()
        hidden = client.post(path, json=request).json()
        assert not hidden["pack"]["sources"] and not hidden["pack"]["claims"]
        assert all(s["reason"] == "unavailable" for s in hidden["skipped"])


def test_evidence_excludes_oversized_and_empty_quotes_without_truncation(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        path = "/api/store/reading_lists"
        uri = SOURCE["uri"]
        quote = "🌊" * 25_000
        chunks = {"a": quote, "b": quote + " ", "c": "  ", "x" * 2001: "Long locator"}
        client.post("/api/store/add_document", json={
            "uri": uri, "title": "Coast", "origin": "demo",
            "chunks": [{"locator": loc, "text": text} for loc, text in chunks.items()],
        }).raise_for_status()
        saved = client.post(path, json={
            "action": "import", "name": "Coast", "entries": [{"uri": uri, "locator": loc} for loc in chunks],
        }).json()["list"]
        result = client.post(path, json={"action": "evidence", "id": saved["id"]}).json()
        assert [c["quote"] for c in result["pack"]["claims"]] == [quote]
        assert [s["reason"] for s in result["skipped"]] == ["too_long", "empty", "locator_too_long"]
