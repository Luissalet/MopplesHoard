"""Facets of the paged recall, several source apps at once, and the words each hit matched."""
import pytest

from mopple_hoard.store import open_store


@pytest.fixture
def store(tmp_path):
    store = open_store(tmp_path)
    store.put_item("hoard://writer/note/1", "note", "Harbour", "the harbour opens at dawn")
    store.put_item("hoard://writer/note/2", "note", "Harbours", "harbours of the north")
    store.put_item("hoard://writer/idea/3", "idea", "Boats", "a harbour for small boats")
    store.put_item("hoard://kafka/invoice/4", "invoice", "Harbour fee", "fee for the harbour")
    store.put_item("hoard://darwin/source/5", "source", "Multiagent harbour", "multiagent systems")
    store.add_document("hoard://kafka/document/6", "Port book", None,
                       [{"locator": "p1", "text": "harbour rules"}, {"locator": "p2", "text": "harbour fees"},
                        {"locator": "p3", "text": "harbour hours"}])
    store.put_item("hoard://writer/note/w", "note", "Work harbour", "harbour", scope={"sphere": "work"})
    return store


def test_facets_count_the_whole_list_in_one_call(store):
    answer = store.recall_details("harbour", match="text", limit=2, facets=["origin_app", "kind"])
    assert answer["total"] == 5 and len(answer["hits"]) == 2           # the work item never counts
    assert answer["facets"] == {"origin_app": {"kafka": 2, "writer": 2, "darwin": 1},
                                "kind": {"document": 1, "idea": 1, "invoice": 1, "note": 1, "source": 1}}
    assert sum(answer["facets"]["origin_app"].values()) == answer["total"]
    only_kind = store.recall_details("harbour", match="text", facets=["kind"])
    assert set(only_kind["facets"]) == {"kind"}
    # Naming facets alone gives the paged answer.
    plain = store.recall_details("harbour", facets=["origin_app"])
    assert plain["total"] is not None and "facets" in plain
    assert "facets" not in store.recall_details("harbour", match="text")


def test_facets_of_passages_follow_the_per_document_cap(store):
    answer = store.recall_details("harbour", match="text", granularity="passage", per_document=2,
                                  facets=["origin_app"])
    assert answer["facets"]["origin_app"]["kafka"] == 1 + 2         # the invoice, and two of the book's three pages
    assert sum(answer["facets"]["origin_app"].values()) == answer["total"]


def test_facets_refuse_unknown_names_and_empty_queries_count_nothing(store):
    with pytest.raises(ValueError):
        store.recall_details("harbour", facets=["by_app"])
    with pytest.raises(ValueError):
        store.recall_details("harbour", facets=[])
    assert store.recall_details("", facets=["kind"])["facets"] == {"kind": {}}


def test_source_app_takes_a_list_with_an_exact_total(store):
    one = store.recall_details("harbour", match="text", source_app="writer")
    both = store.recall_details("harbour", match="text", source_app=["writer", "darwin"], facets=["origin_app"])
    assert one["total"] == 2 and both["total"] == 3
    assert both["facets"]["origin_app"] == {"writer": 2, "darwin": 1}
    assert set(both["freshness"]) == {"writer", "darwin"}
    classic = store.recall_details("harbour", source_app=["kafka"])
    assert {hit["uri"].split("/")[2] for hit in classic["hits"]} == {"kafka"}
    with pytest.raises(ValueError):
        store.recall_details("harbour", source_app=[])


def test_matched_terms_whole_words_prefixes_and_substrings(store):
    whole = {hit["uri"]: hit for hit in store.recall_details("harbour dawn", match="text", matched_terms=True)["hits"]}
    assert whole["hoard://writer/note/1"]["matched_terms"] == ["harbour", "dawn"]
    assert whole["hoard://writer/note/1"]["matched_words"] == ["Harbour", "harbour", "dawn"]
    prefixed = {hit["uri"]: hit for hit in store.recall_details("harb", match="text", prefix=True,
                                                                matched_terms=True)["hits"]}
    assert prefixed["hoard://writer/note/2"]["matched_words"] == ["Harbours", "harbours"]
    store.build_substring_index()
    inside = {hit["uri"]: hit for hit in store.recall_details("agent", match="substring", matched_terms=True)["hits"]}
    assert inside["hoard://darwin/source/5"]["matched_terms"] == ["agent"]
    assert inside["hoard://darwin/source/5"]["matched_words"] == ["Multiagent", "multiagent"]
    passage = store.recall_details("fees", match="text", granularity="passage", matched_terms=True)["hits"]
    assert [(hit["locator"], hit["matched_words"]) for hit in passage] == [("p2", ["fees"])]
    classic = store.recall_details("dawn", matched_terms=True)["hits"]
    assert classic[0]["matched_terms"] == ["dawn"] and "total" not in store.recall_details("dawn", matched_terms=True)
    assert "matched_terms" not in store.recall_details("dawn")["hits"][0]
    with pytest.raises(ValueError):
        store.recall_details("dawn", matched_terms="yes")
