"""What was recorded last (``recent``), the short cards by URI (``get_many``), the item page and recall dates."""
from datetime import datetime, timedelta, timezone

import pytest

from mopple_hoard.store import _recent, open_store

WORK = {"sphere": "work", "project": "p1"}


@pytest.fixture
def store(tmp_path):
    return open_store(tmp_path)


def _stamp(conn_store, uri, recorded, created=None):
    """Move an item's recording time, as if it had been written then."""
    from contextlib import closing
    with closing(conn_store._connect()) as conn, conn:
        conn.execute("UPDATE items SET recorded_from = ?, created_at = ? WHERE uri = ?",
                     (recorded, created or recorded, uri))


def _seed(store):
    now = datetime.now(timezone.utc)
    ago = lambda **kw: (now - timedelta(**kw)).isoformat(timespec="microseconds")  # noqa: E731
    store.put_item("hoard://writer/note/a", "note", "Harbour plan", "tide and stone")
    store.put_item("hoard://writer/note/b", "note", "Old letter", "paper")
    store.put_item("hoard://kafka/document/c", "document", "Invoice", "")
    store.put_item("hoard://mopple/refresh/kafka", "refresh-status", "Refresh status: kafka", "")
    store.put_item("hoard://faustus/brain-record/x", "brain-record", "raw row", "")
    store.put_item("hoard://kafka/document/w", "document", "Work file", "", scope=WORK)
    store.put_item("hoard://writer/note/silent", "note", "Hidden", "")
    store.silence("hoard://writer/note/silent")
    _stamp(store, "hoard://writer/note/a", ago(hours=1), ago(days=3))      # written 3 days ago, changed an hour ago
    _stamp(store, "hoard://writer/note/b", ago(days=10))
    _stamp(store, "hoard://kafka/document/c", ago(hours=2))
    _stamp(store, "hoard://mopple/refresh/kafka", ago(minutes=5))
    _stamp(store, "hoard://faustus/brain-record/x", ago(minutes=6))
    _stamp(store, "hoard://kafka/document/w", ago(hours=3))
    return now


def test_since_accepts_dates_and_durations():
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    assert _recent.since_instant("7d", now).startswith("2026-12-02T12:00:00")
    assert _recent.since_instant("12h", now).startswith("2026-12-09T00:00:00")
    assert _recent.since_instant("30m", now).startswith("2026-12-09T11:30:00")
    assert _recent.since_instant("2w", now).startswith("2026-11-25T12:00:00")
    assert _recent.since_instant("P1DT2H", now).startswith("2026-12-08T10:00:00")
    assert _recent.since_instant("2026-12-01", now).startswith("2026-12-01T00:00:00")
    assert _recent.since_instant(None, now) is None
    with pytest.raises(ValueError):
        _recent.since_instant("yesterday", now)


def test_recent_lists_newest_first_in_one_scope_without_noise(store):
    _seed(store)
    found = store.recent("7d", group_by="day")
    assert [item["uri"] for item in found["items"]] == ["hoard://writer/note/a", "hoard://kafka/document/c"]
    assert found["total"] == 2 and found["has_more"] is False
    first = found["items"][0]
    assert first["change"] == "changed" and found["items"][1]["change"] == "new"
    assert first["app"] == "writer" and first["kind"] == "note" and first["title"] == "Harbour plan"
    assert first["scope"] == {"sphere": "personal", "project": None, "world": None}
    assert {"valid_from", "recorded_from", "created_at", "valid_to", "by_app"} <= first.keys()
    assert "refresh-status" in found["excluded_kinds"] and "brain-record" in found["excluded_kinds"]
    assert found["facets"]["app"] == {"writer": 1, "kafka": 1}
    assert found["facets"]["kind"] == {"note": 1, "document": 1}
    assert sum(found["facets"]["day"].values()) == 2
    assert found["groups"] == [{"key": key, "count": n} for key, n in sorted(found["facets"]["day"].items(), reverse=True)]
    # Another scope is never mixed in; the silenced item is never listed.
    work = store.recent("7d", scope=WORK)
    assert [item["uri"] for item in work["items"]] == ["hoard://kafka/document/w"]
    assert all("silent" not in item["uri"] for item in store.recent()["items"])


