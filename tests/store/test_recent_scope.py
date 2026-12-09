"""Cross-project visibility in the recent feed."""
from mopple_hoard.store import open_store


def test_recent_keeps_projects_and_worlds_of_the_same_sphere_separate(tmp_path):
    store = open_store(tmp_path)
    scopes = {
        "first": {"sphere": "work", "project": "first", "world": None},
        "second": {"sphere": "work", "project": "second", "world": None},
        "scenario": {"sphere": "work", "project": "first", "world": "scenario"},
        "unassigned": {"sphere": "work", "project": None, "world": None},
    }
    for key, scope in scopes.items():
        store.put_item(f"hoard://fixture/note/{key}", "note", "Sample", scope=scope)
    for key, scope in scopes.items():
        answer = store.recent(scope=scope, limit=1, group_by="app")
        assert [card["uri"] for card in answer["items"]] == [f"hoard://fixture/note/{key}"]
        assert answer["items"][0]["scope"] == scope
        assert answer["total"] == 1
        assert answer["has_more"] is False
        assert answer["groups"] == [{"key": "fixture", "count": 1}]
        assert answer["facets"]["app"] == {"fixture": 1}


def test_scope_modes_match_across_reads_and_keep_visibility(tmp_path):
    store = open_store(tmp_path)
    rows = {
        "personal": {"sphere": "personal"},
        "a": {"sphere": "work", "project": "a"},
        "world": {"sphere": "work", "project": "a", "world": "fixture"},
        "b": {"sphere": "work", "project": "b"},
    }
    uris = {name: f"hoard://fixture/note/{name}" for name in rows}
    for name, scope in rows.items():
        store.put_item(uris[name], "note", f"Sample {name}", f"Sample text {name}", scope=scope)
    hidden = "hoard://fixture/note/hidden"
    store.put_item(hidden, "note", "Sample", scope=rows["world"])
    store.silence(hidden, scope=rows["world"])
    assert sum(scope["count"] for scope in store.scopes()) == 4
    for options, names in [
        ({"scope_mode": "all"}, set(rows)),
        ({"scope_mode": "sphere", "scope": {"sphere": "work"}}, {"a", "b", "world"}),
        ({"scope_mode": "project", "scope": rows["a"]}, {"a", "world"}),
        ({"scope": rows["a"]}, {"a"}),
        ({}, {"personal"}),
    ]:
        expected = {uris[name] for name in names}
        recent = store.recent(**options)
        assert recent["total"] == len(expected)
        assert {item["uri"] for item in recent["items"]} == expected
        for granularity in ("document", "passage"):
            recall = store.recall_details("sample", match="text", granularity=granularity, **options)
            assert {hit["uri"] for hit in recall["hits"]} == expected
            assert all(hit["scope"]["sphere"] for hit in recall["hits"])
        cards = store.get_many([*uris.values(), hidden], **options)
        assert {card["uri"] for card in cards["items"]} == expected
        for uri in [*uris.values(), hidden]:
            assert (store.get_item(uri, **options) is not None) == (uri in expected)
            assert (store.item_page(uri, **options) is not None) == (uri in expected)


def test_history_contributes_to_neither_recall_facet(tmp_path):
    store = open_store(tmp_path)
    store.put_item("hoard://fixture/note/n", "note", "Sample note")
    store.put_item("hoard://fixture/history/h", "history", "Sample history")
    for granularity in ("document", "passage"):
        result = store.recall_details("sample", match="text", granularity=granularity, facets=["kind", "origin_app"])
        assert result["total"] == 2
        assert result["facets"] == {"kind": {"note": 1}, "origin_app": {"fixture": 1}}
