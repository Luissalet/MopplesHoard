import pytest
from fastapi.testclient import TestClient

from mopple_hoard.app import create_app
from mopple_hoard.store import _impact, open_store
from mopple_hoard.store._reading_lists import reading_lists

TABLE, CHART, REPORT = "hoard://demo/table/beacons", "hoard://demo/chart/beams", "hoard://demo/report/coast"
WORK = {"sphere": "work", "project": "coast"}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(_impact, "project_names", lambda: {"coast": "Coast survey"})
    monkeypatch.setattr("mopple_hoard.store._open.describe", lambda uri: None)
    monkeypatch.setattr("mopple_hoard.store._open.open_target", lambda uri, locator=None, **_: {
        "ok": True, "url": f"http://demo.test/{uri.rsplit('/', 1)[-1]}", "exact": True})
    _impact._open.clear()


def works(answer):
    return {work["uri"]: work for group in answer["projects"] for work in group["works"]}


def link(store, name, source, result, relation="derived_from", scope=WORK):
    store.link_revision(request_id=name, scope=scope, source=dict(zip(("uri", "revision"), source)),
                        result=dict(zip(("uri", "revision"), result)), relation=relation)


def test_the_chart_that_still_uses_the_first_revision_of_a_table(tmp_path):
    store = open_store(tmp_path)
    other = "hoard://demo/chart/lamps"
    link(store, "1", (TABLE, "r1"), (CHART, "a"))
    link(store, "2", (TABLE, "r1"), (other, "a"))
    link(store, "3", (CHART, "a"), (REPORT, "v1"), "cites")
    assert works(store.impact(TABLE))[CHART]["state"] == "current"
    link(store, "4", (TABLE, "r1"), (TABLE, "r2"), "supersedes")
    link(store, "5", (TABLE, "r2"), (other, "b"))

    answer = store.impact(TABLE)
    found = works(answer)
    assert (found[CHART]["state"], found[CHART]["used_revision"], found[CHART]["source_revision"]) == ("update", "r1", "r2")
    assert (found[REPORT]["state"], found[REPORT]["depth"], found[REPORT]["via"]["uri"]) == ("after", 2, CHART)
    assert found[other]["state"] == "current"
    assert found[CHART]["open_url"] == "http://demo.test/beams"
    assert [(v["revision"], v["state"]) for v in answer["source"]["versions"]] == [("r2", "current"), ("r1", "replaced")]
    assert answer["summary"] == {"works": 3, "pending": 2, "update": 1, "after": 1, "check": 0,
                                 "unknown": 0, "current": 1, "replaced": 0}
    assert answer["projects"][0]["name"] == "Coast survey"
    assert store.impact(TABLE, revision="r1")["source"]["state"] == "replaced"
    assert set(works(store.impact(TABLE, only_pending=True))) == {CHART, REPORT}
    assert [(row["uri"], row["works"], row["sure"]) for row in store.stale_sources()["sources"]] == [(TABLE, 1, 1)]

    store.mark_updated(work_uri=CHART, source_uri=TABLE)
    assert works(store.impact(TABLE))[CHART]["state"] == "current" and store.stale_sources()["total"] == 0
    assert works(store.impact(TABLE, assume_changed=True))[CHART]["state"] == "update"


def test_links_origins_and_lists_of_every_scope_count(tmp_path, monkeypatch):
    monkeypatch.setattr(_impact, "MARGIN_S", 0)
    store = open_store(tmp_path)
    paper, note = "hoard://demo/document/paper", "hoard://mopple/note/quote"
    store.add_document(paper, "Paper on tides", {"path": "C:\\papers\\tides.pdf"}, [{"locator": "p:1", "text": "Tides"}])
    store.put_item(note, "note", "A quote", "Tides", source={"kind": "citation", "uri": paper, "locator": "p:1",
                                                             "revision": store.item_page(paper)["revision"]})
    store.put_item("hoard://demo/history/1", "history", "Old row", "x", source=paper)
    reading_lists(store, action="add", name="Coast", entry={"uri": paper, "title": "Paper", "scope": None})

    for question in (paper, "C:\\papers\\tides.pdf", "tides.pdf", "Paper on tides"):
        answer = store.impact(question, resolve=False)
        assert answer["source"]["uri"] == paper
        found = works(answer)
        assert found[note]["relation"] == "cites" and found[note]["state"] == "current"
        assert "hoard://demo/history/1" not in found
        assert any(work["kind"] == "reading-list" for work in found.values())

    store.add_document(paper, "Paper on tides", {"path": "C:\\papers\\tides.pdf"}, [{"locator": "p:1", "text": "Corrected"}])
    assert works(store.impact(paper, resolve=False))[note]["state"] == "update"


def test_the_direction_of_a_link_and_its_date_decide(tmp_path, monkeypatch):
    monkeypatch.setattr(_impact, "MARGIN_S", 0)
    store = open_store(tmp_path)
    source, deck = "hoard://demo/source/1", "hoard://demo/deck/1"
    store.put_item(source, "source", "Figures", "one")
    store.link(source, deck, "source_of", to_label="Quarter deck")
    store.link("hoard://demo/task/1", source, "mentions")
    answer = store.impact(source, resolve=False)
    assert set(works(answer)) == {deck} and works(answer)[deck]["title"] == "Quarter deck"
    assert works(answer)[deck]["state"] == "current"
    store.put_item(source, "source", "Figures", "two")
    assert works(store.impact(source, resolve=False))[deck]["state"] == "check"
    store.mark_updated(work_uri=deck, source_uri=source)
    assert works(store.impact(source, resolve=False))[deck]["state"] == "current"


def test_a_doubtful_name_answers_with_candidates(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        for n in (1, 2):
            client.post("/api/store/put_item", json={"uri": f"hoard://demo/note/{n}", "kind": "note", "title": "Budget"})
        answer = client.get("/api/store/impact", params={"uri": "budget"}).json()
        assert [c["uri"] for c in answer["candidates"]] == ["hoard://demo/note/1", "hoard://demo/note/2"]
        assert client.post("/api/store/impact", json={"uri": "hoard://demo/note/1"}).json()["summary"]["works"] == 0
        assert client.post("/api/store/impact", json={"uri": ""}).status_code == 422
        pulse = client.get("/api/store/pulse").json()
        assert pulse["state"] in ("ready", "warming") and "running" in pulse