def test_recent_operational_kinds_apps_kinds_and_grouping(store):
    _seed(store)
    noisy = store.recent("1d", include_operational=True)
    assert [item["kind"] for item in noisy["items"][:2]] == ["refresh-status", "brain-record"]
    assert noisy["excluded_kinds"] == []
    named = store.recent("1d", kinds=["refresh-status"])
    assert [item["uri"] for item in named["items"]] == ["hoard://mopple/refresh/kafka"]
    assert [i["uri"] for i in store.recent(source_app="kafka")["items"]] == ["hoard://kafka/document/c"]
    both = store.recent(source_app=["kafka", "writer"], group_by="app")
    assert [g["key"] for g in both["groups"]] == ["writer", "kafka"]          # most items first, then by name
    assert [item["group"] for item in both["items"]] == ["writer", "kafka", "writer"]
    by_kind = store.recent(group_by="kind")
    assert {g["key"]: g["count"] for g in by_kind["groups"]} == {"note": 2, "document": 1}
    plain = store.recent(group_by="none")
    assert plain["groups"] == [] and "group" not in plain["items"][0]


def test_recent_pages_without_gaps_and_counts_can_be_skipped(store):
    for n in range(7):
        store.put_item(f"hoard://writer/note/n{n}", "note", f"Note {n}", "")
    pages = [store.recent(limit=3, offset=offset) for offset in (0, 3, 6)]
    seen = [item["uri"] for page in pages for item in page["items"]]
    assert len(seen) == 7 == len(set(seen)) and pages[0]["total"] == 7
    assert [page["has_more"] for page in pages] == [True, True, False]
    fast = store.recent(limit=3, offset=3, counts=False)
    assert [i["uri"] for i in fast["items"]] == [i["uri"] for i in pages[1]["items"]]
    assert fast["total"] is None and fast["has_more"] is True and "facets" not in fast
    assert store.recent(limit=3, offset=6, counts=False)["has_more"] is False
    assert store.recent(limit=0)["total"] == 7


def test_recent_days_follow_the_offset(store):
    store.put_item("hoard://writer/note/late", "note", "Late", "")
    _stamp(store, "hoard://writer/note/late", "2026-12-08T23:30:00.000000+00:00")
    utc = store.recent("2026-12-01", group_by="day")
    madrid = store.recent("2026-12-01", group_by="day", tz_offset_minutes=60)
    assert utc["groups"] == [{"key": "2026-12-08", "count": 1}] and utc["items"][0]["group"] == "2026-12-08"
    assert madrid["groups"] == [{"key": "2026-12-09", "count": 1}] and madrid["items"][0]["group"] == "2026-12-09"


@pytest.mark.parametrize("kwargs", [
    {"since": "soon"}, {"group_by": "week"}, {"limit": 501}, {"offset": -1}, {"kinds": []}, {"source_app": []},
    {"tz_offset_minutes": 900}, {"counts": "yes"},
])
def test_recent_refuses_bad_arguments(store, kwargs):
    with pytest.raises(ValueError):
        store.recent(**kwargs)


def test_get_many_reads_cards_in_order_and_respects_scope(store):
    _seed(store)
    found = store.get_many(["hoard://kafka/document/c", "hoard://kafka/document/w", "hoard://writer/note/a",
                            "hoard://nobody/thing/1", "hoard://writer/note/silent"])
    assert [card["uri"] for card in found["items"]] == ["hoard://kafka/document/c", "hoard://writer/note/a"]
    assert found["missing"] == ["hoard://kafka/document/w", "hoard://nobody/thing/1", "hoard://writer/note/silent"]
    card = found["items"][1]
    assert set(card) == set(_recent.CARD) | {"silenced"}
    assert card["change"] == "changed" and card["silenced"] is False
    assert store.get_many("hoard://kafka/document/w", scope=WORK)["items"][0]["title"] == "Work file"
    assert store.get_many(["hoard://writer/note/silent"], include_silenced=True)["items"][0]["silenced"] is True
    with pytest.raises(ValueError):
        store.get_many([])
    with pytest.raises(ValueError):
        store.get_many([f"hoard://a/b/{n}" for n in range(101)])


def test_item_page_has_fragments_links_and_respects_scope(store):
    store.add_document("hoard://kafka/document/d", "Contract", None,
                       [{"locator": "page:1", "text": "first page"}, {"locator": "page:2", "text": "second"}])
    store.put_item("hoard://people/person/p", "person", "Ana", "")
    store.put_item("hoard://people/person/w", "person", "Worker", "", scope=WORK)
    store.link("hoard://kafka/document/d", "hoard://people/person/p", "about")
    store.link("hoard://links/link/9", "hoard://kafka/document/d", "cites", from_label="A link")
    page = store.item_page("hoard://kafka/document/d")
    assert page["item"]["title"] == "Contract" and page["item"]["app"] == "kafka"
    assert [c["locator"] for c in page["chunks"]] == ["page:1", "page:2"] and page["chunk_count"] == 2
    assert page["revision"].startswith("sha256:")
    assert page["links"]["outgoing"] == [{"uri": "hoard://people/person/p", "rel": "about", "title": "Ana",
                                          "kind": "person", "app": "people", "external": False,
                                          "valid_from": page["links"]["outgoing"][0]["valid_from"], "valid_to": None}]
    incoming = page["links"]["incoming"][0]
    assert incoming["external"] is True and incoming["title"] == "A link" and incoming["app"] == "links"
    assert store.item_page("hoard://kafka/document/d", scope=WORK) is None
    assert store.item_page("hoard://people/person/w") is None
    assert store.item_page("hoard://people/person/w", scope=WORK)["item"]["title"] == "Worker"


def test_recall_dates_are_opt_in_classic_and_default_paged(store):
    store.put_item("hoard://writer/note/a", "note", "Harbour", "tide", valid_from="2024-01-01")
    store.add_document("hoard://kafka/document/d", "Tide tables", None, [{"locator": "p1", "text": "tide at noon"}])
    classic = store.recall_details("tide")
    assert classic["hits"] and all("valid_from" not in hit for hit in classic["hits"])
    dated = store.recall_details("tide", dates=True)
    by_uri = {hit["uri"]: hit for hit in dated["hits"]}
    assert by_uri["hoard://writer/note/a"]["valid_from"].startswith("2024-01-01")
    assert all(hit["recorded_from"] and "valid_to" in hit for hit in dated["hits"])
    for granularity in ("document", "passage"):
        paged = store.recall_details("tide", match="text", granularity=granularity)
        assert all(hit["recorded_from"] for hit in paged["hits"])
        assert all("valid_from" not in hit for hit in store.recall_details(
            "tide", match="text", granularity=granularity, dates=False)["hits"])
    passage = store.recall_details("tide", granularity="passage", dates=True)
    assert all("recorded_from" in hit for hit in passage["hits"])
    with pytest.raises(ValueError):
        store.recall_details("tide", dates="yes")


def test_recent_is_flat_by_default_orders_by_validity_and_tells_freshness(store):
    _seed(store)
    flat = store.recent()
    assert flat["group_by"] == "none" and flat["groups"] == [] and all("group" not in i for i in flat["items"])
    store.put_item("hoard://writer/note/old", "note", "Old but new here", "", valid_from="2001-01-01")
    by_validity = store.recent(order_by="valid_from", source_app="writer")
    assert by_validity["order_by"] == "valid_from"
    dates = [item["valid_from"] for item in by_validity["items"]]
    assert dates == sorted(dates, reverse=True) and by_validity["items"][-1]["uri"] == "hoard://writer/note/old"
    assert store.recent(source_app="writer")["items"][0]["uri"] == "hoard://writer/note/old"   # recorded last
    with pytest.raises(ValueError):
        store.recent(order_by="title")
    fresh = store.recent(freshness=True)
    assert set(fresh["freshness"]) == {"writer", "kafka", "mopple", "faustus"}                  # those with items here
    assert fresh["freshness"]["kafka"]["last_recorded"] is not None
    assert "freshness" not in store.recent()
    named = store.recent(source_app=["kafka", "nobody"], freshness=True)
    assert named["freshness"]["nobody"] == {"last_recorded": None, "imports": []}
